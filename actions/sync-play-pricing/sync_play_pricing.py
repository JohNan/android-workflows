#!/usr/bin/env python3
"""
Google Play Catalog Pricing Synchronization System
Supports Android Publisher Monetization API v3 (oneTimeProducts and subscriptions).

Usage:
    # Dry-run preview (default)
    python3 scripts/sync_play_pricing.py --service-account play-service-account.json

    # Drift verification (inspect live store pricing vs. local target)
    python3 scripts/sync_play_pricing.py --service-account play-service-account.json --verify

    # Apply changes live to Google Play
    python3 scripts/sync_play_pricing.py --service-account play-service-account.json --apply

    # Filter to specific product
    python3 scripts/sync_play_pricing.py --service-account play-service-account.json --product pro_version_unlock
"""

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_PUBLISHER_URL = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"


def build_jwt_assertion(client_email: str, private_key_pem: str, token_uri: str = "https://oauth2.googleapis.com/token") -> str:
    """Builds and signs a JWT bearer assertion using OpenSSL."""
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iss": client_email,
        "scope": "https://www.googleapis.com/auth/androidpublisher",
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }

    def b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    segments = [
        b64url(json.dumps(header).encode("utf-8")),
        b64url(json.dumps(payload).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")

    with tempfile.NamedTemporaryFile("w", delete=False) as kf:
        kf.write(private_key_pem)
        key_path = kf.name

    try:
        proc = subprocess.Popen(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        sig, err = proc.communicate(input=signing_input)
        if proc.returncode != 0:
            raise RuntimeError(f"OpenSSL signing error: {err.decode('utf-8', errors='replace')}")
    finally:
        os.unlink(key_path)

    return ".".join(segments) + "." + b64url(sig)


def get_access_token(service_account_source: str) -> str:
    """Authenticates with Google OAuth2 using Service Account JWT assertion."""
    source_str = service_account_source.strip()
    if source_str.startswith("{"):
        sa = json.loads(source_str)
    elif os.path.isfile(service_account_source):
        with open(service_account_source, "r", encoding="utf-8") as f:
            sa = json.load(f)
    else:
        raise FileNotFoundError(f"Service account file not found: {service_account_source}")

    token_uri = sa.get("token_uri", "https://oauth2.googleapis.com/token")
    jwt = build_jwt_assertion(sa["client_email"], sa["private_key"], token_uri)

    req = urllib.request.Request(
        token_uri,
        data=urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": jwt,
        }).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))["access_token"]


def validate_config(config: dict) -> None:
    """Validates structure and required fields of pricing.json."""
    if not isinstance(config, dict):
        raise ValueError("Invalid config: root must be a JSON object.")

    def _validate_listings(product_id: str, listings: list) -> None:
        if not isinstance(listings, list):
            raise ValueError(f"Product '{product_id}' listings must be a list.")
        for entry in listings:
            if not isinstance(entry, dict):
                raise ValueError(f"Product '{product_id}' listing entry must be an object.")
            for field in ("languageCode", "title", "description"):
                if not entry.get(field):
                    raise ValueError(f"Product '{product_id}' listing entry missing required field '{field}': {entry}")

    for item in config.get("oneTimeProducts", []):
        for field in ("productId", "purchaseOptionId", "currencyCode", "units"):
            if field not in item:
                raise ValueError(f"oneTimeProducts entry missing required field '{field}': {item}")
        if "listings" in item:
            _validate_listings(item["productId"], item["listings"])

    for item in config.get("subscriptions", []):
        for field in ("productId", "basePlanId", "currencyCode", "units"):
            if field not in item:
                raise ValueError(f"subscriptions entry missing required field '{field}': {item}")
        if "listings" in item:
            _validate_listings(item["productId"], item["listings"])


