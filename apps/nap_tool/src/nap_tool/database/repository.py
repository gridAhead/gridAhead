# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Metadata operations shared by discovery, download, and extraction."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from nap_tool.data import checked_file, write_bytes
from nap_tool.database.schema import connect
from nap_tool.document_metadata import infer_nap_year, version_dates
from nap_tool.extractor.tools.xlsx_tool import has_compact_sheet

# Content signatures and storage of the VNBdigital upload slots (`document.source_type`).
XLSX_SOURCE_TYPES = frozenset({"measures", "compact"})
_PDF_SIGNATURE = b"%PDF"
_XLSX_SIGNATURE = b"PK\x03\x04"


def now() -> str:
    """Return an ISO-8601 UTC timestamp.

    Returns:
        Current time in UTC.
    """
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class Candidate:
    """A source document found before its PDF is downloaded.

    Attributes:
        provider_slug: Stable operator identifier.
        provider_name: Display name of the operator.
        source: Discovery source name.
        source_document_id: Stable source ID when available.
        title: Original document name.
        source_url: PDF URL.
        version: Source version or validity date.
        source_publication_status: Publication label supplied by the source, when available.
        nap_year: NAP round stated by the source; inferred from title and version if None.
        source_type: Upload slot: `report`, `measures` or `compact`.
    """

    provider_slug: str
    provider_name: str
    source: str
    source_document_id: str | None
    title: str
    source_url: str
    version: str | None = None
    nap_year: int | None = None
    source_publication_status: str | None = None
    source_type: str | None = "report"


def store_candidates(database: Path, candidates: list[Candidate]) -> tuple[int, int]:
    """Upsert providers and pending source documents.

    Args:
        database: Metadata database.
        candidates: Discovered source documents.

    Returns:
        Number of new and already known documents.
    """
    created = 0
    known = 0
    with connect(database) as connection:
        for candidate in candidates:
            stamp = now()
            connection.execute(
                "INSERT INTO dso(name, slug, created_at, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(slug) DO UPDATE SET name=excluded.name, "
                "updated_at=excluded.updated_at",
                (candidate.provider_name, candidate.provider_slug, stamp, stamp),
            )
            dso_id = connection.execute(
                "SELECT id FROM dso WHERE slug=?", (candidate.provider_slug,)
            ).fetchone()[0]
            version, current_to = version_dates(candidate.version)
            status = candidate.source_publication_status
            stable_id = candidate.source == "vnbdigital" and bool(candidate.source_document_id)
            if stable_id:
                # Older imports can lack a version. The stable file ID still identifies them.
                existing = connection.execute(
                    "SELECT id, hash, source_url, version, source_publication_status, source_type "
                    "FROM document "
                    "WHERE dso_id=? AND source=? AND source_document_id=? "
                    "AND (version IS ? OR version IS NULL OR ? IS NULL) "
                    "ORDER BY (version IS ?) DESC, id DESC LIMIT 1",
                    (
                        dso_id,
                        candidate.source,
                        candidate.source_document_id,
                        version,
                        version,
                        version,
                    ),
                ).fetchone()
            else:
                existing = connection.execute(
                    "SELECT id, hash, source_url, version, source_publication_status, source_type "
                    "FROM document "
                    "WHERE dso_id=? AND source=? "
                    "AND COALESCE(source_document_id, '')=COALESCE(?, '') AND source_url=? "
                    "ORDER BY id DESC LIMIT 1",
                    (dso_id, candidate.source, candidate.source_document_id, candidate.source_url),
                ).fetchone()
            if existing is not None:
                if existing["hash"] is None:
                    connection.execute(
                        "UPDATE document SET title=?, version=?, current_to=?, source_url=?, "
                        "source_publication_status=COALESCE(?, source_publication_status), "
                        "source_type=COALESCE(source_type, ?), updated_at=? WHERE id=?",
                        (
                            candidate.title,
                            version,
                            current_to,
                            candidate.source_url,
                            status,
                            candidate.source_type,
                            stamp,
                            existing["id"],
                        ),
                    )
                elif (
                    existing["source_url"] != candidate.source_url
                    or (stable_id and existing["version"] is None and version is not None)
                    or (status is not None and status != existing["source_publication_status"])
                    or (existing["source_type"] is None and candidate.source_type is not None)
                ):
                    connection.execute(
                        "UPDATE document SET source_url=?, version=COALESCE(version, ?), "
                        "source_publication_status=COALESCE(?, source_publication_status), "
                        "source_type=COALESCE(source_type, ?), updated_at=? WHERE id=?",
                        (
                            candidate.source_url,
                            version,
                            status,
                            candidate.source_type,
                            stamp,
                            existing["id"],
                        ),
                    )
                known += 1
                continue
            connection.execute(
                "INSERT INTO document(dso_id, title, source_document_id, source_url, source, "
                "version, current_to, source_publication_status, source_type, nap_year, "
                "is_selected, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    dso_id,
                    candidate.title,
                    candidate.source_document_id,
                    candidate.source_url,
                    candidate.source,
                    version,
                    current_to,
                    status,
                    candidate.source_type,
                    candidate.nap_year
                    if candidate.nap_year is not None
                    else infer_nap_year(candidate.title, candidate.version),
                    stamp,
                    stamp,
                ),
            )
            created += 1
    return created, known


