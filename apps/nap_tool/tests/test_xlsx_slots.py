# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""VNBdigital XLSX slots: discovery, download, extraction and the 24 -> 25 upgrade (#31)."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import openpyxl
import pytest

from nap_tool.data import write_bytes
from nap_tool.database.repository import (
    Candidate,
    create_download_run,
    documents_for_download,
    documents_for_extraction,
    record_download,
    store_candidates,
    store_extraction,
)
from nap_tool.database.schema import (
    TABLE_TYPE_XLSX_MEASURES,
    TABLE_TYPE_XLSX_MEASURES_NAME,
    connect,
)
from nap_tool.database.upgrade import upgrade_repository
from nap_tool.extractor.spreadsheet import AUTOMATIC_CLEANING_TITLE, finish_extraction
from nap_tool.extractor.tools import xlsx_tool

ANCHOR = "Erwarteter Netzausbaubedarf bis 2045 nach Teilnetzgebieten"
HEADER = [
    "lfd. Nr.",
    "Maßnahme",
    "Projektkategorie",
    "Leitungslänge [km]",
    "Leistung [MVA]",
    "Kosten [€]",
]


def _workbook(measures: bool = True, compact: bool = False, note: str = "") -> bytes:
    """Build an XLSX like the 2026 template: notes in rows 1-2, header in row 3."""
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    workbook.create_sheet("Vorblatt")["A1"] = f"Hinweise {note}".strip()
    if measures:
        sheet = workbook.create_sheet("Tabelle1")
        sheet.append([f"Maßnahmenplan {note}".strip()])
        sheet.append(["Stand 2026"])
        sheet.append(HEADER)
        sheet.append([1, "UW Nord", "Neubau", 0.102, 40, 1500000])
        sheet.append([2, "Kabel Süd", "Ersatz", 12.5, None, 250000])
        for _ in range(5):
            sheet.append([None, None, "Bitte auswählen!", 0, 0, 0])
    if compact:
        sheet = workbook.create_sheet("Datenblatt vnbdigital.de")
        sheet["B1"] = ANCHOR
        sheet["B3"] = "Teilnetzgebiet"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _candidate(slot: str, file_id: str, year: int = 2026) -> Candidate:
    suffix = "pdf" if slot == "report" else "xlsx"
    return Candidate(
        "vnb",
        "VNB",
        "vnbdigital",
        file_id,
        f"{slot}_{file_id}.{suffix}",
        f"https://example.org/{file_id}",
        nap_year=year,
        source_publication_status="DRAFT",
        source_type=slot,
    )


def _download(database: Path, root: Path, content: bytes, document: str) -> int:
    [row] = documents_for_download(database, None, document, False)
    document_id, _ = record_download(
        database, root, row, content, create_download_run(database, "download")
    )
    return document_id


def _documents(database: Path) -> dict[str, dict[str, object]]:
    with connect(database) as connection:
        return {
            row["title"]: dict(row)
            for row in connection.execute(
                "SELECT id, title, source, source_type, source_document_id, is_selected, "
                "is_compact_sheet, file_path FROM document"
            )
        }


def _local_import(database: Path, root: Path, title: str, content: bytes, year: int = 2026) -> int:
    """Store a file the way the NAP 2026 import scripts did."""
    digest = hashlib.sha256(content).hexdigest()
    relative = f"documents/vnb/{digest[:16]}.xlsx"
    write_bytes(root, relative, content)
    with connect(database) as connection:
        connection.execute(
            "INSERT INTO dso(name, slug, created_at, updated_at) VALUES ('VNB', 'vnb', '', '') "
            "ON CONFLICT(slug) DO NOTHING"
        )
        return connection.execute(
            "INSERT INTO document(dso_id, title, hash, source, nap_year, file_path, "
            "source_type, created_at, updated_at) "
            "VALUES ((SELECT id FROM dso WHERE slug='vnb'), ?, ?, 'local_import', ?, ?, "
            "'measures', '', '') RETURNING id",
            (title, digest, year, relative),
        ).fetchone()[0]


