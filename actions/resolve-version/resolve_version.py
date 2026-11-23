#!/usr/bin/env python3
"""Deterministic SemVer 2.0.0 version resolver for Android release workflows."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
import time
from typing import Iterable, Optional

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
STABLE_OVERRIDE_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class SemVer:
    """Comparable SemVer 2.0.0 tag representation."""

    major: int
    minor: int
    patch: int
    prerelease: Optional[str]
    raw_tag: str

    @property
    def base_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    @property
    def base_str(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    @property
    def is_prerelease(self) -> bool:
        return self.prerelease is not None

    def bump_patch(self) -> SemVer:
        next_ver = f"{self.major}.{self.minor}.{self.patch + 1}"
        return SemVer(self.major, self.minor, self.patch + 1, None, f"v{next_ver}")

    def _prerelease_key(self) -> tuple[tuple[int, int | str], ...]:
        assert self.prerelease is not None
        parts: list[tuple[int, int | str]] = []
        for ident in self.prerelease.split("."):
            if ident.isdigit():
                parts.append((0, int(ident)))
            else:
                parts.append((1, ident))
        return tuple(parts)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        if self.base_tuple != other.base_tuple:
            return self.base_tuple < other.base_tuple
        if self.prerelease is None and other.prerelease is None:
            return False
        if self.prerelease is None:
            return False
        if other.prerelease is None:
            return True
        return self._prerelease_key() < other._prerelease_key()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        if self.base_tuple != other.base_tuple:
            return False
        if self.prerelease is None and other.prerelease is None:
            return True
        if self.prerelease is None or other.prerelease is None:
            return False
        return self._prerelease_key() == other._prerelease_key()


def parse_semver(tag: str) -> Optional[SemVer]:
    """Parse a tag like 'v1.1.0' or '1.0.4-internal.2' into SemVer, or None."""
    cleaned = tag.strip()
    match = SEMVER_RE.match(cleaned)
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = match.group(4)
    return SemVer(major=major, minor=minor, patch=patch, prerelease=prerelease, raw_tag=cleaned)


def parse_stable_override(value: str) -> Optional[tuple[int, int, int]]:
    """Parse a strict X.Y.Z (optional leading v) version override."""
    match = STABLE_OVERRIDE_RE.match(value.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _run_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def get_all_git_tags() -> list[str]:
    res = _run_command(["git", "tag", "-l"])
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def get_merged_git_tags(ref: str = "HEAD") -> list[str]:
    res = _run_command(["git", "tag", "--merged", ref])
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def get_commit_count(ref: str = "HEAD") -> Optional[int]:
    res = _run_command(["git", "rev-list", "--count", ref])
    if res.returncode != 0:
        return None
    try:
        return int(res.stdout.strip())
    except ValueError:
        return None


def fetch_github_releases(repo: Optional[str] = None) -> tuple[list[dict], list[dict]]:
    """Return (published_stable_releases, active_draft_releases) from GitHub API."""
    endpoint = f"repos/{repo}/releases?per_page=100" if repo else "repos/{owner}/{repo}/releases?per_page=100"
    res = _run_command(["gh", "api", "--paginate", "--slurp", endpoint])
    if res.returncode != 0:
        err = res.stderr.strip() or f"exit code {res.returncode}"
        print(f"::warning::Unable to query GitHub releases via gh api ({err}); falling back to git tags.", file=sys.stderr)
        return ([], [])

    try:
        raw_pages = json.loads(res.stdout or "[]")
    except json.JSONDecodeError as exc:
        print(f"::warning::Invalid JSON from gh api ({exc}); falling back to git tags.", file=sys.stderr)
        return ([], [])

    releases: list[dict] = []
    if isinstance(raw_pages, list):
        for item in raw_pages:
            if isinstance(item, list):
                releases.extend(r for r in item if isinstance(r, dict))
            elif isinstance(item, dict):
                releases.append(item)

    published_stable: list[dict] = []
    active_drafts: list[dict] = []
    for rel in releases:
        if rel.get("prerelease"):
            continue
        if rel.get("draft"):
            active_drafts.append(rel)
        else:
            published_stable.append(rel)

    return (published_stable, active_drafts)


def highest_semver(tags: Iterable[str], stable_only: bool = False) -> Optional[SemVer]:
    parsed: list[SemVer] = []
    for tag in tags:
        sv = parse_semver(tag)
        if sv is None:
            continue
        if stable_only and sv.is_prerelease:
            continue
        parsed.append(sv)
    return max(parsed) if parsed else None


def resolve_release(release_tag: str, now_epoch: Optional[int] = None) -> dict[str, str]:
    """Resolve version fields strictly from an explicit release tag."""
    tag = (release_tag or "").strip()
    sv = parse_semver(tag)
    if sv is None:
        raise ValueError(f"Invalid or missing release tag '{release_tag}'. Expected SemVer like v1.1.0.")
    epoch = int(time.time()) if now_epoch is None else now_epoch
    return {
        "version_code": str(epoch),
        "version_name": sv.base_str,
        "tag_name": sv.raw_tag,
    }


def resolve_draft(
    published_stable: list[dict],
    active_drafts: list[dict],
    git_tags: list[str],
    commit_count: Optional[int],
) -> dict[str, str]:
    """Resolve next draft release version while preserving manually bumped drafts & titles."""
    pub_tags = [r.get("tag_name", "") for r in published_stable if r.get("tag_name")]
    latest_published = highest_semver(pub_tags, stable_only=True)
    if latest_published is None:
        latest_published = highest_semver(git_tags, stable_only=True)

    if latest_published is None:
        default_sv = SemVer(1, 0, 0, None, "v1.0.0")
        previous_tag = ""
    else:
        default_sv = latest_published.bump_patch()
        previous_tag = latest_published.raw_tag

    candidate_drafts: list[tuple[SemVer, dict]] = []
    for draft in active_drafts:
        d_tag = (draft.get("tag_name") or "").strip()
        d_sv = parse_semver(d_tag)
        if d_sv is None or d_sv.is_prerelease:
            continue
        if latest_published is None or d_sv > latest_published:
            candidate_drafts.append((d_sv, draft))

    if candidate_drafts:
        best_sv, best_draft = max(candidate_drafts, key=lambda pair: pair[0])
        tag_name = (best_draft.get("tag_name") or "").strip() or f"v{best_sv.base_str}"
        release_name = (best_draft.get("name") or "").strip() or tag_name
        version_name = best_sv.base_str
    else:
        version_name = default_sv.base_str
        tag_name = f"v{version_name}"
        release_name = tag_name

    version_code = str(commit_count if commit_count is not None else 1)
    return {
        "version_code": version_code,
        "version_name": version_name,
        "tag_name": tag_name,
        "release_name": release_name,
        "previous_tag": previous_tag,
    }


def resolve_prerelease(
    track: str,
    published_stable: list[dict],
    active_drafts: list[dict],
    all_git_tags: list[str],
    merged_git_tags: list[str],
    version_override: str = "",
    now_epoch: Optional[int] = None,
) -> dict[str, str]:
    """Resolve base version, track iteration, and previous_tag for a pre-release."""
    clean_track = track.strip()
    if not clean_track or not re.match(r"^[0-9A-Za-z]+$", clean_track):
        raise ValueError(f"Invalid track '{track}'.")

    override = version_override.strip()
    if override:
        parsed_override = parse_stable_override(override)
        if parsed_override is None:
            raise ValueError(f"Invalid version override '{override}'. Expected X.Y.Z or vX.Y.Z.")
        base_tuple = parsed_override
    else:
        pub_tags = [r.get("tag_name", "") for r in published_stable if r.get("tag_name")]
        latest_pub = highest_semver([*pub_tags, *all_git_tags], stable_only=True)
        lp_base = latest_pub.base_tuple if latest_pub else (0, 0, 0)

        candidates: list[tuple[int, int, int]] = [
            (1, 0, 0) if latest_pub is None else (latest_pub.major, latest_pub.minor, latest_pub.patch + 1)
        ]

        for draft in active_drafts:
            d_sv = parse_semver(draft.get("tag_name") or "")
            if d_sv is not None and not d_sv.is_prerelease and d_sv.base_tuple > lp_base:
                candidates.append(d_sv.base_tuple)

        for tag in all_git_tags:
            t_sv = parse_semver(tag)
            if t_sv is not None and t_sv.is_prerelease and t_sv.base_tuple > lp_base:
                candidates.append(t_sv.base_tuple)

        base_tuple = max(candidates)

    base_version = f"{base_tuple[0]}.{base_tuple[1]}.{base_tuple[2]}"
    iter_re = re.compile(rf"^v?{re.escape(base_version)}-{re.escape(clean_track)}\.(\d+)$")
    max_iter = -1
    for tag in all_git_tags:
        match = iter_re.match(tag.strip())
        if match:
            max_iter = max(max_iter, int(match.group(1)))

    next_iter = max_iter + 1
    full_version_name = f"{base_version}-{clean_track}.{next_iter}"
    tag_name = f"v{full_version_name}"

    prev_sv = highest_semver(merged_git_tags, stable_only=False)
    previous_tag = prev_sv.raw_tag if prev_sv else ""

    epoch = int(time.time()) if now_epoch is None else now_epoch
    return {
        "version_code": str(epoch),
        "base_version": base_version,
        "version_name": full_version_name,
        "full_version_name": full_version_name,
        "tag_name": tag_name,
        "previous_tag": previous_tag,
    }


def resolve_debug(
    merged_git_tags: list[str],
    commit_count: Optional[int],
    version_override: str = "",
    now_epoch: Optional[int] = None,
) -> dict[str, str]:
    """Resolve version fields for debug APK builds."""
    override = version_override.strip()
    if override:
        version_name = override[1:] if override.startswith("v") else override
    else:
        best_sv = highest_semver(merged_git_tags, stable_only=False)
        version_name = best_sv.base_str if best_sv else "1.0-dev"

    if commit_count is not None:
        version_code = str(commit_count)
    else:
        epoch = int(time.time()) if now_epoch is None else now_epoch
        version_code = str(epoch)

    return {
        "version_name": version_name,
        "version_code": version_code,
        "VERSION_NAME": version_name,
        "VERSION_CODE": version_code,
    }


def write_github_kv_file(path: Optional[str], values: dict[str, str]) -> None:
    """Append single-line key=value pairs safely to GITHUB_ENV or GITHUB_OUTPUT."""
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"Invalid multiline value for GitHub variable '{key}'.")
            handle.write(f"{key}={value}\n")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic SemVer resolver for Android CI/CD workflows.")
    subparsers = parser.add_subparsers(dest="mode", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--github-env", default="", help="Path to GITHUB_ENV file")
    common.add_argument("--github-output", default="", help="Path to GITHUB_OUTPUT file")
    common.add_argument("--repo", default="", help="Optional owner/repo slug for GitHub Releases API")

    p_release = subparsers.add_parser("release", parents=[common], help="Resolve version for published production release")
    p_release.add_argument("--release-tag", default="", help="Authoritative release tag (e.g. github.event.release.tag_name)")

    subparsers.add_parser("draft", parents=[common], help="Resolve version for release-drafter")

    p_pre = subparsers.add_parser("prerelease", parents=[common], help="Resolve version for pre-release track")
    p_pre.add_argument("--track", required=True, help="Pre-release track (internal, alpha, beta)")
    p_pre.add_argument("--version-override", default="", help="Optional manual X.Y.Z base version override")

    p_debug = subparsers.add_parser("debug", parents=[common], help="Resolve version for debug APK build")
    p_debug.add_argument("--version-override", default="", help="Optional manual version name override")

    args = parser.parse_args(argv)
    repo = args.repo.strip() or None

    try:
        if args.mode == "release":
            tag = args.release_tag.strip() or os.environ.get("GITHUB_REF_NAME", "").strip()
            result = resolve_release(tag)
        elif args.mode == "draft":
            published_stable, active_drafts = fetch_github_releases(repo=repo)
            result = resolve_draft(
                published_stable=published_stable,
                active_drafts=active_drafts,
                git_tags=get_all_git_tags(),
                commit_count=get_commit_count(),
            )
        elif args.mode == "prerelease":
            published_stable, active_drafts = fetch_github_releases(repo=repo)
            result = resolve_prerelease(
                track=args.track,
                published_stable=published_stable,
                active_drafts=active_drafts,
                all_git_tags=get_all_git_tags(),
                merged_git_tags=get_merged_git_tags("HEAD"),
                version_override=args.version_override,
            )
        elif args.mode == "debug":
            result = resolve_debug(
                merged_git_tags=get_merged_git_tags("HEAD"),
                commit_count=get_commit_count(),
                version_override=args.version_override,
            )
        else:
            raise ValueError(f"Unsupported mode: {args.mode}")
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    write_github_kv_file(args.github_env, result)
    write_github_kv_file(args.github_output, result)

    for key, value in result.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
