#!/usr/bin/env python3
"""Unit tests for actions/resolve-version/resolve_version.py."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_version


class TestResolveVersion(unittest.TestCase):
    def test_semver_ordering(self):
        """Stable version ranks above its own prerelease; numeric prerelease segments compare numerically."""
        v110 = resolve_version.parse_semver("v1.1.0")
        v110_int2 = resolve_version.parse_semver("v1.1.0-internal.2")
        v110_int10 = resolve_version.parse_semver("v1.1.0-internal.10")
        v104_int2 = resolve_version.parse_semver("v1.0.4-internal.2")
        no_v = resolve_version.parse_semver("1.1.0")

        self.assertIsNotNone(v110)
        self.assertEqual(v110, no_v)
        self.assertGreater(v110, v110_int10)
        self.assertGreater(v110_int10, v110_int2)
        self.assertGreater(v110_int2, v104_int2)
        self.assertGreater(v110, v104_int2)
        self.assertIsNone(resolve_version.parse_semver("not-a-version"))

    def test_release_mode_uses_authoritative_tag(self):
        """Reproduces v1.1.0 vs v1.0.4-internal.2: explicit release tag always wins."""
        res = resolve_version.resolve_release("v1.1.0", now_epoch=1795417781)
        self.assertEqual(res["version_name"], "1.1.0")
        self.assertEqual(res["tag_name"], "v1.1.0")
        self.assertEqual(res["version_code"], "1795417781")

        res_no_v = resolve_version.resolve_release("1.2.3", now_epoch=1795417781)
        self.assertEqual(res_no_v["version_name"], "1.2.3")
        self.assertEqual(res_no_v["tag_name"], "1.2.3")

    def test_release_mode_rejects_empty_or_invalid_tag(self):
        """Empty or non-SemVer release tags must fail fast."""
        with self.assertRaises(ValueError):
            resolve_version.resolve_release("")
        with self.assertRaises(ValueError):
            resolve_version.resolve_release("latest")

    def test_draft_mode_default_patch_bump(self):
        """With v1.1.0 published and no higher draft, draft resolves to v1.1.1."""
        res = resolve_version.resolve_draft(
            published_stable=[{"tag_name": "v1.0.3"}, {"tag_name": "v1.1.0"}],
            active_drafts=[],
            git_tags=["v1.0.3", "v1.0.4-internal.2", "v1.1.0"],
            commit_count=32,
        )
        self.assertEqual(res["version_name"], "1.1.1")
        self.assertEqual(res["tag_name"], "v1.1.1")
        self.assertEqual(res["release_name"], "v1.1.1")
        self.assertEqual(res["previous_tag"], "v1.1.0")
        self.assertEqual(res["version_code"], "32")

    def test_draft_mode_preserves_bumped_draft_and_custom_title(self):
        """Manually bumped draft > latest_published is preserved along with priority tags in title."""
        res = resolve_version.resolve_draft(
            published_stable=[{"tag_name": "v1.0.3"}],
            active_drafts=[{"tag_name": "v1.1.0", "name": "v1.1.0 [critical]"}],
            git_tags=["v1.0.3"],
            commit_count=28,
        )
        self.assertEqual(res["version_name"], "1.1.0")
        self.assertEqual(res["tag_name"], "v1.1.0")
        self.assertEqual(res["release_name"], "v1.1.0 [critical]")
        self.assertEqual(res["previous_tag"], "v1.0.3")

    def test_draft_mode_ignores_stale_draft_not_greater_than_published(self):
        """Stale drafts <= latest published are ignored in favor of patch bump."""
        res = resolve_version.resolve_draft(
            published_stable=[{"tag_name": "v1.1.0"}],
            active_drafts=[{"tag_name": "v1.0.4", "name": "v1.0.4"}],
            git_tags=["v1.1.0"],
            commit_count=33,
        )
        self.assertEqual(res["version_name"], "1.1.1")
        self.assertEqual(res["tag_name"], "v1.1.1")

    def test_draft_mode_fresh_repo_fallback(self):
        """Repository without releases or tags starts at 1.0.0."""
        res = resolve_version.resolve_draft(
            published_stable=[],
            active_drafts=[],
            git_tags=[],
            commit_count=1,
        )
        self.assertEqual(res["version_name"], "1.0.0")
        self.assertEqual(res["tag_name"], "v1.0.0")
        self.assertEqual(res["previous_tag"], "")

    def test_prerelease_after_colocated_v110_and_v104_internal2(self):
        """Fixes regression where v1.0.4-internal.2 and v1.1.0 share a commit."""
        res = resolve_version.resolve_prerelease(
            track="internal",
            published_stable=[{"tag_name": "v1.1.0"}],
            active_drafts=[],
            all_git_tags=["v1.0.3", "v1.0.4-internal.0", "v1.0.4-internal.1", "v1.0.4-internal.2", "v1.1.0"],
            merged_git_tags=["v1.0.3", "v1.0.4-internal.2", "v1.1.0"],
            now_epoch=1795420000,
        )
        self.assertEqual(res["base_version"], "1.1.1")
        self.assertEqual(res["full_version_name"], "1.1.1-internal.0")
        self.assertEqual(res["tag_name"], "v1.1.1-internal.0")
        self.assertEqual(res["previous_tag"], "v1.1.0")
        self.assertEqual(res["version_code"], "1795420000")

    def test_prerelease_honors_bumped_draft_and_increments_track(self):
        """Bumped v1.2.0 draft drives 1.2.0-internal.0 then 1.2.0-internal.1."""
        first = resolve_version.resolve_prerelease(
            track="internal",
            published_stable=[{"tag_name": "v1.0.3"}],
            active_drafts=[{"tag_name": "v1.2.0", "name": "v1.2.0"}],
            all_git_tags=["v1.0.3", "v1.0.4-internal.1"],
            merged_git_tags=["v1.0.3", "v1.0.4-internal.1"],
            now_epoch=100,
        )
        self.assertEqual(first["base_version"], "1.2.0")
        self.assertEqual(first["full_version_name"], "1.2.0-internal.0")

        second = resolve_version.resolve_prerelease(
            track="internal",
            published_stable=[{"tag_name": "v1.0.3"}],
            active_drafts=[{"tag_name": "v1.2.0", "name": "v1.2.0"}],
            all_git_tags=["v1.0.3", "v1.0.4-internal.1", "v1.2.0-internal.0"],
            merged_git_tags=["v1.0.3", "v1.2.0-internal.0"],
            now_epoch=200,
        )
        self.assertEqual(second["base_version"], "1.2.0")
        self.assertEqual(second["full_version_name"], "1.2.0-internal.1")
        self.assertEqual(second["previous_tag"], "v1.2.0-internal.0")

    def test_prerelease_offline_fallback_and_override(self):
        """Offline git-tag fallback and explicit --version-override both work."""
        offline = resolve_version.resolve_prerelease(
            track="alpha",
            published_stable=[],
            active_drafts=[],
            all_git_tags=["v1.1.0", "v1.0.4-internal.2"],
            merged_git_tags=["v1.1.0", "v1.0.4-internal.2"],
            now_epoch=300,
        )
        self.assertEqual(offline["full_version_name"], "1.1.1-alpha.0")

        overridden = resolve_version.resolve_prerelease(
            track="beta",
            published_stable=[{"tag_name": "v1.1.0"}],
            active_drafts=[],
            all_git_tags=["v1.1.0"],
            merged_git_tags=["v1.1.0"],
            version_override="v2.0.0",
            now_epoch=400,
        )
        self.assertEqual(overridden["base_version"], "2.0.0")
        self.assertEqual(overridden["full_version_name"], "2.0.0-beta.0")

    def test_debug_mode(self):
        """Debug mode resolves highest SemVer tag on HEAD, supports override, and falls back to 1.0-dev."""
        multi = resolve_version.resolve_debug(["v1.0.4-internal.2", "v1.1.0"], commit_count=32)
        self.assertEqual(multi["version_name"], "1.1.0")
        self.assertEqual(multi["VERSION_NAME"], "1.1.0")
        self.assertEqual(multi["version_code"], "32")
        self.assertEqual(multi["VERSION_CODE"], "32")

        override = resolve_version.resolve_debug(["v1.1.0"], commit_count=32, version_override="v1.5.0")
        self.assertEqual(override["version_name"], "1.5.0")

        empty = resolve_version.resolve_debug([], commit_count=None, now_epoch=500)
        self.assertEqual(empty["version_name"], "1.0-dev")
        self.assertEqual(empty["version_code"], "500")

    def test_cli_writes_github_env_and_output(self):
        """CLI writes outputs to --github-env and --github-output cleanly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = os.path.join(tmpdir, "env")
            out_file = os.path.join(tmpdir, "out")
            with patch("resolve_version.get_commit_count", return_value=42), patch(
                "resolve_version.get_merged_git_tags", return_value=["v1.0.4-internal.2", "v1.1.0"]
            ):
                rc = resolve_version.main(
                    ["debug", "--github-env", env_file, "--github-output", out_file]
                )
            self.assertEqual(rc, 0)
            with open(env_file, "r", encoding="utf-8") as fh:
                env_content = fh.read()
            self.assertIn("version_name=1.1.0\n", env_content)
            self.assertIn("VERSION_NAME=1.1.0\n", env_content)
            with open(out_file, "r", encoding="utf-8") as fh:
                out_content = fh.read()
            self.assertIn("version_code=42\n", out_content)


if __name__ == "__main__":
    unittest.main()
