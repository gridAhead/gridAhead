<!--
SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut

SPDX-License-Identifier: Apache-2.0
-->

# One proposal per location column

Supersedes the granularity of ADR-0008, which stored one proposal per record with all its locations. `nap-tool classify propose add` still reads one line per record, but stores one proposal per location column it fills (start, end, via; `site` and `area` fill start). A via proposal keeps its names in order. Each proposal is checked, auto-accepted or flagged as a conflict, and reviewed on its own.

We chose this over keeping start and end together because a reviewer often agrees with one and not the other, and a gap-filling location is useful for later processing even while another location of the same record waits for review. The price: a record can show a stage-1 start such as "WEST-KROL" next to an auto-accepted end "KROL" until the conflicting start is reviewed.

## Consequences

- `DB_VERSION` 27 splits stored multi-column proposals into one proposal per column, keeping status, model and evidence (ADR-0003).
- For each record and column, a proposal of any status supersedes the older unreviewed ones, so rejecting the newest does not revive an older one. This is decided when reading, not stored as a status. A newer proposal for a column with an accepted one is a conflict.
- The review CSV has one row per proposal, so each column gets its own decision.