def documents_for_download(
    database: Path, provider: str | None, document: str | None, force: bool
) -> list[sqlite3.Row]:
    """Select pending documents, or downloaded documents for a forced refresh.

    A document is pending when it has no file and is the newest registered document of its
    DSO, source and upload slot (`source_type`). Older documents without a file are history
    (rows migrated from the legacy database, or discoveries superseded before download);
    only an explicit `document` selects them.

    Args:
        database: Metadata database.
        provider: Optional provider slug.
        document: Optional exact title or numeric document ID.
        force: Include previously downloaded documents.

    Returns:
        Matching document rows.
    """
    query = "SELECT d.*, v.slug FROM document d JOIN dso v ON v.id=d.dso_id WHERE 1=1"
    parameters: list[str | int] = []
    if not force:
        query += " AND d.file_path IS NULL"
        if document is None:
            query += (
                " AND d.id=(SELECT MAX(n.id) FROM document n "
                "WHERE n.dso_id=d.dso_id AND n.source=d.source "
                "AND n.source_type IS d.source_type)"
            )
    elif document is None:
        query += " AND d.is_selected=1 AND d.source_url IS NOT NULL"
    if provider is not None:
        query += " AND v.slug=?"
        parameters.append(provider)
    if document is not None:
        query += " AND (d.title=? OR d.id=?)" if document.isdecimal() else " AND d.title=?"
        parameters.append(document)
        if document.isdecimal():
            parameters.append(int(document))
    query += " ORDER BY v.slug, d.id"
    with connect(database) as connection:
        return connection.execute(query, parameters).fetchall()


def create_download_run(database: Path, script: str) -> int:
    """Create one run for one CLI download invocation.

    Args:
        database: Metadata database.
        script: Invoked command line.

    Returns:
        New run ID.
    """
    with connect(database) as connection:
        return connection.execute(
            "INSERT INTO download_run(script, created_at) VALUES (?, ?) RETURNING id",
            (script, now()),
        ).fetchone()[0]