def convert_prices(base_url: str, token: str, currency: str, units: str, nanos: int = 0) -> dict:
    """Invokes pricing:convertRegionPrices to generate localized regional prices."""
    money = {"currencyCode": currency}
    if str(units) != "0":
        money["units"] = str(units)
    if nanos:
        money["nanos"] = nanos

    req = urllib.request.Request(
        f"{base_url}/pricing:convertRegionPrices",
        data=json.dumps({"price": money}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def format_money(price: dict) -> str:
    """Helper to format a Google Money dictionary for console output."""
    curr = price.get("currencyCode", "")
    units = price.get("units", "0")
    nanos = price.get("nanos", 0)
    if nanos:
        return f"{curr} {units}.{nanos:09d}"
    return f"{curr} {units}"


def verify_one_time_product(base_url: str, token: str, item: dict, details: dict = None) -> bool:
    """Compares current live pricing against configured target for drift detection."""
    product_id = item["productId"]
    po_id = item["purchaseOptionId"]
    target_sek = item.get("targetShelfPriceSEK")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    req = urllib.request.Request(f"{base_url}/oneTimeProducts/{product_id}", headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            product = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"[VERIFY WARN] One-time product '{product_id}' not found on Google Play Console yet.")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "type": "One-Time",
                    "optionId": po_id,
                    "targetSek": f"SEK {target_sek}" if target_sek else "-",
                    "liveSePrice": "Not in Console",
                    "liveUsPrice": "Not in Console",
                    "inSync": True,
                    "status": "Warning: Not created in Play Console yet",
                })
            return True
        err = f"HTTP {e.code} - {e.read().decode('utf-8')}"
        print(f"[VERIFY ERROR] oneTimeProduct '{product_id}': {err}")
        if details is not None:
            details.update({
                "productId": product_id,
                "type": "One-Time",
                "optionId": po_id,
                "targetSek": f"SEK {target_sek}" if target_sek else "-",
                "liveSePrice": "Error",
                "liveUsPrice": "Error",
                "inSync": False,
                "status": f"Error: {err}",
            })
        return False

    opt = next((o for o in product.get("purchaseOptions", []) if o.get("purchaseOptionId") == po_id), None)
    if not opt:
        print(f"[VERIFY ERROR] purchaseOption '{po_id}' not found on product '{product_id}'")
        if details is not None:
            details.update({
                "productId": product_id,
                "type": "One-Time",
                "optionId": po_id,
                "targetSek": f"SEK {target_sek}" if target_sek else "-",
                "liveSePrice": "Missing",
                "liveUsPrice": "Missing",
                "inSync": False,
                "status": f"Option '{po_id}' not found",
            })
        return False

    configs = opt.get("regionalPricingAndAvailabilityConfigs", [])
    se_curr = next((c["price"] for c in configs if c.get("regionCode") == "SE"), {})
    us_curr = next((c["price"] for c in configs if c.get("regionCode") == "US"), {})

    curr_se_units = se_curr.get("units", "unknown")
    drift = curr_se_units != str(target_sek)

    print(f"\n[VERIFY] Product '{product_id}' (option: {po_id}):")
    print(f"  Live Store SE Price: {format_money(se_curr)}")
    print(f"  Target SE Price:     SEK {target_sek}")
    print(f"  Live Store US Price: {format_money(us_curr)}")
    print(f"  Status: {'[DRIFT DETECTED - UPDATE RECOMMENDED]' if drift else '[IN SYNC]'}")

    if details is not None:
        details.update({
            "productId": product_id,
            "type": "One-Time",
            "optionId": po_id,
            "targetSek": f"SEK {target_sek}" if target_sek else "-",
            "liveSePrice": format_money(se_curr),
            "liveUsPrice": format_money(us_curr),
            "inSync": not drift,
            "status": "In Sync" if not drift else "Drift Detected",
        })

    return not drift


def verify_subscription(base_url: str, token: str, item: dict, details: dict = None) -> bool:
    """Compares current live subscription pricing against configured target for drift detection."""
    product_id = item["productId"]
    base_plan_id = item["basePlanId"]
    target_sek = item.get("targetShelfPriceSEK")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    req = urllib.request.Request(f"{base_url}/subscriptions/{product_id}", headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            sub = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"[VERIFY WARN] Subscription '{product_id}' not found on Google Play Console yet.")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "type": "Subscription",
                    "optionId": base_plan_id,
                    "targetSek": f"SEK {target_sek}" if target_sek else "-",
                    "liveSePrice": "Not in Console",
                    "liveUsPrice": "Not in Console",
                    "inSync": True,
                    "status": "Warning: Not created in Play Console yet",
                })
            return True
        err = f"HTTP {e.code} - {e.read().decode('utf-8')}"
        print(f"[VERIFY ERROR] subscription '{product_id}': {err}")
        if details is not None:
            details.update({
                "productId": product_id,
                "type": "Subscription",
                "optionId": base_plan_id,
                "targetSek": f"SEK {target_sek}" if target_sek else "-",
                "liveSePrice": "Error",
                "liveUsPrice": "Error",
                "inSync": False,
                "status": f"Error: {err}",
            })
        return False

    bp = next((b for b in sub.get("basePlans", []) if b.get("basePlanId") == base_plan_id), None)
    if not bp:
        print(f"[VERIFY ERROR] basePlanId '{base_plan_id}' not found on subscription '{product_id}'")
        if details is not None:
            details.update({
                "productId": product_id,
                "type": "Subscription",
                "optionId": base_plan_id,
                "targetSek": f"SEK {target_sek}" if target_sek else "-",
                "liveSePrice": "Missing",
                "liveUsPrice": "Missing",
                "inSync": False,
                "status": f"Base plan '{base_plan_id}' not found",
            })
        return False

    configs = bp.get("regionalConfigs", [])
    se_curr = next((c["price"] for c in configs if c.get("regionCode") == "SE"), {})
    us_curr = next((c["price"] for c in configs if c.get("regionCode") == "US"), {})

    curr_se_units = se_curr.get("units", "unknown")
    drift = curr_se_units != str(target_sek)

    print(f"\n[VERIFY] Subscription '{product_id}' (base plan: {base_plan_id}):")
    print(f"  Live Store SE Price: {format_money(se_curr)}")
    print(f"  Target SE Price:     SEK {target_sek}")
    print(f"  Live Store US Price: {format_money(us_curr)}")
    print(f"  Status: {'[DRIFT DETECTED - UPDATE RECOMMENDED]' if drift else '[IN SYNC]'}")

    if details is not None:
        details.update({
            "productId": product_id,
            "type": "Subscription",
            "optionId": base_plan_id,
            "targetSek": f"SEK {target_sek}" if target_sek else "-",
            "liveSePrice": format_money(se_curr),
            "liveUsPrice": format_money(us_curr),
            "inSync": not drift,
            "status": "In Sync" if not drift else "Drift Detected",
        })

    return not drift


