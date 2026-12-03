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
- `nap-tool discover` and `download` handle VNBdigital's XLSX measure lists and compact sheets next to the PDF report; `nap-tool extract --tool xlsx` reads them, types measure tables as `Maßnahmentabelle (XLSX-Vorlage)`, cleans them and marks the compact sheet. `DB_VERSION` 24 -> 25 adds `document.source_type`; run `nap-tool upgrade` ([#31](https://github.com/gridAhead/gridAhead/issues/31)).
- `gazetteer` module (`modules/gazetteer`): `gazetteer setup` downloads GN250, VG250, OSM, MaStR and BNetzA DSO areas into `$NAP_DATA_DIR/gazetteer` and builds a local gazetteer; `gazetteer match` fuzzy-matches place names per DSO ([#25](https://github.com/gridAhead/gridAhead/issues/25)).
- Location proposals for measures the classification rules cannot locate: `nap-tool classify propose rows` selects them, `propose add` stores proposals and `classify` applies them; `propose review export`/`import` round-trips conflicts and an audit sample through a CSV. The `nap-locate-measures` skill drives the lookup. `DB_VERSION` 25 -> 26 adds the proposal tables; run `nap-tool upgrade` ([#24](https://github.com/gridAhead/gridAhead/issues/24)).

### Changed

- Landing page: replace the grid mockup with a stylized map ([#9](https://github.com/gridAhead/gridAhead/issues/9)).
- `nap-tool discover` ranks the files of a round by latest upload; FINAL only breaks ties, because DSOs corrected FINAL uploads with later DRAFTs ([#31](https://github.com/gridAhead/gridAhead/issues/31)).

### Fixed

- `nap-tool download` without `--document` fetches only the newest registered document per DSO, no longer the 88 older reports migrated from the legacy database; fetch an older one with `--document <id>` ([#32](https://github.com/gridAhead/gridAhead/pull/32)).
- The 23 -> 24 upgrade no longer needs SQLite 3.38 (`json_extract` instead of `->>`).

[Unreleased]: https://github.com/gridAhead/gridAhead/commits/develop