def test_one_discovery_registers_and_downloads_all_three_slots(tmp_path: Path) -> None:
    """Report, measure list and compact sheet are pending side by side and stay selected."""
    database = tmp_path / "nap_tool.sqlite"
    slots = [_candidate("report", "r1"), _candidate("measures", "m1"), _candidate("compact", "c1")]
    assert store_candidates(database, slots) == (3, 0)
    pending = documents_for_download(database, None, None, False)
    assert sorted(row["source_type"] for row in pending) == ["compact", "measures", "report"]

    _download(database, tmp_path, b"%PDF-report", "report_r1.pdf")
    _download(database, tmp_path, _workbook(), "measures_m1.xlsx")
    _download(database, tmp_path, _workbook(measures=False, compact=True), "compact_c1.xlsx")

    documents = _documents(database)
    assert {title: row["is_selected"] for title, row in documents.items()} == {
        "report_r1.pdf": 1,
        "measures_m1.xlsx": 1,
        "compact_c1.xlsx": 1,
    }
    assert documents["measures_m1.xlsx"]["file_path"].startswith("documents/vnb/")
    assert documents["measures_m1.xlsx"]["file_path"].endswith(".xlsx")
    assert documents["compact_c1.xlsx"]["is_compact_sheet"] == 1
    assert store_candidates(database, slots) == (0, 3)


def test_slot_content_is_checked(tmp_path: Path) -> None:
    """An XLSX slot rejects a PDF, the report slot rejects an XLSX."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("report", "r1"), _candidate("measures", "m1")])
    run_id = create_download_run(database, "download")
    rows = {row["source_type"]: row for row in documents_for_download(database, None, None, False)}
    with pytest.raises(ValueError, match="an XLSX"):
        record_download(database, tmp_path, rows["measures"], b"%PDF-1.7", run_id)
    with pytest.raises(ValueError, match="a PDF"):
        record_download(database, tmp_path, rows["report"], _workbook(), run_id)


def test_new_file_replaces_only_its_own_slot_and_round(tmp_path: Path) -> None:
    """A new measure list deselects the previous one, never the report or other rounds."""
    database = tmp_path / "nap_tool.sqlite"
    for candidate, content in (
        (_candidate("report", "r1"), b"%PDF-report"),
        (_candidate("measures", "m2024", year=2024), _workbook(note="2024")),
        (_candidate("measures", "m1"), _workbook(note="first")),
        (_candidate("measures", "m2"), _workbook(note="second")),
    ):
        store_candidates(database, [candidate])
        _download(database, tmp_path, content, candidate.title)

    selected = {title for title, row in _documents(database).items() if row["is_selected"]}
    assert selected == {"report_r1.pdf", "measures_m2024.xlsx", "measures_m2.xlsx"}


def test_vnbdigital_file_supersedes_a_local_import(tmp_path: Path) -> None:
    """Stromnetz Berlin: the FINAL measure list deselects the imported DRAFT and its mark."""
    database = tmp_path / "nap_tool.sqlite"
    imported = _local_import(database, tmp_path, "draft.xlsx", _workbook(compact=True, note="d"))
    with connect(database) as connection:
        connection.execute("UPDATE document SET is_compact_sheet=1 WHERE id=?", (imported,))
    store_candidates(database, [_candidate("measures", "final")])
    _download(database, tmp_path, _workbook(note="final"), "measures_final.xlsx")

    documents = _documents(database)
    assert documents["draft.xlsx"]["is_selected"] == 0
    assert documents["draft.xlsx"]["is_compact_sheet"] == 0
    assert documents["measures_final.xlsx"]["is_selected"] == 1


def test_identical_bytes_give_a_local_import_its_provenance(tmp_path: Path) -> None:
    """The imported file becomes the VNBdigital file and is known to the next discovery."""
    database = tmp_path / "nap_tool.sqlite"
    content = _workbook(note="same")
    imported = _local_import(database, tmp_path, "imported.xlsx", content)
    candidate = _candidate("measures", "m1")
    assert store_candidates(database, [candidate]) == (1, 0)
    assert _download(database, tmp_path, content, "measures_m1.xlsx") == imported

    documents = _documents(database)
    assert set(documents) == {"imported.xlsx"}
    assert documents["imported.xlsx"]["source"] == "vnbdigital"
    assert documents["imported.xlsx"]["source_document_id"] == "m1"
    assert documents["imported.xlsx"]["is_selected"] == 1
    assert store_candidates(database, [candidate]) == (0, 1)
    assert documents_for_download(database, None, None, False) == []


def test_compact_slot_takes_over_the_mark(tmp_path: Path) -> None:
    """A downloaded compact sheet replaces a mark on another document of the round."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("measures", "m1")])
    measures = _download(database, tmp_path, _workbook(compact=True), "measures_m1.xlsx")
    with connect(database) as connection:
        connection.execute("UPDATE document SET is_compact_sheet=1 WHERE id=?", (measures,))
    store_candidates(database, [_candidate("compact", "c1")])
    _download(database, tmp_path, _workbook(measures=False, compact=True), "compact_c1.xlsx")

    documents = _documents(database)
    assert documents["measures_m1.xlsx"]["is_compact_sheet"] == 0
    assert documents["compact_c1.xlsx"]["is_compact_sheet"] == 1
    assert documents["measures_m1.xlsx"]["is_selected"] == 1