def sync_one_time_product(base_url: str, token: str, item: dict, apply: bool = False, details: dict = None) -> bool:
    """Synchronizes (or creates and activates when missing in --apply mode) pricing for a oneTimeProduct."""
    product_id = item["productId"]
    po_id = item["purchaseOptionId"]
    currency = item.get("currencyCode", "SEK")
    units = item.get("units", "60")
    nanos = item.get("nanos", 0)
    target_sek = item.get("targetShelfPriceSEK")
    package_name = base_url.rstrip("/").split("/")[-1]

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    creating_new = False

    # 1. Fetch current product definition
    req = urllib.request.Request(f"{base_url}/oneTimeProducts/{product_id}", headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            product = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            if not apply:
                print(f"[WARN] One-time product '{product_id}' not found on Google Play Console yet. Run with --apply to auto-create '{product_id}' ({po_id}).")
                if details is not None:
                    details.update({
                        "productId": product_id,
                        "optionId": po_id,
                        "currency": currency,
                        "units": units,
                        "targetSek": f"SEK {target_sek}" if target_sek else "-",
                        "status": "Warning: Not created in Play Console yet",
                        "applied": False,
                    })
                return True
            print(f"[CREATE] One-time product '{product_id}' not found; provisioning via allowMissing=true...")
            creating_new = True
            default_listings = item.get("listings") or [
                {"languageCode": "en-US", "title": product_id, "description": product_id}
            ]
            product = {
                "packageName": package_name,
                "productId": product_id,
                "listings": default_listings,
                "purchaseOptions": [
                    {
                        "purchaseOptionId": po_id,
                        "buyOption": {"legacyCompatible": True},
                    }
                ],
            }
        else:
            err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
            print(f"[ERROR] Failed to fetch oneTimeProduct '{product_id}': {err}")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "optionId": po_id,
                    "status": f"Fetch Error ({err})",
                    "applied": False,
                })
            return False

    # 2. Convert base price to regional prices
    conv = convert_prices(base_url, token, currency, units, nanos)
    version = conv["regionVersion"]["version"]

    regional_configs = []
    for r_code, r_data in conv.get("convertedRegionPrices", {}).items():
        price = r_data["price"]
        # Explicit target override for Sweden if specified
        if r_code == "SE" and target_sek and price.get("units") != str(target_sek):
            price = {"currencyCode": "SEK", "units": str(target_sek)}
        regional_configs.append({
            "regionCode": r_code,
            "price": price,
            "availability": "AVAILABLE",
        })

    new_regions = {
        "usdPrice": conv["convertedOtherRegionsPrice"]["usdPrice"],
        "eurPrice": conv["convertedOtherRegionsPrice"]["eurPrice"],
        "availability": "AVAILABLE",
    }

    # 3. Locate and update purchaseOption
    found = False
    needs_activation = creating_new
    for opt in product.get("purchaseOptions", []):
        if opt.get("purchaseOptionId") == po_id:
            if opt.get("state") == "DRAFT":
                needs_activation = True
            opt["regionalPricingAndAvailabilityConfigs"] = regional_configs
            opt["newRegionsConfig"] = new_regions
            found = True
            break

    if not found:
        print(f"[ERROR] purchaseOptionId '{po_id}' not found on product '{product_id}'")
        if details is not None:
            details.update({
                "productId": product_id,
                "optionId": po_id,
                "status": f"Option '{po_id}' not found",
                "applied": False,
            })
        return False

    if "listings" in item:
        product["listings"] = item["listings"]

    se_price = next((r["price"] for r in regional_configs if r["regionCode"] == "SE"), {})
    us_price = next((r["price"] for r in regional_configs if r["regionCode"] == "US"), {})
    de_price = next((r["price"] for r in regional_configs if r["regionCode"] == "DE"), {})

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"[{mode}] One-Time Product '{product_id}': Base {currency} {units} -> {len(regional_configs)} regions (v{version})")
    print(f"       -> SE: {format_money(se_price)} | US: {format_money(us_price)} | DE: {format_money(de_price)}")

    status_label = "Previewed"
    if apply:
        update_masks = ["purchaseOptions"]
        if "listings" in item or creating_new:
            update_masks.append("listings")
        update_mask = ",".join(update_masks)
        allow_param = "&allowMissing=true" if creating_new else ""
        patch_url = f"{base_url}/onetimeproducts/{product_id}?updateMask={update_mask}&regionsVersion.version={version}{allow_param}"
        try:
            patch_req = urllib.request.Request(patch_url, data=json.dumps(product).encode("utf-8"), headers=headers, method="PATCH")
            with urllib.request.urlopen(patch_req) as resp:
                action_verb = "created" if creating_new else "patched"
                print(f"  -> Successfully {action_verb} {product_id} (HTTP {resp.status})")
                status_label = "Created" if creating_new else "Patched"
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
            print(f"[ERROR] Failed to upsert oneTimeProduct '{product_id}': {err}")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "optionId": po_id,
                    "currency": currency,
                    "units": units,
                    "targetSek": f"SEK {target_sek}" if target_sek else "-",
                    "status": f"Upsert Error ({err})",
                    "applied": False,
                })
            return False

        if needs_activation:
            activate_url = f"{base_url}/oneTimeProducts/{product_id}/purchaseOptions:batchUpdateStates"
            activate_body = {
                "requests": [
                    {
                        "activatePurchaseOptionRequest": {
                            "packageName": package_name,
                            "productId": product_id,
                            "purchaseOptionId": po_id,
                        }
                    }
                ]
            }
            try:
                act_req = urllib.request.Request(
                    activate_url,
                    data=json.dumps(activate_body).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(act_req) as act_resp:
                    print(f"  -> Activated purchase option '{po_id}' on {product_id} (HTTP {act_resp.status})")
                    status_label = "Created & Activated" if creating_new else "Patched & Activated"
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
                print(f"[WARN] Created/updated '{product_id}' in DRAFT state, activation returned: {err}")

    if details is not None:
        details.update({
            "productId": product_id,
            "optionId": po_id,
            "currency": currency,
            "units": units,
            "targetSek": f"SEK {target_sek}" if target_sek else "-",
            "regionCount": len(regional_configs),
            "version": version,
            "sePrice": format_money(se_price),
            "usPrice": format_money(us_price),
            "dePrice": format_money(de_price),
            "applied": apply,
            "status": status_label,
        })

    return True


def sync_subscription(base_url: str, token: str, item: dict, apply: bool = False, details: dict = None) -> bool:
    """Synchronizes (or creates and activates when missing in --apply mode) pricing for a subscription."""
    product_id = item["productId"]
    base_plan_id = item["basePlanId"]
    billing_period = item.get("billingPeriodDuration", "P1M")
    currency = item.get("currencyCode", "SEK")
    units = item.get("units", "8")
    nanos = item.get("nanos", 0)
    target_sek = item.get("targetShelfPriceSEK")
    package_name = base_url.rstrip("/").split("/")[-1]

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    creating_new = False

    # 1. Fetch current subscription definition
    req = urllib.request.Request(f"{base_url}/subscriptions/{product_id}", headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            sub = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            if not apply:
                print(f"[WARN] Subscription '{product_id}' not found on Google Play Console yet. Run with --apply to auto-create '{product_id}' ({base_plan_id}).")
                if details is not None:
                    details.update({
                        "productId": product_id,
                        "basePlanId": base_plan_id,
                        "currency": currency,
                        "units": units,
                        "targetSek": f"SEK {target_sek}" if target_sek else "-",
                        "status": "Warning: Not created in Play Console yet",
                        "applied": False,
                    })
                return True
            print(f"[CREATE] Subscription '{product_id}' not found; creating with basePlan '{base_plan_id}' ({billing_period})...")
            creating_new = True
            default_listings = item.get("listings") or [
                {"languageCode": "en-US", "title": product_id, "description": product_id}
            ]
            sub = {
                "packageName": package_name,
                "productId": product_id,
                "listings": default_listings,
                "basePlans": [
                    {
                        "basePlanId": base_plan_id,
                        "autoRenewingBasePlanType": {
                            "billingPeriodDuration": billing_period,
                            "legacyCompatible": True,
                            "resubscribeState": "RESUBSCRIBE_STATE_ACTIVE",
                        },
                    }
                ],
            }
        else:
            err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
            print(f"[ERROR] Failed to fetch subscription '{product_id}': {err}")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "basePlanId": base_plan_id,
                    "status": f"Fetch Error ({err})",
                    "applied": False,
                })
            return False

    # 2. Convert base price to regional prices
    conv = convert_prices(base_url, token, currency, units, nanos)
    version = conv["regionVersion"]["version"]

    regional_configs = []
    for r_code, r_data in conv.get("convertedRegionPrices", {}).items():
        price = r_data["price"]
        if r_code == "SE" and target_sek and price.get("units") != str(target_sek):
            price = {"currencyCode": "SEK", "units": str(target_sek)}
        regional_configs.append({
            "regionCode": r_code,
            "price": price,
            "newSubscriberAvailability": True,
        })

    other_regions = {
        "usdPrice": conv["convertedOtherRegionsPrice"]["usdPrice"],
        "eurPrice": conv["convertedOtherRegionsPrice"]["eurPrice"],
        "newSubscriberAvailability": True,
    }

    # 3. Locate and update basePlan
    found = False
    needs_activation = creating_new
    for bp in sub.get("basePlans", []):
        if bp.get("basePlanId") == base_plan_id:
            if bp.get("state") == "DRAFT":
                needs_activation = True
            bp["regionalConfigs"] = regional_configs
            bp["otherRegionsConfig"] = other_regions
            found = True
            break

    if not found:
        print(f"[ERROR] basePlanId '{base_plan_id}' not found on subscription '{product_id}'")
        if details is not None:
            details.update({
                "productId": product_id,
                "basePlanId": base_plan_id,
                "status": f"Base plan '{base_plan_id}' not found",
                "applied": False,
            })
        return False

    if "listings" in item:
        sub["listings"] = item["listings"]

    se_price = next((r["price"] for r in regional_configs if r["regionCode"] == "SE"), {})
    us_price = next((r["price"] for r in regional_configs if r["regionCode"] == "US"), {})
    de_price = next((r["price"] for r in regional_configs if r["regionCode"] == "DE"), {})

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"[{mode}] Subscription '{product_id}': Base {currency} {units} -> {len(regional_configs)} regions (v{version})")
    print(f"       -> SE: {format_money(se_price)} | US: {format_money(us_price)} | DE: {format_money(de_price)}")

    status_label = "Previewed"
    if apply:
        try:
            if creating_new:
                create_url = f"{base_url}/subscriptions?productId={product_id}&regionsVersion.version={version}"
                create_req = urllib.request.Request(create_url, data=json.dumps(sub).encode("utf-8"), headers=headers, method="POST")
                with urllib.request.urlopen(create_req) as resp:
                    print(f"  -> Successfully created subscription {product_id} (HTTP {resp.status})")
                    status_label = "Created"
            else:
                update_masks = ["basePlans"]
                if "listings" in item:
                    update_masks.append("listings")
                update_mask = ",".join(update_masks)
                patch_url = f"{base_url}/subscriptions/{product_id}?updateMask={update_mask}&regionsVersion.version={version}"
                patch_req = urllib.request.Request(patch_url, data=json.dumps(sub).encode("utf-8"), headers=headers, method="PATCH")
                with urllib.request.urlopen(patch_req) as resp:
                    print(f"  -> Successfully patched {product_id} (HTTP {resp.status})")
                    status_label = "Patched"
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
            print(f"[ERROR] Failed to upsert subscription '{product_id}': {err}")
            if details is not None:
                details.update({
                    "productId": product_id,
                    "basePlanId": base_plan_id,
                    "currency": currency,
                    "units": units,
                    "targetSek": f"SEK {target_sek}" if target_sek else "-",
                    "status": f"Upsert Error ({err})",
                    "applied": False,
                })
            return False

        if needs_activation:
            activate_url = f"{base_url}/subscriptions/{product_id}/basePlans/{base_plan_id}:activate"
            activate_body = {
                "packageName": package_name,
                "productId": product_id,
                "basePlanId": base_plan_id,
            }
            try:
                act_req = urllib.request.Request(
                    activate_url,
                    data=json.dumps(activate_body).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(act_req) as act_resp:
                    print(f"  -> Activated base plan '{base_plan_id}' on {product_id} (HTTP {act_resp.status})")
                    status_label = "Created & Activated" if creating_new else "Patched & Activated"
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code} - {e.read().decode('utf-8', errors='replace')}"
                print(f"[WARN] Created/updated '{product_id}' in DRAFT state, activation returned: {err}")

    if details is not None:
        details.update({
            "productId": product_id,
            "basePlanId": base_plan_id,
            "currency": currency,
            "units": units,
            "targetSek": f"SEK {target_sek}" if target_sek else "-",
            "regionCount": len(regional_configs),
            "version": version,
            "sePrice": format_money(se_price),
            "usPrice": format_money(us_price),
            "dePrice": format_money(de_price),
            "applied": apply,
            "status": status_label,
        })

    return True


