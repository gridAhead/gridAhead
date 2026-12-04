<!--
SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut

SPDX-License-Identifier: Apache-2.0
-->

# Station codes live in nap_tool.sqlite; the gazetteer reads them read-only

A DSO's station codes (e.g. KUPZL for Kupferzell) are read from its NAP documents, mostly by Claude, and a human accepts or rejects each one. They used to be a hand-kept `station_codes.csv` in `$NAP_DATA_DIR` with a `confirmed` column. Reviewing there was error-prone, and the review state lived outside the database, unlike every other review. The codes now live in the table `station_code` of `nap_tool.sqlite` with the states `proposed`, `accepted` and `rejected`, reviewed in the settings of the UI and added through `nap-tool station-codes add`. They cannot go into `gazetteer.sqlite`: that file is rebuilt from licensed sources and never committed (ADR-0007), so decisions would be lost.

`gazetteer match` needs the accepted codes, so `modules/gazetteer` opens `$NAP_DATA_DIR/nap_tool.sqlite` read-only and selects `code` and `name` of the accepted rows of one DSO. Having nap_tool export the codes to a file for the gazetteer was rejected: it is a second copy that can go stale.

## Consequences

- The table name `station_code` and its columns `dso_mastr_nr`, `code`, `name` and `status` are a contract with `modules/gazetteer`; changing them needs a change there too, besides the `DB_VERSION` bump (ADR-0003).
- The gazetteer does not check `DB_VERSION`; a missing table tells the user to run `nap-tool upgrade`.
- Rejected codes are kept, so a wrong reading is not proposed again. Accepting or renaming a code does not change proposals already stored.
