<!--
SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut

SPDX-License-Identifier: Apache-2.0
-->

# Gazetteer reference data stays local and is never committed

The gazetteer (place, station and plant names per DSO) is built from licensed sources:

- BKG GN250 and VG250 (dl-de/by-2-0, attribution and a change notice required),
- OpenStreetMap via Overpass (ODbL 1.0),
- the market actors of the MaStR Gesamtdatenexport (dl-de/by-2-0), for the DSO key,
- the BNetzA DSO areas ("Deutschlandkarte zur Versorgungsqualität"). These carry no licence, so their reuse is unclear.

Publishing these sources, or files derived from them, could put the project under their licence terms. That includes the CC-BY repository `gridAhead_data` and `nap_data`, which may become public later. `gazetteer setup` (`modules/gazetteer`) therefore downloads the sources into `$NAP_DATA_DIR/gazetteer/` and writes `gazetteer.sqlite` there, and the whole folder is git-ignored. The DSO areas are not downloaded: they are placed in that folder by hand, also never committed, until a pipeline for them exists. The GN250 and VG250 data alone could be shared with attribution; they stay local too, so that one rule covers the whole folder. The gazetteer file is always rebuildable, so it carries no format version and has no upgrade path. Shipping the reference data in `gridAhead_data`, as planned in the NAP classification handover of 2026-11-20, was rejected for these licence reasons.

## Consequences

- Every machine that classifies must run the build itself. A fresh checkout of `nap_data` has no gazetteer.
- The gazetteer helps Claude propose location names, and a proposal may adopt an OSM or GN250 spelling. Such values reach `classified.csv` only through the proposal path (ADR-0002) and carry a flag, so the ODbL question for the published dataset stays visible and has to be settled before publication.
