#!/usr/bin/env python3
"""
Unit tests for scripts/sync_play_pricing.py
Uses standard library unittest and unittest.mock with zero external dependencies.
"""

import io
import json
import os
import sys
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_play_pricing


class TestSyncPlayPricing(unittest.TestCase):
    def setUp(self):
        self.valid_config = {
            "oneTimeProducts": [
                {
                    "productId": "pro_version_unlock",
                    "purchaseOptionId": "pro-version-unlock",
                    "currencyCode": "SEK",
                    "units": "60",
                    "targetShelfPriceSEK": "75",
                }
            ],
            "subscriptions": [
                {
                    "productId": "pro_subscription_monthly",
                    "basePlanId": "monthly-renewing",
                    "currencyCode": "SEK",
                    "units": "8",
                    "targetShelfPriceSEK": "10",
                }
            ],
        }

    def test_validate_config_valid(self):
        """Valid configuration should pass validation without error."""
        try:
            sync_play_pricing.validate_config(self.valid_config)
        except Exception as e:
            self.fail(f"validate_config raised unexpected exception: {e}")

    def test_validate_config_missing_fields(self):
        """Missing required fields must raise ValueError."""
        invalid_config = {"oneTimeProducts": [{"productId": "pro_version_unlock"}]}
        with self.assertRaises(ValueError):
            sync_play_pricing.validate_config(invalid_config)

    def test_format_money(self):
        """Formats money dictionary with and without nanos correctly."""
        self.assertEqual(sync_play_pricing.format_money({"currencyCode": "SEK", "units": "75"}), "SEK 75")
        self.assertEqual(
            sync_play_pricing.format_money({"currencyCode": "USD", "units": "7", "nanos": 490000000}),
            "USD 7.490000000",
        )

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_convert_prices(self, mock_urlopen):
        """Verifies convert_prices sends correct JSON and parses conversion response."""
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "5"}, "eurPrice": {"currencyCode": "EUR", "units": "6"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "75"}}},
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_response

        res = sync_play_pricing.convert_prices("https://test.api", "mock-token", "SEK", "60", 0)
        self.assertEqual(res["regionVersion"]["version"], "2026/01")
        self.assertEqual(res["convertedRegionPrices"]["SE"]["price"]["units"], "75")

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_one_time_product_dry_run_no_patch(self, mock_urlopen, mock_convert):
        """In dry-run mode, GET is performed but PATCH is never dispatched."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "5"}, "eurPrice": {"currencyCode": "EUR", "units": "6"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "75"}}},
        }
        mock_get_resp = MagicMock()
        mock_get_resp.read.return_value = json.dumps({
            "packageName": "com.johnan.sshclient",
            "productId": "pro_version_unlock",
            "purchaseOptions": [{"purchaseOptionId": "pro-version-unlock", "regionalPricingAndAvailabilityConfigs": []}],
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_get_resp

        success = sync_play_pricing.sync_one_time_product(
            "https://test.api",
            "mock-token",
            self.valid_config["oneTimeProducts"][0],
            apply=False,
        )
        self.assertTrue(success)
        self.assertEqual(mock_urlopen.call_count, 1)

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_one_time_product_apply_dispatches_patch(self, mock_urlopen, mock_convert):
        """When apply=True, PATCH request is dispatched with correct updateMask and version."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "5"}, "eurPrice": {"currencyCode": "EUR", "units": "6"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "75"}}},
        }
        mock_get_ctx = MagicMock()
        mock_get_resp = MagicMock()
        mock_get_resp.read.return_value = json.dumps({
            "packageName": "com.johnan.sshclient",
            "productId": "pro_version_unlock",
            "purchaseOptions": [{"purchaseOptionId": "pro-version-unlock", "regionalPricingAndAvailabilityConfigs": []}],
        }).encode("utf-8")
        mock_get_ctx.__enter__.return_value = mock_get_resp

        mock_patch_ctx = MagicMock()
        mock_patch_resp = MagicMock()
        mock_patch_resp.status = 200
        mock_patch_ctx.__enter__.return_value = mock_patch_resp

        mock_urlopen.side_effect = [mock_get_ctx, mock_patch_ctx]

        success = sync_play_pricing.sync_one_time_product(
            "https://test.api",
            "mock-token",
            self.valid_config["oneTimeProducts"][0],
            apply=True,
        )
        self.assertTrue(success)
        self.assertEqual(mock_urlopen.call_count, 2)
        patch_call_req = mock_urlopen.call_args_list[1][0][0]
        self.assertEqual(patch_call_req.get_method(), "PATCH")
        self.assertIn("regionsVersion.version=2026/01", patch_call_req.full_url)
        self.assertIn("updateMask=purchaseOptions", patch_call_req.full_url)

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_subscription_missing_404_handled_gracefully(self, mock_urlopen):
        """When a subscription returns HTTP 404, it emits a warning and returns True (non-fatal)."""
        http_error = urllib.error.HTTPError(
            url="https://test.api/subscriptions/pro_subscription_monthly",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"Subscription not found"),
        )
        mock_urlopen.side_effect = http_error

        success = sync_play_pricing.sync_subscription(
            "https://test.api",
            "mock-token",
            self.valid_config["subscriptions"][0],
            apply=False,
        )
        self.assertTrue(success)

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_one_time_product_missing_404_handled_gracefully(self, mock_urlopen):
        """When a one-time product returns HTTP 404, it emits a warning and returns True (non-fatal)."""
        http_error = urllib.error.HTTPError(
            url="https://test.api/oneTimeProducts/pro_version_unlock",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"One-time product not found"),
        )
        mock_urlopen.side_effect = http_error

        details = {}
        success = sync_play_pricing.sync_one_time_product(
            "https://test.api",
            "mock-token",
            self.valid_config["oneTimeProducts"][0],
            apply=False,
            details=details,
        )
        self.assertTrue(success)
        self.assertEqual(details.get("status"), "Warning: Not created in Play Console yet")
        self.assertFalse(details.get("applied"))

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_one_time_product_missing_404_apply_creates_and_activates(self, mock_urlopen, mock_convert):
        """When apply=True and GET returns 404, creates one-time product via allowMissing=true and activates option."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "5"}, "eurPrice": {"currencyCode": "EUR", "units": "6"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "75"}}},
        }
        http_404 = urllib.error.HTTPError(
            url="https://test.api/applications/com.johnan.lexpad/oneTimeProducts/pro_version_unlock",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"Not found"),
        )
        mock_patch_ctx = MagicMock()
        mock_patch_resp = MagicMock()
        mock_patch_resp.status = 200
        mock_patch_ctx.__enter__.return_value = mock_patch_resp

        mock_act_ctx = MagicMock()
        mock_act_resp = MagicMock()
        mock_act_resp.status = 200
        mock_act_ctx.__enter__.return_value = mock_act_resp

        mock_urlopen.side_effect = [http_404, mock_patch_ctx, mock_act_ctx]

        details = {}
        success = sync_play_pricing.sync_one_time_product(
            "https://test.api/applications/com.johnan.lexpad",
            "mock-token",
            self.valid_config["oneTimeProducts"][0],
            apply=True,
            details=details,
        )
        self.assertTrue(success)
        self.assertEqual(details.get("status"), "Created & Activated")
        patch_req = mock_urlopen.call_args_list[1][0][0]
        self.assertEqual(patch_req.get_method(), "PATCH")
        self.assertIn("allowMissing=true", patch_req.full_url)
        act_req = mock_urlopen.call_args_list[2][0][0]
        self.assertEqual(act_req.get_method(), "POST")
        self.assertIn("purchaseOptions:batchUpdateStates", act_req.full_url)

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_subscription_missing_404_apply_creates_and_activates(self, mock_urlopen, mock_convert):
        """When apply=True and GET returns 404, creates subscription via POST and activates basePlan."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "1"}, "eurPrice": {"currencyCode": "EUR", "units": "1"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "10"}}},
        }
        http_404 = urllib.error.HTTPError(
            url="https://test.api/applications/com.johnan.lexpad/subscriptions/pro_subscription_monthly",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"Not found"),
        )
        mock_create_ctx = MagicMock()
        mock_create_resp = MagicMock()
        mock_create_resp.status = 200
        mock_create_ctx.__enter__.return_value = mock_create_resp

        mock_act_ctx = MagicMock()
        mock_act_resp = MagicMock()
        mock_act_resp.status = 200
        mock_act_ctx.__enter__.return_value = mock_act_resp

        mock_urlopen.side_effect = [http_404, mock_create_ctx, mock_act_ctx]

        details = {}
        success = sync_play_pricing.sync_subscription(
            "https://test.api/applications/com.johnan.lexpad",
            "mock-token",
            self.valid_config["subscriptions"][0],
            apply=True,
            details=details,
        )
        self.assertTrue(success)
        self.assertEqual(details.get("status"), "Created & Activated")
        create_req = mock_urlopen.call_args_list[1][0][0]
        self.assertEqual(create_req.get_method(), "POST")
        self.assertIn("productId=pro_subscription_monthly", create_req.full_url)
        act_req = mock_urlopen.call_args_list[2][0][0]
        self.assertEqual(act_req.get_method(), "POST")
        self.assertIn("basePlans/monthly-renewing:activate", act_req.full_url)

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_verify_one_time_product_missing_404_handled_gracefully(self, mock_urlopen):
        """When a one-time product returns HTTP 404 on verify, it emits a warning and returns True."""
        http_error = urllib.error.HTTPError(
            url="https://test.api/oneTimeProducts/pro_version_unlock",
            code=404,
            msg="Not Found",
            hdrs={},
            fp=io.BytesIO(b"One-time product not found"),
        )
        mock_urlopen.side_effect = http_error

        details = {}
        success = sync_play_pricing.verify_one_time_product(
            "https://test.api",
            "mock-token",
            self.valid_config["oneTimeProducts"][0],
            details=details,
        )
        self.assertTrue(success)
        self.assertEqual(details.get("status"), "Warning: Not created in Play Console yet")
        self.assertTrue(details.get("inSync"))

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_bootstrap_pricing(self, mock_urlopen):
        """Verifies bootstrap_pricing exports active products to target JSON file."""
        import tempfile
        mock_otp_ctx = MagicMock()
        mock_otp_resp = MagicMock()
        mock_otp_resp.read.return_value = json.dumps({
            "oneTimeProducts": [
                {
                    "productId": "pro_version_unlock",
                    "listings": [{"description": "Pro Lifetime"}],
                    "purchaseOptions": [
                        {
                            "purchaseOptionId": "pro-version-unlock",
                            "regionalPricingAndAvailabilityConfigs": [
                                {"regionCode": "SE", "price": {"currencyCode": "SEK", "units": "75"}},
                                {"regionCode": "US", "price": {"currencyCode": "USD", "units": "5", "nanos": 990000000}},
                            ],
                        }
                    ],
                }
            ]
        }).encode("utf-8")
        mock_otp_ctx.__enter__.return_value = mock_otp_resp

        mock_sub_ctx = MagicMock()
        mock_sub_resp = MagicMock()
        mock_sub_resp.read.return_value = b"{}"
        mock_sub_ctx.__enter__.return_value = mock_sub_resp

        mock_urlopen.side_effect = [mock_otp_ctx, mock_sub_ctx]

        with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as tf:
            temp_path = tf.name

        try:
            ok = sync_play_pricing.bootstrap_pricing("https://test.api", "mock-token", temp_path)
            self.assertTrue(ok)
            with open(temp_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(len(data["oneTimeProducts"]), 1)
            self.assertEqual(data["oneTimeProducts"][0]["productId"], "pro_version_unlock")
            self.assertEqual(data["oneTimeProducts"][0]["targetShelfPriceSEK"], "75")
            self.assertEqual(data["oneTimeProducts"][0]["units"], "60")
        finally:
            os.unlink(temp_path)

    def test_validate_config_with_valid_listings(self):
        """Configuration with well-formed listings must pass validation."""
        config = {
            "oneTimeProducts": [
                {
                    "productId": "pro_version_unlock",
                    "purchaseOptionId": "pro-version-unlock",
                    "currencyCode": "SEK",
                    "units": "60",
                    "listings": [
                        {"languageCode": "en-US", "title": "Pro Upgrade", "description": "Unlock Pro"},
                        {"languageCode": "sv-SE", "title": "Pro Uppgradering", "description": "Lås upp Pro"},
                    ],
                }
            ],
            "subscriptions": [
                {
                    "productId": "pro_subscription_monthly",
                    "basePlanId": "monthly-renewing",
                    "currencyCode": "SEK",
                    "units": "8",
                    "listings": [
                        {"languageCode": "en-US", "title": "Pro Monthly", "description": "Monthly subscription"},
                    ],
                }
            ],
        }
        sync_play_pricing.validate_config(config)

    def test_validate_config_with_invalid_listings(self):
        """Listings that are not lists or missing required fields must raise ValueError."""
        # Non-list listings
        invalid_1 = {
            "oneTimeProducts": [{
                "productId": "p1", "purchaseOptionId": "o1", "currencyCode": "SEK", "units": "10",
                "listings": "not-a-list",
            }]
        }
        with self.assertRaises(ValueError):
            sync_play_pricing.validate_config(invalid_1)

        # Missing field 'title'
        invalid_2 = {
            "subscriptions": [{
                "productId": "s1", "basePlanId": "b1", "currencyCode": "SEK", "units": "10",
                "listings": [{"languageCode": "en-US", "description": "No title"}],
            }]
        }
        with self.assertRaises(ValueError):
            sync_play_pricing.validate_config(invalid_2)

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_one_time_product_apply_with_listings(self, mock_urlopen, mock_convert):
        """Verifies updateMask contains 'listings' and payload includes listings when present."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "5"}, "eurPrice": {"currencyCode": "EUR", "units": "6"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "75"}}},
        }
        mock_get_ctx = MagicMock()
        mock_get_resp = MagicMock()
        mock_get_resp.read.return_value = json.dumps({
            "packageName": "com.johnan.sshclient",
            "productId": "pro_version_unlock",
            "purchaseOptions": [{"purchaseOptionId": "pro-version-unlock", "regionalPricingAndAvailabilityConfigs": []}],
        }).encode("utf-8")
        mock_get_ctx.__enter__.return_value = mock_get_resp

        mock_patch_ctx = MagicMock()
        mock_patch_resp = MagicMock()
        mock_patch_resp.status = 200
        mock_patch_ctx.__enter__.return_value = mock_patch_resp

        mock_urlopen.side_effect = [mock_get_ctx, mock_patch_ctx]

        item = {
            "productId": "pro_version_unlock",
            "purchaseOptionId": "pro-version-unlock",
            "currencyCode": "SEK",
            "units": "60",
            "listings": [
                {"languageCode": "en-US", "title": "Pro Upgrade", "description": "Lifetime access"}
            ],
        }

        success = sync_play_pricing.sync_one_time_product("https://test.api", "mock-token", item, apply=True)
        self.assertTrue(success)
        patch_call_req = mock_urlopen.call_args_list[1][0][0]
        self.assertIn("updateMask=purchaseOptions,listings", patch_call_req.full_url)
        payload = json.loads(patch_call_req.data.decode("utf-8"))
        self.assertEqual(len(payload["listings"]), 1)
        self.assertEqual(payload["listings"][0]["languageCode"], "en-US")

    @patch("sync_play_pricing.convert_prices")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_sync_subscription_apply_with_listings(self, mock_urlopen, mock_convert):
        """Verifies subscription updateMask contains 'listings' and payload includes listings."""
        mock_convert.return_value = {
            "regionVersion": {"version": "2026/01"},
            "convertedOtherRegionsPrice": {"usdPrice": {"currencyCode": "USD", "units": "1"}, "eurPrice": {"currencyCode": "EUR", "units": "1"}},
            "convertedRegionPrices": {"SE": {"price": {"currencyCode": "SEK", "units": "10"}}},
        }
        mock_get_ctx = MagicMock()
        mock_get_resp = MagicMock()
        mock_get_resp.read.return_value = json.dumps({
            "packageName": "com.johnan.sshclient",
            "productId": "pro_subscription_monthly",
            "basePlans": [{"basePlanId": "monthly-renewing", "regionalConfigs": []}],
        }).encode("utf-8")
        mock_get_ctx.__enter__.return_value = mock_get_resp

        mock_patch_ctx = MagicMock()
        mock_patch_resp = MagicMock()
        mock_patch_resp.status = 200
        mock_patch_ctx.__enter__.return_value = mock_patch_resp

        mock_urlopen.side_effect = [mock_get_ctx, mock_patch_ctx]

        item = {
            "productId": "pro_subscription_monthly",
            "basePlanId": "monthly-renewing",
            "currencyCode": "SEK",
            "units": "8",
            "listings": [
                {"languageCode": "en-US", "title": "Monthly Subscription", "description": "Billed monthly"}
            ],
        }

        success = sync_play_pricing.sync_subscription("https://test.api", "mock-token", item, apply=True)
        self.assertTrue(success)
        patch_call_req = mock_urlopen.call_args_list[1][0][0]
        self.assertIn("updateMask=basePlans,listings", patch_call_req.full_url)
        payload = json.loads(patch_call_req.data.decode("utf-8"))
        self.assertEqual(len(payload["listings"]), 1)
        self.assertEqual(payload["listings"][0]["languageCode"], "en-US")

    @patch("sys.argv", ["sync_play_pricing.py"])
    @patch.dict(os.environ, {}, clear=True)
    def test_main_missing_service_account_raises_error(self):
        """When no service account is provided via CLI or env var, main() should exit with code 2."""
        with patch("sys.argv", ["sync_play_pricing.py", "--package-name", "com.johnan.sshclient"]):
            with self.assertRaises(SystemExit) as cm:
                sync_play_pricing.main()
            self.assertEqual(cm.exception.code, 2)

    @patch.dict(os.environ, {"SERVICE_ACCOUNT_JSON": '{"client_email": "test@test.iam.gserviceaccount.com"}'})
    @patch("sync_play_pricing.get_access_token")
    @patch("sync_play_pricing.sync_one_time_product")
    @patch("sync_play_pricing.sync_subscription")
    def test_main_service_account_from_env_var(self, mock_sync_sub, mock_sync_otp, mock_token):
        """When SERVICE_ACCOUNT_JSON is set, main() uses it without requiring --service-account CLI arg."""
        import tempfile
        mock_token.return_value = "mock-token"
        mock_sync_otp.return_value = True
        mock_sync_sub.return_value = True

        with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as cf:
            json.dump(self.valid_config, cf)
            cfg_path = cf.name

        try:
            with patch("sys.argv", ["sync_play_pricing.py", "--package-name", "com.johnan.sshclient", "--config", cfg_path, "--dry-run"]):
                with self.assertRaises(SystemExit) as cm:
                    sync_play_pricing.main()
                self.assertEqual(cm.exception.code, 0)
            mock_token.assert_called_once_with('{"client_email": "test@test.iam.gserviceaccount.com"}')
        finally:
            os.unlink(cfg_path)

    @patch.dict(os.environ, {}, clear=True)
    @patch("sync_play_pricing.get_access_token")
    @patch("sync_play_pricing.sync_one_time_product")
    @patch("sync_play_pricing.sync_subscription")
    def test_main_service_account_from_cli_arg(self, mock_sync_sub, mock_sync_otp, mock_token):
        """When --service-account is passed via CLI, main() forwards the path to get_access_token."""
        import tempfile
        mock_token.return_value = "mock-token"
        mock_sync_otp.return_value = True
        mock_sync_sub.return_value = True

        with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as cf:
            json.dump(self.valid_config, cf)
            cfg_path = cf.name

        try:
            with patch("sys.argv", ["sync_play_pricing.py", "--package-name", "com.johnan.sshclient", "--service-account", "/tmp/mock-sa.json", "--config", cfg_path, "--dry-run"]):
                with self.assertRaises(SystemExit) as cm:
                    sync_play_pricing.main()
                self.assertEqual(cm.exception.code, 0)
            mock_token.assert_called_once_with("/tmp/mock-sa.json")
        finally:
            os.unlink(cfg_path)

    @patch("sync_play_pricing.build_jwt_assertion")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_get_access_token_from_inline_json(self, mock_urlopen, mock_jwt):
        """Verifies get_access_token parses raw JSON strings directly."""
        mock_jwt.return_value = "mock.jwt.token"
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"access_token": "ya29.test_token"}).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        sa_json = json.dumps({"client_email": "test@test.com", "private_key": "fake-key"})
        token = sync_play_pricing.get_access_token(sa_json)
        self.assertEqual(token, "ya29.test_token")
        mock_jwt.assert_called_once_with("test@test.com", "fake-key", "https://oauth2.googleapis.com/token")

    @patch("sync_play_pricing.build_jwt_assertion")
    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_get_access_token_from_file(self, mock_urlopen, mock_jwt):
        """Verifies get_access_token reads service account JSON from file path."""
        import tempfile
        mock_jwt.return_value = "mock.jwt.token"
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"access_token": "ya29.file_token"}).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as tf:
            json.dump({"client_email": "file@test.com", "private_key": "file-fake-key"}, tf)
            temp_path = tf.name

        try:
            token = sync_play_pricing.get_access_token(temp_path)
            self.assertEqual(token, "ya29.file_token")
            mock_jwt.assert_called_once_with("file@test.com", "file-fake-key", "https://oauth2.googleapis.com/token")
        finally:
            os.unlink(temp_path)

    def test_get_access_token_missing_file_raises_filenotfound(self):
        """Verifies get_access_token raises FileNotFoundError when passed a non-existent file path."""
        with self.assertRaises(FileNotFoundError):
            sync_play_pricing.get_access_token("/non/existent/path/credentials.json")

    def test_generate_markdown_summary_apply_and_dry_run(self):
        """Verifies markdown summary formats one-time and subscription tables correctly."""
        otp_records = [{
            "productId": "pro_version_unlock",
            "optionId": "pro-version-unlock",
            "currency": "SEK",
            "units": "60",
            "targetSek": "SEK 75",
            "regionCount": 174,
            "version": "2026/01",
            "sePrice": "SEK 75",
            "usPrice": "USD 5.99",
            "dePrice": "EUR 6.49",
            "applied": True,
            "status": "Patched",
        }]
        sub_records = [{
            "productId": "pro_subscription_monthly",
            "basePlanId": "monthly-renewing",
            "currency": "SEK",
            "units": "8",
            "targetSek": "SEK 10",
            "regionCount": 174,
            "version": "2026/01",
            "sePrice": "SEK 10",
            "usPrice": "USD 0.79",
            "dePrice": "EUR 0.79",
            "applied": True,
            "status": "Patched",
        }]
        md = sync_play_pricing.generate_markdown_summary(
            mode="apply",
            package_name="com.johnan.sshclient",
            product_filter=None,
            overall_success=True,
            one_time_records=otp_records,
            subscription_records=sub_records,
        )
        self.assertIn("Google Play Catalog Pricing Sync Summary", md)
        self.assertIn("`APPLY`", md)
        self.assertIn("✅ **Applied Successfully**", md)
        self.assertIn("pro_version_unlock", md)
        self.assertIn("pro_subscription_monthly", md)
        self.assertIn("SEK 75", md)
        self.assertIn("USD 5.99", md)

    def test_generate_markdown_summary_verify_drift(self):
        """Verifies markdown summary formats drift detection results."""
        verify_records = [
            {
                "productId": "pro_version_unlock",
                "type": "One-Time",
                "optionId": "pro-version-unlock",
                "targetSek": "SEK 75",
                "liveSePrice": "SEK 49",
                "liveUsPrice": "USD 4.49",
                "inSync": False,
                "status": "Drift Detected",
            }
        ]
        md = sync_play_pricing.generate_markdown_summary(
            mode="verify",
            package_name="com.johnan.sshclient",
            product_filter="pro_version_unlock",
            overall_success=False,
            verify_records=verify_records,
        )
        self.assertIn("⚠️ **Drift Detected**", md)
        self.assertIn("Price Drift Verification Details", md)
        self.assertIn("SEK 49", md)
        self.assertIn("Drift Detected", md)

    def test_generate_markdown_summary_error(self):
        """Verifies markdown summary formats failure caution block when error occurs."""
        md = sync_play_pricing.generate_markdown_summary(
            mode="apply",
            package_name="com.johnan.sshclient",
            product_filter=None,
            overall_success=False,
            error_message="Config file missing",
        )
        self.assertIn("❌ **Failed**", md)
        self.assertIn("Config file missing", md)

    def test_write_summary(self):
        """Verifies write_summary creates file and appends content without error."""
        import tempfile
        with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as tf:
            path = tf.name

        try:
            sync_play_pricing.write_summary(path, "## Test Summary 1")
            sync_play_pricing.write_summary(path, "## Test Summary 2")
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("Test Summary 1", content)
            self.assertIn("Test Summary 2", content)
        finally:
            os.unlink(path)

    @patch("sync_play_pricing.urllib.request.urlopen")
    def test_verify_subscription_in_sync_and_drift(self, mock_urlopen):
        """Verifies verify_subscription identifies matching and drifting subscription prices."""
        # 1. Matching price
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({
            "productId": "pro_subscription_monthly",
            "basePlans": [{
                "basePlanId": "monthly-renewing",
                "regionalConfigs": [
                    {"regionCode": "SE", "price": {"currencyCode": "SEK", "units": "10"}},
                    {"regionCode": "US", "price": {"currencyCode": "USD", "units": "1"}},
                ],
            }],
        }).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mock_resp

        item = {
            "productId": "pro_subscription_monthly",
            "basePlanId": "monthly-renewing",
            "targetShelfPriceSEK": "10",
        }
        details_match = {}
        in_sync = sync_play_pricing.verify_subscription("https://test.api", "token", item, details=details_match)
        self.assertTrue(in_sync)
        self.assertEqual(details_match["status"], "In Sync")

        # 2. Drifting price
        details_drift = {}
        item_drift = {
            "productId": "pro_subscription_monthly",
            "basePlanId": "monthly-renewing",
            "targetShelfPriceSEK": "15",
        }
        not_in_sync = sync_play_pricing.verify_subscription("https://test.api", "token", item_drift, details=details_drift)
        self.assertFalse(not_in_sync)
        self.assertEqual(details_drift["status"], "Drift Detected")

    @patch.dict(os.environ, {"SERVICE_ACCOUNT_JSON": '{"client_email": "test@test.com"}'})
    @patch("sync_play_pricing.get_access_token")
    @patch("sync_play_pricing.sync_one_time_product")
    @patch("sync_play_pricing.sync_subscription")
    def test_main_writes_summary_file(self, mock_sync_sub, mock_sync_otp, mock_token):
        """Verifies main writes markdown summary to specified summary file."""
        import tempfile
        mock_token.return_value = "token"
        mock_sync_otp.return_value = True
        mock_sync_sub.return_value = True

        with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as tf, \
                tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as cf:
            summary_path = tf.name
            json.dump(self.valid_config, cf)
            cfg_path = cf.name

        try:
            with patch("sys.argv", ["sync_play_pricing.py", "--package-name", "com.johnan.sshclient", "--config", cfg_path, "--summary-file", summary_path, "--dry-run"]):
                with self.assertRaises(SystemExit) as cm:
                    sync_play_pricing.main()
                self.assertEqual(cm.exception.code, 0)

            with open(summary_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("Google Play Catalog Pricing Sync Summary", content)
            self.assertIn("DRY-RUN", content)
        finally:
            os.unlink(summary_path)
            os.unlink(cfg_path)


if __name__ == "__main__":
    unittest.main()
