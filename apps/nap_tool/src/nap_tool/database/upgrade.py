# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Upgrade a nap_data repository to this nap_tool's DB_VERSION, as an explicit step."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable

import typer

from nap_tool.classifier.service import VERSIONS_DIR, is_generation, publish_pointer
from nap_tool.data import data_dir, resolve_path, sha256_file
from nap_tool.database.repository import now
from nap_tool.database.schema import (
    ARTIFACT_GUARDS,
    ARTIFACT_SCHEMA,
    DB_VERSION,
    PROPOSAL_SCHEMA,
    STATION_CODE_SCHEMA,
    TABLE_TYPE_XLSX_MEASURES,
    TABLE_TYPE_XLSX_MEASURES_NAME,
    require_version,
)
from nap_tool.extractor.tools.xlsx_tool import has_compact_sheet


def upgrade() -> None:
    """Upgrade nap_data in NAP_DATA_DIR to this nap_tool's DB_VERSION."""
    try:
        steps = upgrade_repository(data_dir())
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        typer.echo(f"Upgrade failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if not steps:
        typer.echo(f"DB_VERSION {DB_VERSION}: nap_data is already current")
        return
    for version, counts in steps:
        typer.echo(f"DB_VERSION {version} -> {version + 1}: {json.dumps(counts, sort_keys=True)}")
    typer.echo("Commit and push nap_data so others pick up the new version.")


def upgrade_repository(root: Path) -> list[tuple[int, dict[str, int]]]:
    """Apply every upgrade step from the repository's version to DB_VERSION.

    Each step changes the files first and is safe to rerun; the database records
    the new version only after its step finished.

    Args:
        root: Data repository root.

    Returns:
        The version each applied step started from, with its counts.

    Raises:
        RuntimeError: If the database is missing, newer than this nap_tool, or
            older than the first version an upgrade exists for.
    """
    path = root / "nap_tool.sqlite"
    if not path.is_file():
        raise RuntimeError(f"{path} not found; run `nap-tool discover` to create it")
    applied: list[tuple[int, dict[str, int]]] = []
    with closing(sqlite3.connect(path)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 or version > DB_VERSION:
            require_version(connection, path)
        while version < DB_VERSION:
            step = UPGRADES.get(version)
            if step is None:
                raise RuntimeError(
                    f"{path} has DB_VERSION {version}; `nap-tool upgrade` starts at "
                    f"DB_VERSION {min(UPGRADES)}"
                )
            counts = step(root)
            with connection:
                connection.execute(f"PRAGMA user_version = {version + 1}")
            applied.append((version, counts))
            version += 1
    return applied


def _classification_pointers(root: Path) -> dict[str, int]:
    """DB_VERSION 20 -> 21: replace `scheme_<id>` symlinks with pointer files (ADR-0006)."""
    converted = 0
    for entry in sorted((root / "classified").glob("set_*/scheme_*")):
        scheme_id = entry.name.removeprefix("scheme_")
        if not scheme_id.isdigit():
            continue
        if entry.is_symlink():
            target = os.readlink(entry)
        elif entry.is_file():
            # A git checkout with core.symlinks=false stores a symlink as a text file
            # holding its target.
            target = entry.read_text(encoding="utf-8").strip()
        else:
            raise RuntimeError(f"{entry} is a directory, not a link; move it aside and rerun")
        generation = target.replace("\\", "/").removeprefix(f"{VERSIONS_DIR}/")
        if not is_generation(int(scheme_id), generation):
            raise RuntimeError(f"{entry} does not point into {VERSIONS_DIR}/: {target}")
        if not (entry.parent / VERSIONS_DIR / generation).is_dir():
            raise RuntimeError(f"{entry} points to a missing generation: {target}")
        publish_pointer(entry.parent, int(scheme_id), generation)
        entry.unlink()
        converted += 1
    return {"classification_pointers": converted}


def _compact_sheet_column(root: Path) -> dict[str, int]:
    """DB_VERSION 21 -> 22: add `document.is_compact_sheet` and its unique index."""
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(document)")}
        added = "is_compact_sheet" not in columns
        with connection:
            if added:
                connection.execute(
                    "ALTER TABLE document ADD COLUMN is_compact_sheet INTEGER NOT NULL "
                    "DEFAULT 0 CHECK (is_compact_sheet IN (0, 1))"
                )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS document_compact_sheet "
                "ON document(dso_id, nap_year) WHERE is_compact_sheet = 1"
            )
    return {"document_columns_added": int(added)}


def _source_publication_status(root: Path) -> dict[str, int]:
    """DB_VERSION 22 -> 23: preserve the publication label supplied by the source."""
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(document)")}
        added = "source_publication_status" not in columns
        if added:
            connection.execute("ALTER TABLE document ADD COLUMN source_publication_status TEXT")
    return {"document_columns_added": int(added)}


def _extraction_artifacts(root: Path) -> dict[str, int]:
    """Register the retained Markdown sources of the historical PDF table import."""
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(ARTIFACT_SCHEMA)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(extract_table)")}
        if "artifact_id" not in columns:
            connection.execute(
                "ALTER TABLE extract_table ADD COLUMN artifact_id INTEGER "
                "REFERENCES extraction_artifact(id)"
            )
        connection.executescript(ARTIFACT_GUARDS)
        rows = connection.execute(
            "SELECT e.id, e.document_id, e.extract_table_path, v.slug FROM extract_table e "
            "JOIN document d ON d.id=e.document_id JOIN dso v ON v.id=d.dso_id "
            "WHERE e.tool='markdown' AND e.artifact_id IS NULL AND d.file_path LIKE '%.pdf'"
        ).fetchall()
        candidates = []
        for extract_id, document_id, csv_path, slug in rows:
            parts = Path(csv_path).parts
            if len(parts) < 5 or parts[:2] != ("extracted", slug) or parts[3] != "markdown":
                continue
            # The import stored its CSVs under the first 16 hex digits of the Markdown SHA.
            if len(parts[2]) == 16:
                relative = f"documents/{slug}/{parts[2]}.md"
                if resolve_path(root, relative).is_file():
                    candidates.append((extract_id, document_id, relative, parts[2], None))
        candidates.extend(
            connection.execute(
                # json_extract, not ->>: the operator needs SQLite 3.38, Ubuntu 22.04 ships 3.37.
                "SELECT e.id, e.document_id, json_extract(j.value, '$.path'), "
                "json_extract(j.value, '$.hash'), e.tool "
                "FROM extract_table e, json_each(e.extract_table_notes, '$.native_files') j "
                "WHERE e.artifact_id IS NULL AND e.tool='llmPDF' "
                "AND json_extract(j.value, '$.path') LIKE '%/native/output.md'"
            )
        )
        artifacts: dict[tuple[int, str], int] = {}
        with connection:
            for extract_id, document_id, relative, expected, tool in candidates:
                key = (document_id, relative)
                if key not in artifacts:
                    digest = sha256_file(resolve_path(root, relative))
                    if expected != (digest if tool else digest[:16]):
                        raise ValueError(f"Markdown hash mismatch: {relative}")
                    artifacts[key] = connection.execute(
                        "INSERT INTO extraction_artifact(document_id, kind, file_path, hash, tool) "
                        "VALUES (?, 'markdown', ?, ?, ?) RETURNING id",
                        (document_id, relative, digest, tool),
                    ).fetchone()[0]
                connection.execute(
                    "UPDATE extract_table SET artifact_id=? WHERE id=?",
                    (artifacts[key], extract_id),
                )
        return {"markdown_artifacts": len(artifacts)}


# Name the NAP 2026 import gave table type 3 before it became a seeded type.
_IMPORTED_XLSX_TYPE_NAME = "Maßnahmentabelle 2026"


def _xlsx_slots(root: Path) -> dict[str, int]:
    """DB_VERSION 24 -> 25: `document.source_type` and the seeded XLSX measure table type.

    Adds the column and fills it for documents that have none: every document not from a
    local import is a PDF report (discovery registered only reports before); an imported
    XLSX is a measure list if it has a measure table, a compact sheet if it is marked as
    one or contains the compact sheet; other imported files stay NULL. Table type 3,
    created by the NAP 2026 import, is renamed to the seeded name, or inserted.
    """
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        connection.row_factory = sqlite3.Row
        columns = {row[1] for row in connection.execute("PRAGMA table_info(document)")}
        with connection:
            if "source_type" not in columns:
                connection.execute(
                    "ALTER TABLE document ADD COLUMN source_type TEXT "
                    "CHECK (source_type IN ('report', 'measures', 'compact'))"
                )
            renamed = _seed_xlsx_measure_type(connection)
            reports = connection.execute(
                "UPDATE document SET source_type='report' "
                "WHERE source_type IS NULL AND source<>'local_import'"
            ).rowcount
            measures = connection.execute(
                "UPDATE document SET source_type='measures' "
                "WHERE source_type IS NULL AND source='local_import' "
                "AND file_path LIKE '%.xlsx' AND EXISTS (SELECT 1 FROM extract_table e "
                "JOIN extract_table_type t ON t.extract_table_id=e.id "
                "WHERE e.document_id=document.id AND t.table_type_id=?)",
                (TABLE_TYPE_XLSX_MEASURES,),
            ).rowcount
            compact = 0
            unset = 0
            for row in connection.execute(
                "SELECT id, file_path, is_compact_sheet FROM document "
                "WHERE source_type IS NULL AND source='local_import' AND file_path LIKE '%.xlsx'"
            ).fetchall():
                if row["is_compact_sheet"] or has_compact_sheet(
                    resolve_path(root, row["file_path"])
                ):
                    connection.execute(
                        "UPDATE document SET source_type='compact' WHERE id=?", (row["id"],)
                    )
                    compact += 1
                else:
                    unset += 1
    return {
        "source_type_report": reports,
        "source_type_measures": measures,
        "source_type_compact": compact,
        "xlsx_without_source_type": unset,
        "table_type_renamed": int(renamed),
    }


def _seed_xlsx_measure_type(connection: sqlite3.Connection) -> bool:
    """Give table type 3 its seeded name; insert it if missing.

    Returns:
        Whether an existing type was renamed.

    Raises:
        RuntimeError: If id 3 is another type, or another id already has the name.
    """
    clash = connection.execute(
        "SELECT id FROM table_type WHERE name=? AND id<>?",
        (TABLE_TYPE_XLSX_MEASURES_NAME, TABLE_TYPE_XLSX_MEASURES),
    ).fetchone()
    if clash is not None:
        raise RuntimeError(
            f"table type #{clash['id']} is already named {TABLE_TYPE_XLSX_MEASURES_NAME!r}; "
            "rename it in /ui/settings and rerun"
        )
    current = connection.execute(
        "SELECT name FROM table_type WHERE id=?", (TABLE_TYPE_XLSX_MEASURES,)
    ).fetchone()
    if current is None:
        connection.execute(
            "INSERT INTO table_type(id, name) VALUES (?, ?)",
            (TABLE_TYPE_XLSX_MEASURES, TABLE_TYPE_XLSX_MEASURES_NAME),
        )
        return False
    if current["name"] == TABLE_TYPE_XLSX_MEASURES_NAME:
        return False
    if current["name"] != _IMPORTED_XLSX_TYPE_NAME:
        raise RuntimeError(
            f"table type #{TABLE_TYPE_XLSX_MEASURES} is {current['name']!r}, expected "
            f"{_IMPORTED_XLSX_TYPE_NAME!r}; move it to another id before upgrading"
        )
    connection.execute(
        "UPDATE table_type SET name=? WHERE id=?",
        (TABLE_TYPE_XLSX_MEASURES_NAME, TABLE_TYPE_XLSX_MEASURES),
    )
    return True


def _proposal_tables(root: Path) -> dict[str, int]:
    """DB_VERSION 25 -> 26: add the location proposal tables (ADR-0008); safe to rerun."""
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        connection.executescript(PROPOSAL_SCHEMA)
    return {"proposal_tables": 2}


def _proposals_per_column(root: Path) -> dict[str, int]:
    """DB_VERSION 26 -> 27: split proposals into one per location column (ADR-0009).

    The first column keeps the proposal; each further one becomes a copy with the same
    row, hash, model, status and times. Safe to rerun.
    """
    # Snapshot of the role -> column mapping at DB_VERSION 27, so later changes leave
    # this step as it was.
    columns = {"start": "start", "site": "start", "area": "start", "end": "end", "via": "via"}
    split = 0
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection, connection:
        connection.row_factory = sqlite3.Row
        locations: dict[int, list[dict]] = {}
        for row in connection.execute(
            "SELECT id, proposal_id, role FROM proposal_location ORDER BY id"
        ):
            locations.setdefault(row["proposal_id"], []).append(dict(row))
        for proposal_id, items in locations.items():
            by_column: dict[str, list[dict]] = {}
            for item in items:
                by_column.setdefault(columns[item["role"]], []).append(item)
            groups = list(by_column.values())
            for group in groups[1:]:
                copy = connection.execute(
                    "INSERT INTO proposal(row_id,input_sha256,model,skill_version,created_at,"
                    "status,reviewed_at) SELECT row_id,input_sha256,model,skill_version,"
                    "created_at,status,reviewed_at FROM proposal WHERE id=?",
                    (proposal_id,),
                ).lastrowid
                connection.executemany(
                    "UPDATE proposal_location SET proposal_id=? WHERE id=?",
                    [(copy, location["id"]) for location in group],
                )
            split += len(groups) > 1
    return {"proposals_split": split}


def _station_code_table(root: Path) -> dict[str, int]:
    """DB_VERSION 27 -> 28: move `station_codes.csv` into the station_code table (ADR-0010).

    `confirmed = yes` becomes `accepted`, an empty value `proposed`; the CSV is deleted
    afterwards. Safe to rerun: codes already in the table are kept.

    Raises:
        RuntimeError: Naming the first CSV line with a missing value or another
            `confirmed`, before anything is written.
    """
    path = root / "station_codes.csv"
    rows = []
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
    for line, row in enumerate(rows, 2):
        values = {key: (row.get(key) or "").strip() for key in ("dso_mastr_nr", "code", "name")}
        if not all(values.values()) or (row.get("confirmed") or "").strip() not in ("yes", ""):
            raise RuntimeError(
                f"{path} line {line}: needs dso_mastr_nr, code and name and a confirmed "
                "of yes or empty; fix it and rerun `nap-tool upgrade`"
            )
    stamp = now()
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection, connection:
        connection.executescript(STATION_CODE_SCHEMA)
        imported = 0
        for row in rows:
            accepted = (row.get("confirmed") or "").strip() == "yes"
            imported += connection.execute(
                "INSERT OR IGNORE INTO station_code(dso_mastr_nr,code,name,evidence,status,"
                "created_at,reviewed_at) VALUES (?,?,?,?,?,?,?)",
                (
                    row["dso_mastr_nr"].strip(),
                    row["code"].strip(),
                    row["name"].strip(),
                    (row.get("evidence") or "").strip(),
                    "accepted" if accepted else "proposed",
                    stamp,
                    stamp if accepted else None,
                ),
            ).rowcount
    path.unlink(missing_ok=True)
    return {"station_codes_imported": imported}


UPGRADES: dict[int, Callable[[Path], dict[str, int]]] = {
    20: _classification_pointers,
    21: _compact_sheet_column,
    22: _source_publication_status,
    23: _extraction_artifacts,
    24: _xlsx_slots,
    25: _proposal_tables,
    26: _proposals_per_column,
    27: _station_code_table,
}