def test_swapped_slots_keep_the_mark_on_the_anchored_workbook(tmp_path: Path) -> None:
    """AllgäuNetz: the compact sheet in the measures slot keeps the mark."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("measures", "m1"), _candidate("compact", "c1")])
    _download(database, tmp_path, _workbook(measures=False, compact=True), "measures_m1.xlsx")
    _download(database, tmp_path, _workbook(), "compact_c1.xlsx")

    documents = _documents(database)
    assert documents["measures_m1.xlsx"]["is_compact_sheet"] == 1
    assert documents["compact_c1.xlsx"]["is_compact_sheet"] == 0


def test_compact_slot_without_anchor_is_marked(tmp_path: Path) -> None:
    """A compact sheet in another layout is marked if no workbook of the round has the anchor."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("measures", "m1"), _candidate("compact", "c1")])
    _download(database, tmp_path, _workbook(), "measures_m1.xlsx")
    _download(database, tmp_path, _workbook(measures=False, note="own layout"), "compact_c1.xlsx")

    documents = _documents(database)
    assert documents["measures_m1.xlsx"]["is_compact_sheet"] == 0
    assert documents["compact_c1.xlsx"]["is_compact_sheet"] == 1


def _extract(database: Path, root: Path, document: str) -> object:
    [row] = documents_for_extraction(database, None, document, "xlsx", False)
    output = root / "staging" / str(row["id"])
    xlsx_tool.extract(root / row["file_path"], output, row["slug"], row["title"], row["hash"])
    store_extraction(database, root, row["id"], "xlsx", output, "script.json", "a" * 64)
    return finish_extraction(database, root, row["id"], output)