def record_download(
    database: Path, root: Path, row: sqlite3.Row, content: bytes, run_id: int
) -> tuple[int, bool]:
    """Persist a verified PDF report or XLSX file and its first download run.

    The content must match the document's upload slot: a PDF for `report`, an XLSX for
    `measures` and `compact`. A new VNBdigital file replaces the selected file of the same
    DSO, NAP round and slot, including a locally imported one; deselected files lose their
    compact sheet mark, and a file from the compact slot takes it over (see
    `_mark_compact_sheet` for swapped uploads). Bytes already stored
    for the DSO are not stored again: a stored file without a source ID (a local import)
    gets the VNBdigital provenance of the download instead.

    Args:
        database: Metadata database.
        root: Data repository root.
        row: Discovered document.
        content: Downloaded bytes.
        run_id: Download invocation ID.

    Returns:
        Document ID and whether this content was newly stored.

    Raises:
        ValueError: If the content does not match the document's slot.
    """
    spreadsheet = row["source_type"] in XLSX_SOURCE_TYPES
    if not content.startswith(_XLSX_SIGNATURE if spreadsheet else _PDF_SIGNATURE):
        expected = "an XLSX" if spreadsheet else "a PDF"
        raise ValueError(f"Source did not return {expected}: document #{row['id']}")
    digest = hashlib.sha256(content).hexdigest()
    relative = (
        f"documents/{row['slug']}/{digest[:16]}.xlsx"
        if spreadsheet
        else f"pdf/{row['slug']}/{digest[:16]}.pdf"
    )
    write_bytes(root, relative, content)
    with connect(database) as connection:
        existing = connection.execute(
            "SELECT id, source, source_document_id, is_selected, nap_year FROM document "
            "WHERE dso_id=? AND hash=?",
            (row["dso_id"], digest),
        ).fetchone()
        if existing is not None and existing["id"] != row["id"]:
            if row["hash"] is None:
                same_file = (
                    row["source"] == existing["source"] == "vnbdigital"
                    and row["source_document_id"]
                    and row["source_document_id"] == existing["source_document_id"]
                )
                imported = row["source"] == "vnbdigital" and existing["source_document_id"] is None
                if same_file or imported:
                    connection.execute(
                        "UPDATE document SET source=?, source_document_id=?, source_url=?, "
                        "version=COALESCE(?, version), "
                        "source_publication_status=COALESCE(?, source_publication_status), "
                        "source_type=COALESCE(?, source_type), updated_at=? WHERE id=?",
                        (
                            row["source"],
                            row["source_document_id"],
                            row["source_url"],
                            row["version"],
                            row["source_publication_status"],
                            row["source_type"],
                            now(),
                            existing["id"],
                        ),
                    )
                    if row["source_type"] == "compact" and existing["is_selected"]:
                        _mark_compact_sheet(
                            connection, root, existing["id"], row["dso_id"], existing["nap_year"]
                        )
                connection.execute("DELETE FROM document WHERE id=?", (row["id"],))
            return existing["id"], False
        if row["hash"] == digest:
            return row["id"], False
        stamp = now()
        if row["hash"] is None:
            document_id = row["id"]
            connection.execute(
                "UPDATE document SET created_by_run_id=?, hash=?, file_path=?, "
                "is_selected=1, updated_at=? WHERE id=?",
                (run_id, digest, relative, stamp, document_id),
            )
            if row["source"] == "vnbdigital":
                # One current file per operator, NAP round and slot: a new measure list
                # replaces the previous one (also a locally imported one) of the same round,
                # never the report, the compact sheet or the plans of other rounds.
                connection.execute(
                    "UPDATE document SET is_selected=0, is_compact_sheet=0 "
                    "WHERE dso_id=? AND nap_year IS ? AND source_type IS ? AND id<>? "
                    "AND source IN (?, 'local_import')",
                    (
                        row["dso_id"],
                        row["nap_year"],
                        row["source_type"],
                        document_id,
                        row["source"],
                    ),
                )
            elif row["source_document_id"] is not None:
                connection.execute(
                    "UPDATE document SET is_selected=0, is_compact_sheet=0 "
                    "WHERE dso_id=? AND source=? AND source_document_id=? AND id<>?",
                    (row["dso_id"], row["source"], row["source_document_id"], document_id),
                )
        else:
            document_id = connection.execute(
                "INSERT INTO document(dso_id, created_by_run_id, title, source_document_id, "
                "hash, source_url, source, version, current_to, nap_year, "
                "source_publication_status, source_type, file_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    row["dso_id"],
                    run_id,
                    row["title"],
                    row["source_document_id"],
                    digest,
                    row["source_url"],
                    row["source"],
                    row["version"],
                    row["current_to"],
                    row["nap_year"],
                    row["source_publication_status"],
                    row["source_type"],
                    relative,
                    stamp,
                    stamp,
                ),
            ).fetchone()[0]
            connection.execute(
                "UPDATE document SET is_selected=0, is_compact_sheet=0 WHERE id=?", (row["id"],)
            )
        if row["source_type"] == "compact":
            _mark_compact_sheet(connection, root, document_id, row["dso_id"], row["nap_year"])
        return document_id, True


