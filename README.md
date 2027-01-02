# JohNan/android-workflows

Shared GitHub Actions reusable workflows and composite actions for `JohNan` and `JN-Apps` Android repositories.

## Cross-Repo Access
This repository is **public** so reusable workflows and composite actions can be called from both `JohNan/*` personal repositories and `JN-Apps/*` organization repositories.

> **Important (Cross-Owner Secrets):** GitHub Actions silently ignores `secrets: inherit` when a caller workflow belongs to a different account/organization (e.g., `JN-Apps/*` calling `JohNan/android-workflows`). Cross-owner callers **must** pass declared secrets explicitly by name (e.g., `SERVICE_ACCOUNT_JSON: ${{ secrets.SERVICE_ACCOUNT_JSON }}`, `KEYSTORE_BASE64: ${{ secrets.KEYSTORE_BASE64 }}`, `GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}`, `GH_PACKAGES_TOKEN: ${{ secrets.GH_PACKAGES_TOKEN }}`).

## Reusable Workflows (`@v1`)
- `.github/workflows/android-release.yml` — Production AAB build, deterministic SemVer resolution from `github.event.release.tag_name`, Google Play upload, store listings publish, and optional Play Billing pricing sync.
- `.github/workflows/android-pre-release.yml` — Pre-release (`internal`/`alpha`/`beta`) build with bumped-draft-aware SemVer calculation and reusable AAB matching restricted to the resolved base version.
- `.github/workflows/release-drafter.yml` — Draft release updater that preserves manually bumped draft tags and custom release titles.
- `.github/workflows/build-debug.yml` — Debug APK builder & test runner.
- `.github/workflows/publish-store-listings.yml` — Two-pass Play Store listing publisher (text first, then graphics) with optional pricing sync.
- `.github/workflows/sync-play-pricing.yml` — Play Billing Monetization API v3 catalog sync.

## Versioning
Callers pin to `@v1` (a moving major tag pointing to the latest compatible `v1.x.y` release).
