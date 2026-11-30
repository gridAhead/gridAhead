# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project website (`apps/docs`), built with Blume: landing page, docs and blog, English and German locales.
- `nap_tool` app (`apps/nap_tool`): downloads grid expansion plan documents from VNBdigital, extracts their tables with several tools and lets reviewers accept normalized CSV output ([#2](https://github.com/gridAhead/gridAhead/pull/2)).
- gridAhead logo, favicon and Apple touch icon; partner and funder logos on the website and in the README.
- Cloudflare Wrangler configuration for deploying the website.
- This changelog.

### Changed

- Landing page: replace the grid mockup with a stylized map ([#9](https://github.com/gridAhead/gridAhead/issues/9)).

### Fixed

- `nap-tool download` without `--document` fetches only the newest registered document per DSO, no longer the 88 older reports migrated from the legacy database; fetch an older one with `--document <id>` ([#32](https://github.com/gridAhead/gridAhead/pull/32)).

[Unreleased]: https://github.com/gridAhead/gridAhead/commits/develop