def _mark_compact_sheet(
    connection: sqlite3.Connection,
    root: Path,
    document_id: int,
    dso_id: int,
    nap_year: int | None,
) -> None:
    """Mark the DSO's compact sheet of the round after a download from the compact slot.

    The file from the compact slot gets the mark, replacing the previous one, unless it lacks
    the compact sheet anchor while another selected workbook of the round has it: some DSOs
    upload their measure list into the compact slot and vice versa (AllgäuNetz 2026). The
    anchored workbook then gets the mark, the one already marked first. Without an anchor in
    any workbook the slot decides.
    """
    if nap_year is None:
        return
    workbooks = connection.execute(
        "SELECT id, file_path FROM document WHERE dso_id=? AND nap_year=? AND is_selected=1 "
        "AND file_path LIKE '%.xlsx' ORDER BY id=? DESC, is_compact_sheet DESC, id DESC",
        (dso_id, nap_year, document_id),
    ).fetchall()
    document_id = next(
        (row["id"] for row in workbooks if _has_anchor(root / row["file_path"])), document_id
    )
    stamp = now()
    connection.execute(
        "UPDATE document SET is_compact_sheet=0, updated_at=? "
        "WHERE dso_id=? AND nap_year=? AND is_compact_sheet=1 AND id<>?",
        (stamp, dso_id, nap_year, document_id),
    )
    connection.execute(
        "UPDATE document SET is_compact_sheet=1, updated_at=? WHERE id=? AND is_compact_sheet=0",
        (stamp, document_id),
    )


def _has_anchor(path: Path) -> bool:
    try:
        return has_compact_sheet(path)
    except (OSError, zipfile.BadZipFile):
        return False


def documents_for_extraction(
    database: Path, provider: str | None, document: str | None, tool: str, force: bool
) -> list[sqlite3.Row]:
    """Select downloaded documents needing extraction with a tool.

    The `xlsx` tool reads XLSX documents, every other tool PDF documents.

    Args:
        database: Metadata database.
        provider: Optional provider slug.
        document: Optional exact title or numeric ID.
        tool: Extractor name.
        force: Include already extracted documents.

    Returns:
        Matching document rows.
    """
    suffix = ".xlsx" if tool == "xlsx" else ".pdf"
    query = (
        "SELECT d.*, v.slug FROM document d JOIN dso v ON v.id=d.dso_id WHERE d.file_path LIKE ?"
    )
    parameters: list[str | int] = [f"%{suffix}"]
    if document is None:
        query += " AND d.is_selected=1"
    if not force:
        query += " AND NOT EXISTS (SELECT 1 FROM extract_table e "
        query += "WHERE e.document_id=d.id AND e.tool=? AND e.extract_is_archived=0)"
        query += " AND NOT EXISTS (SELECT 1 FROM extraction_artifact a "
        query += "WHERE a.document_id=d.id AND a.tool=?)"
        parameters.extend((tool, tool))
    if provider is not None:
        query += " AND v.slug=?"
        parameters.append(provider)
    if document is not None:
        query += " AND (d.title=? OR d.id=?)" if document.isdecimal() else " AND d.title=?"
        parameters.append(document)
        if document.isdecimal():
            parameters.append(int(document))
    query += " ORDER BY v.slug, d.id"
    with connect(database) as connection:
        return connection.execute(query, parameters).fetchall()


