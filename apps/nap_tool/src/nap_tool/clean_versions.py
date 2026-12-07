# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Cleaned versions of extracted tables, shared by the review UI and `extract --tool xlsx`."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from nap_tool.cleaning import CleanConfig, clean_grid, csv_bytes, load_cleaning_globals
from nap_tool.data import write_bytes

ENGINE_PATH = Path(__file__).resolve().parent / "cleaning.py"
GLOBALS_PATH = Path(__file__).resolve().parents[2] / "config/cleaning.yaml"


def write_artifacts(
    root: Path, extract_id: int, rows: list[list[str]], config: CleanConfig
) -> tuple[str, str, str, str, list[dict[str, str | int]]]:
    """Clean a grid and store the cleaned CSV and its cell statuses.

    Args:
        root: Data repository root.
        extract_id: Extracted table the grid belongs to.
        rows: Source grid including header rows.
        config: Cleaning rules.

    Returns:
        CSV path and hash, cell status path and hash, and the cell statuses.
    """
    cleaned, cells = clean_grid(rows, config, load_cleaning_globals(GLOBALS_PATH))
    content = csv_bytes(cleaned)
    digest = hashlib.sha256(content).hexdigest()
    relative = f"cleaned/{extract_id}/{digest}.csv"
    write_bytes(root, relative, content)
    cells_content = json.dumps(cells, ensure_ascii=False, sort_keys=True).encode("utf-8")
    cells_hash = hashlib.sha256(cells_content).hexdigest()
    cells_path = f"cleaned/{extract_id}/{cells_hash}.cells.json"
    write_bytes(root, cells_path, cells_content)
    return relative, digest, cells_path, cells_hash, cells


def snapshot_script(root: Path) -> tuple[str, str, str, str]:
    """Snapshot the cleaning engine and shared YAML used for a result.

    Args:
        root: Data repository root.

    Returns:
        Engine snapshot path and hash, YAML snapshot path and hash.
    """
    content = ENGINE_PATH.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    relative = f"scripts/clean/{digest}.py"
    write_bytes(root, relative, content)
    globals_content = GLOBALS_PATH.read_bytes()
    globals_hash = hashlib.sha256(globals_content).hexdigest()
    globals_path = f"scripts/clean/{globals_hash}.yaml"
    write_bytes(root, globals_path, globals_content)
    return relative, digest, globals_path, globals_hash


def insert_version(
    connection: sqlite3.Connection,
    root: Path,
    extract_id: int,
    rows: list[list[str]],
    config: CleanConfig,
    source_hash: str,
    title: str,
) -> int:
    """Store an automatic cleaned version and make it the table's selected version.

    Args:
        connection: Open metadata database; the caller commits.
        root: Data repository root.
        extract_id: Extracted table.
        rows: Effective source grid of the table.
        config: Cleaning rules.
        source_hash: Hash of the source grid.
        title: Version title.

    Returns:
        ID of the new cleaned version.
    """
    relative, digest, cells_path, cells_hash, _ = write_artifacts(root, extract_id, rows, config)
    script_path, script_hash, globals_path, globals_hash = snapshot_script(root)
    notes = json.dumps(
        {"cleaning_globals_path": globals_path, "cleaning_globals_hash": globals_hash},
        ensure_ascii=False,
    )
    connection.execute(
        "UPDATE clean_table SET is_selected=0 WHERE extract_table_id=?", (extract_id,)
    )
    stamp = datetime.now(UTC).isoformat()
    return connection.execute(
        "INSERT INTO clean_table(extract_table_id, title, clean_table_hash, "
        "clean_table_path, clean_table_notes, clean_config, "
        "clean_cells_hash, clean_cells_path, "
        "clean_script, clean_script_hash, clean_source_hash, "
        "clean_created_at, clean_updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (
            extract_id,
            title,
            digest,
            relative,
            notes,
            config.model_dump_json(),
            cells_hash,
            cells_path,
            script_path,
            script_hash,
            source_hash,
            stamp,
            stamp,
        ),
    ).fetchone()[0]