def bootstrap_pricing(base_url: str, token: str, output_path: str, details: dict = None) -> bool:
    """Bootstraps active Google Play oneTimeProducts and subscriptions into a declarative pricing JSON file."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    print("[BOOTSTRAP] Fetching active catalog from Google Play Console...")

    # 1. Fetch oneTimeProducts
    one_time_list = []
    try:
        req = urllib.request.Request(f"{base_url}/oneTimeProducts", headers=headers)
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for p in data.get("oneTimeProducts", []):
                p_id = p.get("productId")
                listings = p.get("listings", [])
                desc = listings[0].get("description") or listings[0].get("title") if listings else "One-Time Product"

                for opt in p.get("purchaseOptions", []):
                    po_id = opt.get("purchaseOptionId")
                    configs = opt.get("regionalPricingAndAvailabilityConfigs", [])
                    se = next((c["price"] for c in configs if c.get("regionCode") == "SE"), None)
                    us = next((c["price"] for c in configs if c.get("regionCode") == "US"), None)

                    if se:
                        shelf_sek = se.get("units", "0")
                        try:
                            pre_tax_sek = str(round(float(shelf_sek) / 1.25))
                        except ValueError:
                            pre_tax_sek = shelf_sek
                        one_time_list.append({
                            "productId": p_id,
                            "purchaseOptionId": po_id,
                            "description": desc,
                            "currencyCode": "SEK",
                            "units": pre_tax_sek,
                            "nanos": se.get("nanos", 0),
                            "targetShelfPriceSEK": shelf_sek,
                        })
                    elif us:
                        one_time_list.append({
                            "productId": p_id,
                            "purchaseOptionId": po_id,
                            "description": desc,
                            "currencyCode": "USD",
                            "units": us.get("units", "0"),
                            "nanos": us.get("nanos", 0),
                        })
    except urllib.error.HTTPError as e:
        print(f"[BOOTSTRAP ERROR] Failed to fetch oneTimeProducts: HTTP {e.code} - {e.read().decode('utf-8')}")
        return False

    # 2. Fetch subscriptions
    subs_list = []
    try:
        req_subs = urllib.request.Request(f"{base_url}/subscriptions", headers=headers)
        with urllib.request.urlopen(req_subs) as resp:
            content = resp.read().decode("utf-8")
            if content.strip():
                data_subs = json.loads(content)
                for s in data_subs.get("subscriptions", []):
                    s_id = s.get("productId")
                    listings = s.get("listings", [])
                    desc = listings[0].get("description") or listings[0].get("title") if listings else "Subscription"

                    for bp in s.get("basePlans", []):
                        bp_id = bp.get("basePlanId")
                        configs = bp.get("regionalConfigs", [])
                        se = next((c["price"] for c in configs if c.get("regionCode") == "SE"), None)
                        us = next((c["price"] for c in configs if c.get("regionCode") == "US"), None)

                        if se:
                            shelf_sek = se.get("units", "0")
                            try:
                                pre_tax_sek = str(round(float(shelf_sek) / 1.25))
                            except ValueError:
                                pre_tax_sek = shelf_sek
                            subs_list.append({
                                "productId": s_id,
                                "basePlanId": bp_id,
                                "description": desc,
                                "currencyCode": "SEK",
                                "units": pre_tax_sek,
                                "nanos": se.get("nanos", 0),
                                "targetShelfPriceSEK": shelf_sek,
                            })
                        elif us:
                            subs_list.append({
                                "productId": s_id,
                                "basePlanId": bp_id,
                                "description": desc,
                                "currencyCode": "USD",
                                "units": us.get("units", "0"),
                                "nanos": us.get("nanos", 0),
                            })
    except urllib.error.HTTPError as e:
        print(f"[BOOTSTRAP WARN] Could not fetch subscriptions (HTTP {e.code})")

    bootstrap_data = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "version": 1,
        "description": "Bootstrapped from Google Play Developer API",
        "oneTimeProducts": one_time_list,
        "subscriptions": subs_list,
    }

    parent_dir = os.path.dirname(os.path.abspath(output_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(bootstrap_data, f, indent=2)

    if details is not None:
        details.update({
            "oneTimeCount": len(one_time_list),
            "subsCount": len(subs_list),
            "outputPath": output_path,
            "status": "Exported",
        })

    print(f"[BOOTSTRAP] Successfully exported {len(one_time_list)} one-time product(s) and {len(subs_list)} subscription(s) to '{output_path}'.")
    return True


def generate_markdown_summary(
    mode: str,
    package_name: str,
    product_filter: str or None,
    overall_success: bool,
    config_path: str = "app/src/main/play/pricing.json",
    one_time_records: list = None,
    subscription_records: list = None,
    verify_records: list = None,
    bootstrap_record: dict = None,
    error_message: str = None,
) -> str:
    """Formats a GitHub Actions step summary markdown document."""
    lines = []
    lines.append("## 💰 Google Play Catalog Pricing Sync Summary")
    lines.append("")

    mode_upper = mode.upper()
    filter_display = f"`{product_filter}`" if product_filter else "*(All Products)*"

    if error_message:
        status_badge = "❌ **Failed**"
    elif mode == "verify":
        all_in_sync = overall_success and all(r.get("inSync", False) for r in (verify_records or []))
        status_badge = "✅ **All In Sync**" if all_in_sync else "⚠️ **Drift Detected**"
    elif mode == "apply":
        status_badge = "✅ **Applied Successfully**" if overall_success else "❌ **Failed**"
    elif mode == "bootstrap":
        status_badge = "✅ **Catalog Exported**" if overall_success else "❌ **Failed**"
    else:
        status_badge = "ℹ️ **Dry-Run Preview (No mutations)**" if overall_success else "❌ **Failed**"

    lines.append("| Execution Mode | Target Package | Product Filter | Catalog Source | Status |")
    lines.append("|:---:|:---:|:---:|:---:|:---:|")
    lines.append(f"| `{mode_upper}` | `{package_name}` | {filter_display} | `{config_path}` | {status_badge} |")
    lines.append("")

    if error_message:
        lines.append(f"> [!CAUTION]\n> **Execution Error**: {error_message}\n")

    if mode == "verify" and verify_records:
        lines.append("### 🔍 Price Drift Verification Details")
        lines.append("")
        lines.append("| Product ID | Type | Option / Plan | Target SE | Live SE Price | Live US Price | Status |")
        lines.append("|:---|:---:|:---|:---:|:---:|:---:|:---:|")
        for r in verify_records:
            icon = "✅" if r.get("inSync") else ("⚠️" if "Warning" in r.get("status", "") else "❌")
            lines.append(
                f"| `{r.get('productId')}` | {r.get('type')} | `{r.get('optionId')}` | {r.get('targetSek', '-')} | "
                f"{r.get('liveSePrice', '-')} | {r.get('liveUsPrice', '-')} | {icon} {r.get('status')} |"
            )
        lines.append("")

    elif mode in ("dry-run", "apply"):
        if one_time_records:
            lines.append("### 🏷️ One-Time Products")
            lines.append("")
            lines.append("| Product ID | Option ID | Base (excl. VAT) | Target SE | Localized SE | Localized US | Localized DE | Regions | Status |")
            lines.append("|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|")
            for r in one_time_records:
                icon = "✅" if r.get("applied") else "ℹ️"
                lines.append(
                    f"| `{r.get('productId')}` | `{r.get('optionId')}` | {r.get('currency')} {r.get('units')} | "
                    f"{r.get('targetSek', '-')} | {r.get('sePrice', '-')} | {r.get('usPrice', '-')} | "
                    f"{r.get('dePrice', '-')} | {r.get('regionCount', 0)} (v{r.get('version', '-')}) | {icon} {r.get('status')} |"
                )
            lines.append("")

        if subscription_records:
            lines.append("### 🔄 Subscriptions")
            lines.append("")
            lines.append("| Product ID | Base Plan ID | Base (excl. VAT) | Target SE | Localized SE | Localized US | Localized DE | Regions | Status |")
            lines.append("|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|")
            for r in subscription_records:
                if "Warning" in r.get("status", ""):
                    icon = "⚠️"
                elif r.get("applied"):
                    icon = "✅"
                else:
                    icon = "ℹ️"
                reg_str = f"{r.get('regionCount', 0)} (v{r.get('version', '-')})" if r.get("regionCount") else "-"
                lines.append(
                    f"| `{r.get('productId')}` | `{r.get('basePlanId')}` | {r.get('currency', '')} {r.get('units', '')} | "
                    f"{r.get('targetSek', '-')} | {r.get('sePrice', '-')} | {r.get('usPrice', '-')} | "
                    f"{r.get('dePrice', '-')} | {reg_str} | {icon} {r.get('status')} |"
                )
            lines.append("")

    elif mode == "bootstrap" and bootstrap_record:
        lines.append("### 📥 Bootstrap Catalog Details")
        lines.append("")
        lines.append("| Parameter | Value |")
        lines.append("|:---|:---|")
        lines.append(f"| **One-Time Products Exported** | `{bootstrap_record.get('oneTimeCount', 0)}` |")
        lines.append(f"| **Subscriptions Exported** | `{bootstrap_record.get('subsCount', 0)}` |")
        lines.append(f"| **Target Output File** | `{bootstrap_record.get('outputPath', config_path)}` |")
        lines.append("")

    return "\n".join(lines)


def write_summary(summary_path: str or None, content: str) -> None:
    """Appends markdown summary to the specified file (or GITHUB_STEP_SUMMARY)."""
    if not summary_path:
        return
    parent = os.path.dirname(os.path.abspath(summary_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write(content.rstrip() + "\n\n")


def main():
    parser = argparse.ArgumentParser(description="Synchronize Google Play one-time and subscription pricing.")
    parser.add_argument("--config", default="app/src/main/play/pricing.json", help="Path to pricing.json")
    parser.add_argument("--output", default=None, help="Target output file for --bootstrap (defaults to --config)")
    parser.add_argument(
        "--service-account",
        default=os.environ.get("SERVICE_ACCOUNT_FILE") or os.environ.get("PLAY_SERVICE_ACCOUNT_JSON") or os.environ.get("SERVICE_ACCOUNT_JSON"),
        help="Path to service account file or JSON string (defaults to SERVICE_ACCOUNT_FILE or SERVICE_ACCOUNT_JSON env var)",
    )
    parser.add_argument(
        "--summary-file",
        default=os.environ.get("GITHUB_STEP_SUMMARY"),
        help="Path to markdown summary output file (defaults to GITHUB_STEP_SUMMARY env var if set)",
    )
    parser.add_argument("--package-name", required=True, help="App package name")
    parser.add_argument("--product", default=None, help="Filter to a specific productId")

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--bootstrap", action="store_true", help="Bootstrap catalog configuration directly from Google Play")
    mode_group.add_argument("--apply", action="store_true", help="Execute live PATCH mutations to Google Play")
    mode_group.add_argument("--verify", action="store_true", help="Inspect live pricing and report drift without mutating")
    mode_group.add_argument("--dry-run", action="store_true", help="Preview calculated conversions (default)")

    args = parser.parse_args()

    mode = "dry-run"
    if args.bootstrap:
        mode = "bootstrap"
    elif args.apply:
        mode = "apply"
    elif args.verify:
        mode = "verify"

    if not args.service_account or not args.service_account.strip():
        err = "Service account credentials must be provided via --service-account or SERVICE_ACCOUNT_JSON environment variable."
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=False,
            config_path=args.config,
            error_message=err,
        )
        write_summary(args.summary_file, summary_md)
        parser.error(err)

    base_url = f"{BASE_PUBLISHER_URL}/{args.package_name}"
    print(f"Authenticating with Google Play Publisher API for {args.package_name}...")
    try:
        token = get_access_token(args.service_account)
    except Exception as e:
        err = f"Failed to authenticate with service account: {e}"
        print(f"[ERROR] {err}")
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=False,
            config_path=args.config,
            error_message=err,
        )
        write_summary(args.summary_file, summary_md)
        sys.exit(1)

    if args.bootstrap:
        target_out = args.output or args.config
        boot_details = {}
        ok = bootstrap_pricing(base_url, token, target_out, details=boot_details)
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=ok,
            config_path=target_out,
            bootstrap_record=boot_details,
        )
        write_summary(args.summary_file, summary_md)
        sys.exit(0 if ok else 1)

    if not os.path.exists(args.config):
        err = f"Config file '{args.config}' not found."
        print(f"[ERROR] {err}")
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=False,
            config_path=args.config,
            error_message=err,
        )
        write_summary(args.summary_file, summary_md)
        sys.exit(1)

    with open(args.config, "r", encoding="utf-8") as f:
        config = json.load(f)

    try:
        validate_config(config)
    except Exception as e:
        err = f"Configuration validation error: {e}"
        print(f"[ERROR] {err}")
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=False,
            config_path=args.config,
            error_message=err,
        )
        write_summary(args.summary_file, summary_md)
        sys.exit(1)

    if args.verify:
        print("Running in VERIFY mode (drift inspection)...")
        in_sync = True
        verify_records = []
        for item in config.get("oneTimeProducts", []):
            if args.product and item["productId"] != args.product:
                continue
            rec = {}
            if not verify_one_time_product(base_url, token, item, details=rec):
                in_sync = False
            verify_records.append(rec)

        for item in config.get("subscriptions", []):
            if args.product and item["productId"] != args.product:
                continue
            rec = {}
            if not verify_subscription(base_url, token, item, details=rec):
                in_sync = False
            verify_records.append(rec)

        print(f"\nVerification complete. Result: {'ALL IN SYNC' if in_sync else 'DRIFT DETECTED'}")
        summary_md = generate_markdown_summary(
            mode=mode,
            package_name=args.package_name,
            product_filter=args.product,
            overall_success=in_sync,
            config_path=args.config,
            verify_records=verify_records,
        )
        write_summary(args.summary_file, summary_md)
        sys.exit(0)

    apply_mode = args.apply
    if not apply_mode:
        print("Running in DRY-RUN preview mode (safe default, no store mutations)...")

    success = True
    otp_records = []
    sub_records = []

    for item in config.get("oneTimeProducts", []):
        if args.product and item["productId"] != args.product:
            continue
        rec = {}
        ok = sync_one_time_product(base_url, token, item, apply=apply_mode, details=rec)
        if not ok:
            success = False
        otp_records.append(rec)

    for item in config.get("subscriptions", []):
        if args.product and item["productId"] != args.product:
            continue
        rec = {}
        ok = sync_subscription(base_url, token, item, apply=apply_mode, details=rec)
        if not ok:
            success = False
        sub_records.append(rec)

    summary_md = generate_markdown_summary(
        mode=mode,
        package_name=args.package_name,
        product_filter=args.product,
        overall_success=success,
        config_path=args.config,
        one_time_records=otp_records,
        subscription_records=sub_records,
    )
    write_summary(args.summary_file, summary_md)

    if success:
        print("\nPricing synchronization completed successfully.")
        sys.exit(0)
    else:
        print("\nPricing synchronization encountered errors.")
        sys.exit(1)


if __name__ == "__main__":
    main()