def verify_document(root: Path, row: sqlite3.Row) -> Path:
    """Verify a document's file before extraction.

    Args:
        root: Data repository root.
        row: Downloaded document row.

    Returns:
        Verified file path.
    """
    return checked_file(root, row["file_path"], row["hash"])


def store_extraction(
    database: Path,
    root: Path,
    document_id: int,
    tool: str,
    output: Path,
    script_path: str,
    script_hash: str,
) -> int:
    """Import one extractor result without replacing prior reviewed data.

    Args:
        database: Metadata database.
        root: Data repository root.
        document_id: Source document ID.
        tool: Extractor name.
        output: Directory with metadata.json and CSV files.
        script_path: Saved extraction code snapshot.
        script_hash: Snapshot SHA-256.

    Returns:
        Number of extracted tables stored.
    """
    metadata = json.loads((output / "metadata.json").read_text(encoding="utf-8"))
    tables = metadata["tables"]
    native = output / "result" / "nap"
    if not tables and not (native / "output.md").is_file():
        return 0
    source = f"{document_id}/{tool}/{script_hash[:12]}/{metadata['generated_at']}"
    source_key = hashlib.sha256(source.encode()).hexdigest()[:12]
    base = (
        f"extracted/{metadata['provider_slug']}/"
        f"{metadata['source_sha256'][:16]}/{tool}/{source_key}"
    )
    native_files: list[dict[str, str]] = []
    markdown_hash = None
    if native.is_dir():
        for path in sorted(native.rglob("*")):
            if path.is_file():
                relative = f"{base}/native/{path.relative_to(native).as_posix()}"
                digest = write_bytes(root, relative, path.read_bytes())
                native_files.append({"path": relative, "hash": digest})
                if path == native / "output.md":
                    markdown_hash = digest
    with connect(database) as connection:
        artifact_id = None
        if markdown_hash:
            artifact_id = connection.execute(
                "INSERT INTO extraction_artifact"
                "(document_id, kind, file_path, hash, tool, created_at) "
                "VALUES (?, 'markdown', ?, ?, ?, ?) ON CONFLICT(document_id, file_path) "
                "DO UPDATE SET hash=excluded.hash RETURNING id",
                (
                    document_id,
                    f"{base}/native/output.md",
                    markdown_hash,
                    tool,
                    metadata["generated_at"],
                ),
            ).fetchone()[0]
        if not tables:
            return 0
        connection.execute(
            "UPDATE extract_table SET extract_is_archived=1, is_selected=0 "
            "WHERE document_id=? AND tool=? AND extract_is_archived=0",
            (document_id, tool),
        )
        for table in tables:
            content = (output / table["file"]).read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            relative = f"{base}/table_{table['table_number']:03}.csv"
            write_bytes(root, relative, content)
            notes = {
                key: table.get(key)
                for key in ("rows", "columns", "title", "source_id", "status", "merged")
            }
            if native_files:
                notes["native_files"] = native_files
            connection.execute(
                "INSERT INTO extract_table(document_id, artifact_id, tool, table_number, "
                "page_table_index, pages, regions, extract_table_hash, extract_table_path, "
                "extract_table_notes, extract_script, extract_script_hash, extract_created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    document_id,
                    artifact_id,
                    tool,
                    table["table_number"],
                    table["table_number"],
                    json.dumps(table.get("pages", [])),
                    json.dumps(table.get("regions", [])),
                    digest,
                    relative,
                    json.dumps(notes),
                    script_path,
                    script_hash,
                    now(),
                ),
            )
    return len(tables)
