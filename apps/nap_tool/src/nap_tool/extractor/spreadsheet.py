# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""What `extract --tool xlsx` does after storing a workbook's sheets.

Measure tables get the XLSX measure table type and an automatic cleaned version, so they
enter their sets without a manual step; a workbook with the compact sheet becomes the
DSO's compact sheet if the round has none. All steps are deterministic (ADR-0002).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from nap_tool.clean_versions import insert_version
from nap_tool.cleaning import default_config
from nap_tool.database.schema import TABLE_TYPE_XLSX_MEASURES, connect
from nap_tool.extractor.tools.xlsx_tool import find_measure_header, is_compact_sheet_grid

AUTOMATIC_CLEANING_TITLE = "Automatic XLSX cleaning"


@dataclass
class SpreadsheetResult:
    """Outcome of typing, cleaning and marking one extracted workbook.

    Attributes:
        measure_tables: Sheets typed as XLSX measure tables, each with a cleaned version.
        compact_sheet_marked: Whether the document became the DSO's compact sheet.
        sets: Names of the sets the new measure tables belong to; their output is stale.
        missing_measure_table: A measure list document without any detected measure table.
    """

    measure_tables: int = 0
    compact_sheet_marked: bool = False
    sets: list[str] = field(default_factory=list)
    missing_measure_table: bool = False


def _grids(output: Path) -> dict[int, list[list[str]]]:
    metadata = json.loads((output / "metadata.json").read_text(encoding="utf-8"))
    grids = {}
    for table in metadata["tables"]:
        with (output / table["file"]).open(encoding="utf-8", newline="") as source:
            grids[table["table_number"]] = list(csv.reader(source))
    return grids


def finish_extraction(
    database: Path, root: Path, document_id: int, output: Path
) -> SpreadsheetResult:
    """Type, clean and mark the sheets just stored for a workbook.

    Args:
        database: Metadata database.
        root: Data repository root.
        document_id: Extracted XLSX document.
        output: Extraction output directory (`metadata.json` and the sheet CSVs).

    Returns:
        What was typed, cleaned and marked.
    """
    grids = _grids(output)
    headers = {
        number: header
        for number, rows in grids.items()
        if (header := find_measure_header(rows)) is not None
    }
    result = SpreadsheetResult()
    with connect(database) as connection:
        document = connection.execute(
            "SELECT dso_id, nap_year, is_selected, source_type FROM document WHERE id=?",
            (document_id,),
        ).fetchone()
        tables = {
            row["table_number"]: row
            for row in connection.execute(
                "SELECT id, table_number, extract_table_hash FROM extract_table "
                "WHERE document_id=? AND tool='xlsx' AND extract_is_archived=0",
                (document_id,),
            )
        }
        for number, header in sorted(headers.items()):
            table = tables.get(number)
            if table is None:
                continue
            rows = grids[number]
            connection.execute(
                "INSERT INTO extract_table_type(extract_table_id, table_type_id) VALUES (?, ?) "
                "ON CONFLICT(extract_table_id) DO UPDATE SET table_type_id=excluded.table_type_id",
                (table["id"], TABLE_TYPE_XLSX_MEASURES),
            )
            insert_version(
                connection,
                root,
                table["id"],
                rows,
                default_config(rows[header - 1], header, "xlsx"),
                table["extract_table_hash"],
                AUTOMATIC_CLEANING_TITLE,
            )
            result.measure_tables += 1
        result.missing_measure_table = document["source_type"] == "measures" and not headers
        if (
            document["is_selected"]
            and document["nap_year"] is not None
            and any(is_compact_sheet_grid(rows) for rows in grids.values())
            and connection.execute(
                "SELECT 1 FROM document WHERE dso_id=? AND nap_year=? AND is_compact_sheet=1",
                (document["dso_id"], document["nap_year"]),
            ).fetchone()
            is None
        ):
            connection.execute(
                "UPDATE document SET is_compact_sheet=1, updated_at=? WHERE id=?",
                (datetime.now(UTC).isoformat(), document_id),
            )
            result.compact_sheet_marked = True
        if result.measure_tables and document["is_selected"]:
            result.sets = [
                row["name"]
                for row in connection.execute(
                    "SELECT s.name FROM harmonize_set s WHERE s.table_type_id=? "
                    "AND (s.dso_ids='[]' OR EXISTS "
                    "(SELECT 1 FROM json_each(s.dso_ids) WHERE value=?)) "
                    "AND (s.years='[]' OR EXISTS "
                    "(SELECT 1 FROM json_each(s.years) WHERE value IS ?)) ORDER BY s.name",
                    (TABLE_TYPE_XLSX_MEASURES, document["dso_id"], document["nap_year"]),
                )
            ]
    return result