def test_extract_types_cleans_and_marks_a_workbook(tmp_path: Path) -> None:
    """Measure sheet: header from row 3, template filler cut, machine numbers, typed, cleaned."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("measures", "m1")])
    document_id = _download(database, tmp_path, _workbook(compact=True), "measures_m1.xlsx")
    with connect(database) as connection:
        connection.execute(
            "INSERT INTO harmonize_set(name, slug, table_type_id, years, created_at) "
            "VALUES ('Maßnahmentabelle 2026', 'mt-2026', ?, '[2026]', '')",
            (TABLE_TYPE_XLSX_MEASURES,),
        )

    result = _extract(database, tmp_path, "measures_m1.xlsx")

    assert result.measure_tables == 1
    assert result.compact_sheet_marked is True
    assert result.sets == ["Maßnahmentabelle 2026"]
    with connect(database) as connection:
        tables = connection.execute(
            "SELECT e.id, e.extract_table_notes, e.extract_table_path, t.table_type_id "
            "FROM extract_table e LEFT JOIN extract_table_type t ON t.extract_table_id=e.id "
            "WHERE e.document_id=? ORDER BY e.table_number",
            (document_id,),
        ).fetchall()
        clean = connection.execute("SELECT * FROM clean_table").fetchone()
        marked = connection.execute(
            "SELECT is_compact_sheet FROM document WHERE id=?", (document_id,)
        ).fetchone()[0]
    assert [json.loads(row["extract_table_notes"])["title"] for row in tables] == [
        "Tabelle1",
        "Datenblatt vnbdigital.de",
    ]
    assert [row["table_type_id"] for row in tables] == [TABLE_TYPE_XLSX_MEASURES, None]
    measure_csv = (tmp_path / tables[0]["extract_table_path"]).read_text(encoding="utf-8")
    assert measure_csv.splitlines()[2].startswith("lfd. Nr.,Maßnahme")
    assert len(measure_csv.splitlines()) == 5  # filler rows cut after the last measure
    config = json.loads(clean["clean_config"])
    assert (config["header_row"], config["decimal_separator"]) == (3, ".")
    assert clean["title"] == AUTOMATIC_CLEANING_TITLE
    assert clean["is_selected"] == 1
    cleaned = (tmp_path / clean["clean_table_path"]).read_text(encoding="utf-8").splitlines()
    assert cleaned[3].split(",")[3] == "0.102"
    assert marked == 1
    assert documents_for_extraction(database, None, None, "xlsx", False) == []


def test_extract_reports_a_measure_list_without_measure_table(tmp_path: Path) -> None:
    """A measures document whose sheets have no measure header is reported, not cleaned."""
    database = tmp_path / "nap_tool.sqlite"
    store_candidates(database, [_candidate("measures", "m1")])
    _download(database, tmp_path, _workbook(measures=False, compact=True), "measures_m1.xlsx")

    result = _extract(database, tmp_path, "measures_m1.xlsx")

    assert result.measure_tables == 0
    assert result.missing_measure_table is True
    with connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM clean_table").fetchone()[0] == 0


def test_upgrade_fills_source_type_and_renames_the_imported_type(tmp_path: Path) -> None:
    """24 -> 25: reports, imported measure lists and compact sheets get their slot."""
    path = tmp_path / "nap_tool.sqlite"
    with connect(path):
        pass
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE table_type SET name='Maßnahmentabelle 2026' WHERE id=3")
        connection.execute("UPDATE document SET source_type=NULL")
    store_candidates(path, [_candidate("report", "r1")])
    measures = _local_import(path, tmp_path, "measures.xlsx", _workbook(note="m"))
    marked = _local_import(path, tmp_path, "marked.xlsx", _workbook(measures=False, note="k"))
    anchored = _local_import(path, tmp_path, "anchor.xlsx", _workbook(measures=False, compact=True))
    other = _local_import(path, tmp_path, "other.xlsx", _workbook(measures=False, note="o"))
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE document SET source_type=NULL")
        connection.execute("UPDATE document SET is_compact_sheet=1 WHERE id=?", (marked,))
        connection.execute(
            "INSERT INTO extract_table(id, document_id, tool, table_number, "
            "extract_table_hash, extract_table_path, extract_created_at) "
            "VALUES (1, ?, 'xlsx', 1, 'h', 'p', '')",
            (measures,),
        )
        connection.execute(
            "INSERT INTO extract_table_type(extract_table_id, table_type_id) VALUES (1, 3)"
        )
        connection.execute("ALTER TABLE document DROP COLUMN source_type")
        connection.execute("PRAGMA user_version = 24")

    assert upgrade_repository(tmp_path) == [
        (
            24,
            {
                "source_type_report": 1,
                "source_type_measures": 1,
                "source_type_compact": 2,
                "xlsx_without_source_type": 1,
                "table_type_renamed": 1,
            },
        ),
        (25, {"proposal_tables": 2}),
        (26, {"proposals_split": 0}),
        (27, {"station_codes_imported": 0}),
    ]
    with closing(sqlite3.connect(path)) as connection:
        types = dict(connection.execute("SELECT id, source_type FROM document"))
        name = connection.execute("SELECT name FROM table_type WHERE id=3").fetchone()[0]
    assert (types[measures], types[marked], types[anchored], types[other]) == (
        "measures",
        "compact",
        "compact",
        None,
    )
    assert name == TABLE_TYPE_XLSX_MEASURES_NAME
    assert upgrade_repository(tmp_path) == []


def test_upgrade_refuses_a_foreign_type_3(tmp_path: Path) -> None:
    """Type id 3 used for something else is not renamed silently."""
    path = tmp_path / "nap_tool.sqlite"
    with connect(path):
        pass
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE table_type SET name='Netzkarten' WHERE id=3")
        connection.execute("PRAGMA user_version = 24")
    with pytest.raises(RuntimeError, match="expected 'Maßnahmentabelle 2026'"):
        upgrade_repository(tmp_path)
