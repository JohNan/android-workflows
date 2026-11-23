#!/usr/bin/env python3
"""
Unit tests for actions/generate-release-notes/generate_release_notes.py
Uses standard library unittest and unittest.mock with zero external dependencies.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generate_release_notes


class TestGenerateReleaseNotes(unittest.TestCase):
    def test_supported_locales_and_defaults(self):
        """All supported Play Store locales must have localized default notes."""
        expected_locales = {"en-US", "de-DE", "es-ES", "fr-FR", "sv-SE"}
        self.assertEqual(set(generate_release_notes.SUPPORTED_LOCALES.keys()), expected_locales)
        for locale in expected_locales:
            self.assertIn(locale, generate_release_notes.DEFAULT_PLAY_NOTES)
            self.assertTrue(len(generate_release_notes.DEFAULT_PLAY_NOTES[locale]) > 0)
            self.assertLessEqual(len(generate_release_notes.DEFAULT_PLAY_NOTES[locale]), 500)

    def test_resolve_target_locales_explicit_and_auto(self):
        """Supports explicit comma-separated locales and auto-discovery from Play listings."""
        explicit = generate_release_notes.resolve_target_locales("en-US,sv-SE")
        self.assertEqual(list(explicit.keys()), ["en-US", "sv-SE"])

        with self.assertRaises(ValueError):
            generate_release_notes.resolve_target_locales("en-US,xx-YY")

        with tempfile.TemporaryDirectory() as tmpdir:
            listings = os.path.join(tmpdir, "listings")
            os.makedirs(os.path.join(listings, "de-DE"))
            os.makedirs(os.path.join(listings, "en-US"))
            os.makedirs(os.path.join(listings, "ignored-dir"))
            auto_found = generate_release_notes.resolve_target_locales("auto", listings_dir=listings)
            self.assertEqual(list(auto_found.keys()), ["en-US", "de-DE"])

            empty_listings = os.path.join(tmpdir, "missing")
            fallback = generate_release_notes.resolve_target_locales("auto", listings_dir=empty_listings)
            self.assertEqual(list(fallback.keys()), ["en-US"])

    def test_resolve_whatsnew_directory(self):
        """Resolves directory whether given a directory path or a legacy whatsnew-<locale> file path."""
        self.assertEqual(
            generate_release_notes.resolve_whatsnew_directory("distribution/whatsnew"),
            "distribution/whatsnew",
        )
        self.assertEqual(
            generate_release_notes.resolve_whatsnew_directory("distribution/whatsnew/whatsnew-en-US"),
            "distribution/whatsnew",
        )
        self.assertEqual(
            generate_release_notes.resolve_whatsnew_directory("whatsnew-en-US"),
            ".",
        )

    def test_truncate_play_notes(self):
        """Truncates notes exceeding 500 characters to 500 chars with ellipsis."""
        short_text = "  - Added SSH agent forwarding.  "
        self.assertEqual(generate_release_notes.truncate_play_notes(short_text), "- Added SSH agent forwarding.")

        long_text = "A" * 600
        truncated = generate_release_notes.truncate_play_notes(long_text)
        self.assertEqual(len(truncated), 500)
        self.assertTrue(truncated.endswith("..."))

    def test_generate_all_play_notes_without_api_key(self):
        """Returns localized default notes for all locales when GEMINI_API_KEY is missing."""
        notes = generate_release_notes.generate_all_play_notes(None, "- feat: add mosh")
        self.assertEqual(notes, generate_release_notes.DEFAULT_PLAY_NOTES)

    @patch("generate_release_notes.translate_play_notes")
    @patch("generate_release_notes.generate_play_notes")
    def test_generate_all_play_notes_with_api_key(self, mock_gen_en, mock_translate):
        """Generates en-US notes and translates into de-DE, es-ES, fr-FR, and sv-SE."""
        mock_gen_en.return_value = "- Added Mosh support.\n- Fixed terminal resize bug."
        translations = {
            "de-DE": "- Mosh-Unterstützung hinzugefügt.\n- Fehler bei Terminal-Größenänderung behoben.",
            "es-ES": "- Soporte para Mosh añadido.\n- Error de cambio de tamaño de terminal corregido.",
            "fr-FR": "- Ajout du support Mosh.\n- Correction du bug de redimensionnement du terminal.",
            "sv-SE": "- Lade till stöd för Mosh.\n- Fixade storleksändringsbugg.",
        }
        mock_translate.side_effect = lambda api_key, en_text, locale, lang_name, model: translations[locale]

        notes = generate_release_notes.generate_all_play_notes("fake-key", "raw content", is_markdown=True)

        self.assertEqual(notes["en-US"], "- Added Mosh support.\n- Fixed terminal resize bug.")
        for loc in ("de-DE", "es-ES", "fr-FR", "sv-SE"):
            self.assertEqual(notes[loc], translations[loc])
        mock_gen_en.assert_called_once_with("fake-key", "raw content", "gemini-3.1-flash-lite", is_markdown=True)
        self.assertEqual(mock_translate.call_count, 4)

    @patch("generate_release_notes.translate_play_notes")
    @patch("generate_release_notes.generate_play_notes")
    def test_generate_all_play_notes_partial_translation_failure_and_truncation(self, mock_gen_en, mock_translate):
        """Falls back to localized default when a translation fails and truncates >500 char outputs."""
        mock_gen_en.return_value = "E" * 520

        def side_effect(api_key, en_text, locale, lang_name, model):
            if locale == "de-DE":
                return "D" * 550
            if locale == "es-ES":
                return None
            if locale == "sv-SE":
                return "- Svensk notering."
            return "- Note en français."

        mock_translate.side_effect = side_effect

        notes = generate_release_notes.generate_all_play_notes("fake-key", "raw content", is_markdown=False)
        self.assertEqual(len(notes["en-US"]), 500)
        self.assertTrue(notes["en-US"].endswith("..."))
        self.assertEqual(len(notes["de-DE"]), 500)
        self.assertTrue(notes["de-DE"].endswith("..."))
        self.assertEqual(notes["es-ES"], generate_release_notes.DEFAULT_PLAY_NOTES["es-ES"])
        self.assertEqual(notes["fr-FR"], "- Note en français.")
        self.assertEqual(notes["sv-SE"], "- Svensk notering.")

    def test_write_whatsnew_files_from_dir_and_legacy_file_path(self):
        """Writes whatsnew-<locale> files for all supported languages."""
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_target = os.path.join(tmpdir, "whatsnew", "whatsnew-en-US")
            written_paths = generate_release_notes.write_whatsnew_files(
                legacy_target,
                generate_release_notes.DEFAULT_PLAY_NOTES,
            )
            self.assertEqual(len(written_paths), 5)
            for locale, expected_text in generate_release_notes.DEFAULT_PLAY_NOTES.items():
                expected_path = os.path.join(tmpdir, "whatsnew", f"whatsnew-{locale}")
                self.assertTrue(os.path.exists(expected_path))
                with open(expected_path, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), expected_text)

    @patch.dict(os.environ, {}, clear=True)
    def test_main_convert_from_markdown_with_explicit_locales(self):
        """CLI --convert-from-markdown --locales writes whatsnew files for requested locales."""
        with tempfile.TemporaryDirectory() as tmpdir:
            md_path = os.path.join(tmpdir, "release_body.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write("## Changes\n- Added multi-language release notes")

            out_dir = os.path.join(tmpdir, "distribution", "whatsnew")
            with patch.object(
                sys,
                "argv",
                [
                    "generate_release_notes.py",
                    "--locales",
                    "en-US,de-DE,es-ES,fr-FR",
                    "--convert-from-markdown",
                    md_path,
                    out_dir,
                ],
            ):
                generate_release_notes.main()

            for locale in ("en-US", "de-DE", "es-ES", "fr-FR"):
                locale_file = os.path.join(out_dir, f"whatsnew-{locale}")
                self.assertTrue(os.path.exists(locale_file), f"Missing {locale_file}")
                with open(locale_file, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), generate_release_notes.DEFAULT_PLAY_NOTES[locale])
            self.assertFalse(os.path.exists(os.path.join(out_dir, "whatsnew-sv-SE")))

    @patch("generate_release_notes.get_git_log", return_value="feat: add batch runner")
    @patch.dict(os.environ, {}, clear=True)
    def test_main_git_log_mode_creates_selected_locale_files_and_github_output(self, _mock_log):
        """CLI git log mode writes whatsnew files for selected locales and GitHub release notes."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, "distribution", "whatsnew")
            gh_out = os.path.join(tmpdir, "github_release_notes.md")
            with patch.object(
                sys,
                "argv",
                [
                    "generate_release_notes.py",
                    "--locales",
                    "en-US,sv-SE",
                    "--github-output",
                    gh_out,
                    "v1.0.0",
                    "HEAD",
                    out_dir,
                ],
            ):
                generate_release_notes.main()

            for locale in ("en-US", "sv-SE"):
                locale_file = os.path.join(out_dir, f"whatsnew-{locale}")
                self.assertTrue(os.path.exists(locale_file), f"Missing {locale_file}")
                with open(locale_file, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), generate_release_notes.DEFAULT_PLAY_NOTES[locale])

            self.assertTrue(os.path.exists(gh_out))
            with open(gh_out, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "feat: add batch runner")

    @patch("generate_release_notes.get_git_log", return_value="initial commit")
    @patch.dict(os.environ, {}, clear=True)
    def test_main_git_log_mode_with_empty_previous_tag(self, mock_log):
        """CLI handles empty string previous_tag when repository has no previous tags."""
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = os.path.join(tmpdir, "distribution", "whatsnew")
            with patch.object(
                sys,
                "argv",
                [
                    "generate_release_notes.py",
                    "",
                    "HEAD",
                    out_dir,
                ],
            ):
                generate_release_notes.main()
            mock_log.assert_called_once_with("", "HEAD")


if __name__ == "__main__":
    unittest.main()
