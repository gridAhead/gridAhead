# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Metadata access, proposal storage and atomic classified-output publication."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from filelock import FileLock, Timeout
from pydantic import ValidationError

from nap_tool.data import checked_file, replace_file, resolve_path
from nap_tool.database.repository import now
from nap_tool.database.schema import TABLE_TYPE_GRID_MEASURES, connect, require_version

from . import ClassificationResult, classify
from .compact_sheet import CompactSheet, read_compact_sheet
from .config import CONFIG_PATH, load_config
from .proposals import (
    LOCATION_KINDS,
    ROLE_COLUMNS,
    SOURCE_FIELDS,
    STAGE1_LOCATIONS,
    ProposalLine,
    audit_sample,
    column_groups,
    input_sha256,
    pick_proposals,
    quote_error,
    row_id,
)
from .rules import DERIVED_FIELDS, LIST_SEPARATOR, comparison
from .validation import markdown_report, with_metric_expectations

GRID_MEASURE_TYPE_PREFIX = "Maßnahmentabelle"
OUTPUT_FILES = (
    "classified.csv",
    "validation_report.md",
    "validation_report.json",
    "unmapped_values.csv",
)
VERSIONS_DIR = ".versions"  # holds output generations; see ADR-0006
REVIEW_COLUMNS = [
    "proposal_id",
    "row_id",
    "reason",
    *SOURCE_FIELDS,
    "stage1_location",
    "proposal",
    "quote",
    "candidate",
    "decision",
]


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def csv_bytes(rows: list[dict], headers: list[str]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def is_grid_measure_type(connection: sqlite3.Connection, table_type_id: int) -> bool:
    """Tell whether a table type is a grid-measure table, such as one per NAP year.

    Args:
        connection: Open metadata database.
        table_type_id: Table type to check.

    Returns:
        True for the built-in grid-measure type and for types named like it,
        for example "Maßnahmentabelle (XLSX-Vorlage)".
    """
    if table_type_id == TABLE_TYPE_GRID_MEASURES:
        return True
    row = connection.execute("SELECT name FROM table_type WHERE id=?", (table_type_id,)).fetchone()
    return row is not None and row["name"].casefold().startswith(
        GRID_MEASURE_TYPE_PREFIX.casefold()
    )


def year_config_path(config_path: Path, years: list[int]) -> Path:
    """Pick the year-specific classification YAML for a set of a single NAP year.

    Args:
        config_path: Requested classification YAML.
        years: NAP years selected by the set; empty means all years.

    Returns:
        ``classify_<year>.yaml`` beside the default file when the default file was
        requested, the set has exactly one year and that file exists; otherwise the
        requested path. An explicitly chosen non-default file is never replaced.
    """
    if config_path != CONFIG_PATH or len(years) != 1:
        return config_path
    candidate = config_path.with_name(f"classify_{years[0]}.yaml")
    return candidate if candidate.is_file() else config_path


@contextmanager
def database(root: Path) -> Iterator[sqlite3.Connection]:
    """Open the metadata database read-only after checking its version.

    Args:
        root: Data repository root.

    Yields:
        Read-only connection with row access by column name.

    Raises:
        ValueError: If the database file is missing.
        RuntimeError: If the database version differs from DB_VERSION.
    """
    path = root / "nap_tool.sqlite"
    if not path.is_file():
        raise ValueError(f"Metadata database not found: {path}; check NAP_DATA_DIR")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        require_version(connection, path)
        yield connection
    finally:
        connection.close()


def selected_set(root: Path, scheme_id: int, set_id: int | None) -> int:
    with database(root.resolve()) as connection:
        scheme = connection.execute(
            "SELECT initial_set_id FROM harmonize_scheme WHERE id=?", (scheme_id,)
        ).fetchone()
        if scheme is None:
            raise ValueError("Harmonization scheme not found")
        effective_set = set_id if set_id is not None else scheme["initial_set_id"]
        if effective_set is None:
            raise ValueError("Choose a set before running classification")
        selected = connection.execute(
            "SELECT table_type_id FROM harmonize_set WHERE id=?", (effective_set,)
        ).fetchone()
        if selected is None or not is_grid_measure_type(connection, selected["table_type_id"]):
            raise ValueError("Classification requires an existing grid-measure set")
        return effective_set


def _compact_sheets(
    connection: sqlite3.Connection, root: Path, config_path: Path
) -> dict[str, CompactSheet]:
    """Parse the compact sheet marked for each DSO in the config's NAP round."""
    year = load_config(config_path).round.year
    sheets = {}
    for row in connection.execute(
        "SELECT d.id, d.file_path, d.hash, v.slug FROM document d JOIN dso v ON v.id=d.dso_id "
        "WHERE d.is_compact_sheet=1 AND d.nap_year=? ORDER BY v.slug",
        (year,),
    ):
        try:
            path = checked_file(root, row["file_path"], row["hash"])
        except RuntimeError as error:
            sheets[row["slug"]] = CompactSheet(
                row["id"], f"compact sheet file unavailable: {error}"
            )
            continue
        sheets[row["slug"]] = read_compact_sheet(path, row["id"])
    return sheets


def inputs(
    root: Path,
    scheme_id: int | None = None,
    config_path: Path = CONFIG_PATH,
    *,
    set_id: int | None = None,
    with_compact_sheets: bool = True,
) -> dict:
    """Gather what classifying a set needs and the fingerprint of those inputs.

    Args:
        root: Data repository root.
        scheme_id: Harmonization scheme.
        config_path: Classification YAML.
        set_id: Set to classify; defaults to the scheme's initial set.
        with_compact_sheets: Parse the compact sheets. Without them (`{}`) the
            fingerprint is None; only `run` and `output_status` need either.

    Returns:
        Scheme, set id, harmonized path, fields, DSO identifiers, compact sheets,
        config, proposals and fingerprint.
    """
    root = root.resolve()
    with database(root) as connection:
        if scheme_id is None:
            raise ValueError("Choose a harmonization scheme before running classification")
        scheme = connection.execute(
            "SELECT * FROM harmonize_scheme WHERE id=?", (scheme_id,)
        ).fetchone()
        if scheme is None:
            raise ValueError("Harmonization scheme not found")
        if set_id is None:
            set_id = scheme["initial_set_id"]
        if set_id is None:
            raise ValueError("Choose a set before running classification")
        selected = connection.execute(
            "SELECT * FROM harmonize_set WHERE id=?", (set_id,)
        ).fetchone()
        if selected is None or not is_grid_measure_type(connection, selected["table_type_id"]):
            raise ValueError("Classification requires an existing grid-measure set")
        config_path = year_config_path(config_path, json.loads(selected["years"]))
        pair = connection.execute(
            "SELECT * FROM harmonize_set_output WHERE set_id=? AND scheme_id=?",
            (set_id, scheme["id"]),
        ).fetchone()
        if pair is None:
            raise ValueError("Selected set has no output; generate its harmonized table first")
        scheme = {**dict(scheme), **dict(pair), "id": scheme["id"]}
        if not scheme["source_manifest_hash"]:
            raise ValueError("Harmonized output is stale; regenerate it first")
        path = checked_file(root, scheme["output_path"], scheme["output_hash"])
        fields = [
            dict(row)
            for row in connection.execute(
                "SELECT field_key,title FROM harmonize_field "
                "WHERE scheme_id=? ORDER BY position,id",
                (scheme["id"],),
            )
        ]
        # ponytail: parsing every DSO's XLSX takes seconds; skipped where unused.
        compact_sheets = (
            _compact_sheets(connection, root, config_path) if with_compact_sheets else {}
        )
        identifiers = {
            row["slug"]: {key: row[key] or "" for key in ["name", "mastr_nr", "bdew_code"]}
            for row in connection.execute("SELECT * FROM dso ORDER BY slug")
        }
        # Source/cleaning changes can invalidate a generated table without altering its CSV.
        # Use the same source resolver as harmonization; never modify metadata here.
        from fastapi import HTTPException

        from nap_tool.ui.harmonize_api import (
            _fields,
            _pair_manifest,
            _pair_tables,
        )

        try:
            tables = _pair_tables(connection, root, scheme, pair["set_id"])
        except HTTPException as error:
            raise ValueError(f"Harmonized source unavailable: {error.detail}") from error
        # Proposals have no set (ADR-0008); keep those of this table's records, so other
        # sets' proposals keep the output fresh.
        proposals = load_proposals(connection)
        if proposals:
            with path.open(encoding="utf-8-sig", newline="") as source:
                row_ids = {row_id(record) for record in csv.DictReader(source)}
            proposals = {key: items for key, items in proposals.items() if key in row_ids}
        current = _pair_manifest(_fields(connection, scheme, tables), tables)
        if current != scheme["source_manifest_hash"]:
            raise ValueError("Harmonized sources changed; regenerate the harmonized table first")
    config = load_config(config_path)
    fingerprint = hashlib.sha256(
        json_bytes(
            {
                "input_hash": scheme["output_hash"],
                "set_id": set_id,
                "fields": fields,
                "scheme_updated_at": scheme["updated_at"],
                "identifiers": identifiers,
                "compact_sheets": {
                    slug: [sheet.document_id, sheet.error] for slug, sheet in compact_sheets.items()
                },
                "config": config.model_dump(),
                # ponytail: only when present, so outputs from before proposals stay fresh
                **({"proposals": proposals} if proposals else {}),
            }
        )
    ).hexdigest()
    if not with_compact_sheets:
        fingerprint = None  # it would not cover the compact sheets
    return dict(
        scheme=dict(scheme),
        set_id=set_id,
        path=path,
        fields=fields,
        identifiers=identifiers,
        compact_sheets=compact_sheets,
        config=config,
        proposals=proposals,
        fingerprint=fingerprint,
    )


def load_proposals(connection: sqlite3.Connection) -> dict[str, list[dict]]:
    """Read every proposal and its locations; rejected ones only supersede (ADR-0009).

    Args:
        connection: Open metadata database.

    Returns:
        Proposals by row id, oldest created first, each with `id`, `status`, `input_sha256`,
        `created_at` and
        `locations` (`role`, `name`, `kind`, `candidate`, `quote`) in submission order.
    """
    proposals: dict[int, dict] = {}
    by_row: dict[str, list[dict]] = {}
    for row in connection.execute(
        "SELECT p.id, p.row_id, p.status, p.input_sha256, p.created_at, l.role, l.name, l.kind, "
        "l.candidate, "
        "l.evidence_quote "
        "FROM proposal p JOIN proposal_location l ON l.proposal_id = p.id "
        "ORDER BY p.created_at, p.id, l.id"
    ):
        if row["id"] not in proposals:
            proposals[row["id"]] = dict(
                id=row["id"],
                status=row["status"],
                input_sha256=row["input_sha256"],
                created_at=row["created_at"],
                locations=[],
            )
            by_row.setdefault(row["row_id"], []).append(proposals[row["id"]])
        proposals[row["id"]]["locations"].append(
            dict(
                role=row["role"],
                name=row["name"],
                kind=row["kind"],
                candidate=row["candidate"],
                quote=row["evidence_quote"],
            )
        )
    return by_row


def load_rows(state: dict) -> tuple[list[dict[str, str]], list[str], dict[str, str]]:
    with state["path"].open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)):
            raise ValueError("Ambiguous duplicate CSV headers; fix the harmonization scheme")
        rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError("Malformed CSV row; regenerate the harmonized table")
    mapping = {header: header for header in headers}
    for field in state["fields"]:
        key, title = field["field_key"], field["title"]
        if key and title in headers:
            if key in mapping and mapping[key] != title:
                raise ValueError(f"Ambiguous field mapping: {key}; fix the harmonization scheme")
            mapping[key] = title
    missing = [key for key in state["config"].required_fields if key not in mapping]
    if missing:
        raise ValueError(
            "Missing required input fields: "
            + ", ".join(missing)
            + "; fix and regenerate the harmonization scheme"
        )
    if set(headers) & set(DERIVED_FIELDS):
        raise ValueError("Input contains reserved derived fields; fix the harmonization scheme")
    return rows, headers, mapping


def run(
    root: Path,
    scheme_id: int | None = None,
    config_path: Path = CONFIG_PATH,
    *,
    set_id: int | None = None,
) -> ClassificationResult:
    root = root.resolve()
    state = inputs(root, scheme_id, config_path, set_id=set_id)
    scheme_id = state["scheme"]["id"]
    set_id = state["set_id"]
    parent = root / "classified" / f"set_{set_id}"
    parent.mkdir(parents=True, exist_ok=True)
    try:
        acquired = FileLock(parent / f".scheme_{scheme_id}.lock", timeout=0).acquire()
    except Timeout as error:
        raise ValueError("Classification is already running for this scheme") from error
    with acquired:
        state = inputs(root, scheme_id, config_path, set_id=set_id)
        rows, headers, mapping = load_rows(state)
        result = classify(
            rows,
            state["config"],
            state["identifiers"],
            field_mapping=mapping,
            compact_sheets=state["compact_sheets"],
            proposals=state["proposals"],
        )
        contents = {
            "classified.csv": csv_bytes(result.rows, headers + DERIVED_FIELDS),
            "validation_report.md": markdown_report(result.report).encode(),
            "validation_report.json": json_bytes(result.report),
            "unmapped_values.csv": csv_bytes(
                result.unmapped, ["field", "value", "count", "dso_slugs"]
            ),
        }
        manifest = dict(
            fingerprint=state["fingerprint"],
            scheme_id=scheme_id,
            set_id=set_id,
            hashes={name: hashlib.sha256(data).hexdigest() for name, data in contents.items()},
        )
        contents["run_manifest.json"] = json_bytes(manifest)
        # Write a complete immutable generation, then switch the pointer to it, so all
        # files switch together (ADR-0006).
        versions = parent / VERSIONS_DIR
        versions.mkdir(exist_ok=True)
        generation = f"scheme_{scheme_id}_{uuid.uuid4().hex}"
        destination = versions / generation
        destination.mkdir()
        try:
            for name, content in contents.items():
                (destination / name).write_bytes(content)
            if (
                inputs(root, scheme_id, config_path, set_id=set_id)["fingerprint"]
                != state["fingerprint"]
            ):
                raise ValueError("Input changed during classification; run again")
            publish_pointer(parent, scheme_id, generation)
        except BaseException:
            shutil.rmtree(destination)
            raise
        return result


def is_generation(scheme_id: int, name: str) -> bool:
    """Tell whether a name is an output generation of a scheme.

    Args:
        scheme_id: Harmonization scheme.
        name: Candidate directory name under `.versions/`.

    Returns:
        True for `scheme_<scheme>_<32 hex>`; separators and `..` never match.
    """
    return re.fullmatch(rf"scheme_{scheme_id}_[0-9a-f]{{32}}", name) is not None


def publish_pointer(set_directory: Path, scheme_id: int, generation: str) -> None:
    """Atomically point a scheme at an existing output generation.

    Args:
        set_directory: `classified/set_<set>` directory.
        scheme_id: Harmonization scheme.
        generation: Directory name under `.versions/`.

    Raises:
        ValueError: If the generation name does not belong to the scheme.
        PermissionError: If the pointer stays in use by another process.
    """
    if not is_generation(scheme_id, generation):
        raise ValueError(f"Invalid classification generation for scheme {scheme_id}")
    pointer = _pointer(set_directory, scheme_id)
    temporary = pointer.with_name(f".{pointer.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(generation, encoding="utf-8")
    try:
        replace_file(temporary, pointer)
    finally:
        temporary.unlink(missing_ok=True)


def published_directory(set_directory: Path, scheme_id: int) -> Path:
    """Return the output generation a scheme's pointer names.

    Args:
        set_directory: `classified/set_<set>` directory.
        scheme_id: Harmonization scheme.

    Returns:
        Generation directory under `.versions/`.

    Raises:
        FileNotFoundError: If the scheme has no published output.
        ValueError: If the pointer is malformed.
    """
    pointer = _pointer(set_directory, scheme_id)
    generation = pointer.read_text(encoding="utf-8").strip()
    if not is_generation(scheme_id, generation):
        raise ValueError(f"Malformed classification pointer: {pointer.name}")
    return set_directory / VERSIONS_DIR / generation


def _pointer(set_directory: Path, scheme_id: int) -> Path:
    return set_directory / f"scheme_{scheme_id}.current"


def saved_output(root: Path, scheme_id: int, *, set_id: int | None = None) -> tuple[Path, dict]:
    set_id = selected_set(root, scheme_id, set_id)
    directory = published_directory(resolve_path(root, f"classified/set_{set_id}"), scheme_id)
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    if manifest.get("scheme_id") != scheme_id or manifest.get("set_id") != set_id:
        raise ValueError("Classification output belongs to a different set or scheme")
    for name in OUTPUT_FILES:
        checked_file(
            root, str((directory / name).relative_to(root.resolve())), manifest["hashes"][name]
        )
    return directory, manifest


def output_status(
    root: Path, scheme_id: int, config_path: Path = CONFIG_PATH, *, set_id: int | None = None
) -> dict:
    try:
        directory, manifest = saved_output(root, scheme_id, set_id=set_id)
    except FileNotFoundError:
        return dict(has_output=False, stale=False, reason="", report=None)
    report = json.loads((directory / "validation_report.json").read_text(encoding="utf-8"))
    try:
        if any("expected" not in item for item in report["metrics"]):
            report = with_metric_expectations(report, load_config(config_path).validation)
            report["expected_values_source"] = "current_configuration"
        state = inputs(root, scheme_id, config_path, set_id=set_id)
        stale = state["fingerprint"] != manifest["fingerprint"]
        reason = (
            "Input, configuration or DSO identifiers changed; rerun classification" if stale else ""
        )
    except (ValueError, RuntimeError, OSError) as error:
        stale, reason = True, str(error)
    return dict(
        has_output=True,
        stale=stale,
        reason=reason,
        report=report,
    )


def source_records(root: Path, scheme_id: int, set_id: int) -> dict[str, dict[str, str]]:
    """Read the records of a set's harmonized table, keyed by row id.

    Args:
        root: Data repository root.
        scheme_id: Harmonization scheme.
        set_id: Grid-measure set.

    Returns:
        Records with stable field keys, by row id (`<extract table>-<row number>`).

    Raises:
        ValueError: If the harmonized table is missing, stale or malformed.
    """
    state = inputs(root, scheme_id, set_id=set_id, with_compact_sheets=False)
    rows, _, mapping = load_rows(state)
    return {row_id(record): record for record in with_field_keys(rows, mapping)}


def with_field_keys(rows: list[dict[str, str]], mapping: dict[str, str]) -> list[dict[str, str]]:
    """Add the stable field keys to rows read with their original CSV headers.

    Args:
        rows: Rows by original header.
        mapping: Stable field keys mapped to the original CSV headers.

    Returns:
        Each row with its stable field keys added.
    """
    return [
        {**row, **{key: row.get(header, "") for key, header in mapping.items()}} for row in rows
    ]


def _insert_locations(db: sqlite3.Connection, proposal_id: int, locations: Iterable[tuple]) -> None:
    """Store a proposal's locations as (role, name, kind, evidence field, quote, candidate)."""
    db.executemany(
        "INSERT INTO proposal_location(proposal_id,role,name,kind,evidence_field,"
        "evidence_quote,candidate) VALUES (?,?,?,?,?,?,?)",
        [(proposal_id, *location) for location in locations],
    )


def add_proposals(
    root: Path,
    records: dict[str, dict[str, str]],
    lines: Iterable[str],
    model: str,
    skill_version: str,
) -> list[dict]:
    """Check proposal JSON lines and store each passing one as `proposed` (ADR-0008).

    A line becomes one proposal per location column it fills (ADR-0009).

    Args:
        root: Data repository root.
        records: Records with stable field keys, by row id.
        lines: Proposal JSON lines; blank lines are skipped.
        model: Model that made the proposals.
        skill_version: Version of the Skill that guided the model.

    Returns:
        One report per non-blank line: its line number, row id and status, with the
        proposal ids if stored or the reason if rejected.
    """
    report = []
    created_at = now()
    with connect(root / "nap_tool.sqlite") as db:
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                proposal = ProposalLine.model_validate_json(line)
            except ValidationError as error:
                first = error.errors()[0]
                where = ".".join(str(part) for part in first["loc"])
                reason = f"{where}: {first['msg']}" if where else first["msg"]
                report.append(dict(line=number, row_id=None, status="rejected", reason=reason))
                continue
            record = records.get(proposal.row_id)
            reason = "unknown row_id" if record is None else quote_error(record, proposal)
            if reason:
                report.append(
                    dict(line=number, row_id=proposal.row_id, status="rejected", reason=reason)
                )
                continue
            proposal_ids = []
            for locations in column_groups(proposal.locations).values():
                proposal_id = db.execute(
                    "INSERT INTO proposal(row_id,input_sha256,model,skill_version,created_at) "
                    "VALUES (?,?,?,?,?)",
                    (proposal.row_id, input_sha256(record), model, skill_version, created_at),
                ).lastrowid
                _insert_locations(
                    db,
                    proposal_id,
                    [
                        (
                            location.role,
                            location.name,
                            location.kind,
                            location.evidence.field,
                            location.evidence.quote,
                            location.candidate,
                        )
                        for location in locations
                    ],
                )
                proposal_ids.append(proposal_id)
            report.append(
                dict(
                    line=number, row_id=proposal.row_id, status="stored", proposal_ids=proposal_ids
                )
            )
    return report


def _stage1_of_proposed_dsos(
    state: dict, rows: list[dict[str, str]], mapping: dict[str, str]
) -> ClassificationResult:
    """Classify by the stage-1 rules alone the rows of the DSOs that have proposals.

    Proposals are judged against the rule results. Stage 1 links rows only within a DSO
    (unusual high voltages, duplicates), so classifying a DSO's rows on their own gives
    the same results as classifying the whole set, in a fraction of the time.
    """
    dsos = {row.get("dso_slug", "") for row in rows if row_id(row) in state["proposals"]}
    rows = [row for row in rows if row.get("dso_slug", "") in dsos]
    return classify(rows, state["config"], state["identifiers"], field_mapping=mapping)


def review_rows(
    root: Path, scheme_id: int, set_id: int, config_path: Path = CONFIG_PATH
) -> list[dict[str, str]]:
    """Collect the unreviewed proposals of a set's records that a human should check.

    Args:
        root: Data repository root.
        scheme_id: Harmonization scheme.
        set_id: Grid-measure set.
        config_path: Classification YAML, as given to `classify`.

    Returns:
        Review CSV rows (REVIEW_COLUMNS): every conflicting proposal `classify` would
        consider, then the audit sample of auto-accepted ones.

    Raises:
        ValueError: If the harmonized table is missing, stale or malformed.
    """
    state = inputs(root, scheme_id, config_path, set_id=set_id, with_compact_sheets=False)
    rows, _, mapping = load_rows(state)
    result = _stage1_of_proposed_dsos(state, rows, mapping)
    review, auto = [], []
    for out, record in zip(result.rows, with_field_keys(result.rows, mapping)):
        flags = set(out["inferred_flags"].split(LIST_SEPARATOR))
        proposals = state["proposals"].get(out["row_id"], [])
        picked, conflicts = pick_proposals(record, out, flags, proposals)
        review += [_review_row(record, conflict, "conflict") for conflict in conflicts]
        for proposal in picked:
            if proposal["status"] == "proposed":
                kind = proposal["locations"][0]["kind"]
                row = _review_row(record, proposal, "audit")
                auto.append((record.get("dso_slug", ""), kind, row))
    return review + audit_sample(auto)


def _review_row(record: dict[str, str], proposal: dict, reason: str) -> dict:
    """Return the review CSV row (REVIEW_COLUMNS) of a proposal for a classified record."""
    locations = proposal["locations"]
    return dict(
        proposal_id=proposal["id"],
        row_id=record["row_id"],
        reason=reason,
        **{field: record.get(field, "") for field in SOURCE_FIELDS},
        stage1_location="; ".join(
            f"{label}: {record[column]}"
            for label, column in STAGE1_LOCATIONS.items()
            if record[column]
        ),
        proposal="; ".join(
            f"{location['role']}: {location['name']} ({location['kind']})" for location in locations
        ),
        # Several only for a via proposal, in the order of its names.
        quote="; ".join(location["quote"] for location in locations),
        candidate="; ".join(location["candidate"] or "" for location in locations),
        decision="",
    )


def proposal_overview(root: Path, scheme_id: int, set_id: int) -> list[dict]:
    """List the stored proposals of a set's records, as the UI review tab shows them.

    Nothing is classified: everything shown comes from the database and the stored
    classification output. States: `stale` (source text in the output differs from the
    one proposed for), `superseded` (a newer non-stale proposal of the column exists),
    else the stored status (`proposed`, `accepted`, `rejected`).

    Args:
        root: Data repository root.
        scheme_id: Harmonization scheme.
        set_id: Grid-measure set.

    Returns:
        One entry per proposal, by DSO, row id, column and state.

    Raises:
        ValueError: If the set and scheme have no classification output.
    """
    try:
        directory, _ = saved_output(root, scheme_id, set_id=set_id)
    except FileNotFoundError as error:
        raise ValueError("Run classification first") from error
    with database(root) as connection:
        stored = load_proposals(connection)
        titles = connection.execute(
            "SELECT field_key, title FROM harmonize_field WHERE scheme_id=? AND field_key<>''",
            (scheme_id,),
        ).fetchall()
    with (directory / "classified.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    # The output keeps the harmonized headers; the proposals hash the stable field keys.
    mapping = {key: title for key, title in titles if rows and title in rows[0]}
    classified = {row["row_id"]: row for row in with_field_keys(rows, mapping)}
    entries = []
    for rid, proposals in stored.items():
        row = classified.get(rid)
        if row is None:
            continue  # ponytail: record of another set, or gone; nothing to show
        digest = input_sha256(row)
        newest: dict[str, int] = {}
        for proposal in proposals:  # oldest first, so the last one per column wins
            if proposal["input_sha256"] == digest:
                newest[ROLE_COLUMNS[proposal["locations"][0]["role"]]] = proposal["id"]
        for proposal in proposals:
            column = ROLE_COLUMNS[proposal["locations"][0]["role"]]
            if proposal["input_sha256"] != digest:
                status = "stale"
            elif newest[column] != proposal["id"] and proposal["status"] == "proposed":
                status = "superseded"
            else:
                status = proposal["status"]
            entries.append(
                dict(
                    proposal_id=proposal["id"],
                    row_id=rid,
                    dso_slug=row.get("dso_slug", ""),
                    asset_type=row["inferred_asset_type"],
                    measure_type=row["inferred_measure_type"],
                    **{field: row.get(field, "") for field in SOURCE_FIELDS},
                    column=column.removeprefix("inferred_location_"),
                    stage1=row[column],
                    locations=[
                        {key: location[key] for key in ("name", "kind", "quote", "candidate")}
                        for location in proposal["locations"]
                    ],
                    state=status,
                    created_at=proposal["created_at"],
                )
            )
    order = list(STAGE1_LOCATIONS)
    return sorted(
        entries,
        key=lambda entry: (
            entry["dso_slug"],
            [int(part) for part in entry["row_id"].split("-")],
            order.index(entry["column"]),
            entry["state"],
        ),
    )


def _decide(
    db: sqlite3.Connection,
    proposal_id: object,
    decision: str,
    reviewed_at: str,
    kind: str | None = None,
) -> str:
    """Store one decision on a proposal; shared by the review CSV and the UI (ADR-0008).

    `accept` and `reject` set the status of an unreviewed proposal. Any other decision is
    a correction: corrected names separated by `;` in location order, stored as an accepted
    proposal with `model = human` (and `kind` for every location, if given). A correction
    rejects an unreviewed original and leaves a reviewed one as it is.

    Returns:
        `accepted`, `rejected` or `corrected`.

    Raises:
        ValueError: For an unknown proposal id, a verdict on a reviewed proposal or an
            invalid decision.
    """
    proposal = db.execute("SELECT * FROM proposal WHERE id=?", (proposal_id,)).fetchone()
    if proposal is None:
        raise ValueError(f"unknown proposal id {proposal_id!r}")
    status = {"accept": "accepted", "reject": "rejected"}.get(decision.casefold())
    if status and proposal["status"] != "proposed":
        raise ValueError(f"proposal {proposal_id} is already reviewed")
    if kind is not None and kind not in LOCATION_KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    locations = db.execute(
        "SELECT * FROM proposal_location WHERE proposal_id=? ORDER BY id", (proposal["id"],)
    ).fetchall()
    names = [name.strip() for name in decision.split(";")]
    if not status and (len(names) != len(locations) or not all(names)):
        raise ValueError(
            f"invalid decision {decision!r}; use accept, reject or "
            f"{len(locations)} corrected name(s) separated by ';'"
        )
    if proposal["status"] == "proposed":
        db.execute(
            "UPDATE proposal SET status=?, reviewed_at=? WHERE id=?",
            (status or "rejected", reviewed_at, proposal["id"]),
        )
    if status:
        return status
    corrected = db.execute(
        "INSERT INTO proposal(row_id,input_sha256,model,created_at,status,reviewed_at) "
        "VALUES (?,?,'human',?,'accepted',?)",
        (proposal["row_id"], proposal["input_sha256"], reviewed_at, reviewed_at),
    ).lastrowid
    _insert_locations(
        db,
        corrected,
        [
            (
                location["role"],
                name,
                kind or location["kind"],
                location["evidence_field"],
                location["evidence_quote"],
                # The candidate backed the original spelling only.
                location["candidate"] if name == location["name"] else None,
            )
            for location, name in zip(locations, names)
        ],
    )
    return "corrected"


def decide_proposal(root: Path, proposal_id: int, decision: str, kind: str | None = None) -> str:
    """Store one decision from the UI review tab; see `_decide`.

    Args:
        root: Data repository root.
        proposal_id: The proposal decided on.
        decision: `accept`, `reject` or corrected names separated by `;`.
        kind: Location kind of a correction; the original kind if not given.

    Returns:
        `accepted`, `rejected` or `corrected`.

    Raises:
        ValueError: For an unknown proposal, a verdict on a reviewed one or an invalid
            decision.
    """
    with connect(root / "nap_tool.sqlite") as db:
        return _decide(db, proposal_id, decision.strip(), now(), kind)


def import_review(root: Path, rows: Iterable[dict[str, str]]) -> dict[str, int]:
    """Store the decisions of a review CSV; any invalid row stores nothing (ADR-0008).

    A decision is `accept`, `reject` or a corrected name (names separated by `;` in
    location order for a proposal with several locations). A correction rejects the
    proposal and stores an accepted copy with the corrected names and `model = human`.
    Blank decisions are skipped.

    Args:
        root: Data repository root.
        rows: Review CSV rows with `proposal_id` and `decision`.

    Returns:
        The number of accepted, rejected and corrected proposals.

    Raises:
        ValueError: For a missing column, an unknown or already reviewed proposal id or an
            invalid decision.
    """
    counts = dict(accepted=0, rejected=0, corrected=0)
    reviewed_at = now()
    with connect(root / "nap_tool.sqlite") as db:
        for line, row in enumerate(rows, 2):
            if not {"proposal_id", "decision"} <= row.keys():
                raise ValueError("The CSV needs the columns proposal_id and decision")
            decision = (row["decision"] or "").strip()
            if not decision:
                continue
            proposal_id = (row["proposal_id"] or "").strip()
            status = db.execute("SELECT status FROM proposal WHERE id=?", (proposal_id,)).fetchone()
            try:
                if status and status["status"] != "proposed":
                    raise ValueError(f"proposal {proposal_id} is already reviewed")
                counts[_decide(db, proposal_id, decision, reviewed_at)] += 1
            except ValueError as error:
                raise ValueError(f"Line {line}: {error}") from error
    return counts


def proposal_rows(
    root: Path,
    scheme_id: int,
    set_id: int,
    *,
    dso: str | None = None,
    limit: int | None = None,
) -> list[dict[str, str]]:
    """Select the measures of the current classification that need location help.

    Selects measures with location quality none or medium, skipping generic-name records
    with an empty description and records with a proposal of any status for their
    current `input_sha256`. Source text and hash come from the harmonized table, as in
    `propose add`, so an output made stale by new proposals still selects correctly.

    Args:
        root: Data repository root.
        scheme_id: Harmonization scheme.
        set_id: Grid-measure set.
        dso: Only records of this DSO MaStR number.
        limit: At most this many records, in classification output order.

    Returns:
        One reading package per selected measure.

    Raises:
        ValueError: If the set and scheme have no classification output.
    """
    if not _pointer(root / "classified" / f"set_{set_id}", scheme_id).is_file():
        raise ValueError(
            f"No classification output for set {set_id} and scheme {scheme_id}; run classify first"
        )
    state = inputs(root, scheme_id, set_id=set_id, with_compact_sheets=False)
    rows, _, mapping = load_rows(state)
    records = {row_id(record): record for record in with_field_keys(rows, mapping)}
    directory, _ = saved_output(root, scheme_id, set_id=set_id)
    with (directory / "classified.csv").open(encoding="utf-8", newline="") as stream:
        classified = list(csv.DictReader(stream))
    with database(root) as connection:
        proposed = {
            tuple(row) for row in connection.execute("SELECT row_id, input_sha256 FROM proposal")
        }
    generic = {comparison(name) for name in state["config"].locations["generic_names"]}
    packages = []
    for row in classified:
        # ponytail: a record gone from the harmonized table waits for the next classify
        record = records.get(row["row_id"])
        if (
            record is None
            or (dso is not None and row["dso_mastr_nr"] != dso)
            or row["inferred_record_type"] != "measure"
            or row["inferred_quality_location"] not in ("none", "medium")
            or (
                comparison(record.get("measure_name", "")) in generic
                and not record.get("measure_description", "").strip()
            )
            or (row["row_id"], input_sha256(record)) in proposed
        ):
            continue
        packages.append(
            {
                "row_id": row["row_id"],
                "dso_mastr_nr": row["dso_mastr_nr"],
                "asset_class": row["inferred_asset_class"],
                "grid_level": row["inferred_grid_level"],
                **{field: record.get(field, "") for field in SOURCE_FIELDS},
                "location_start": row["inferred_location_start"],
                "location_start_kind": row["inferred_location_start_kind"],
                "location_end": row["inferred_location_end"],
                "location_end_kind": row["inferred_location_end_kind"],
                "location_via": row["inferred_location_via"],
            }
        )
        if len(packages) == limit:
            break
    return packages


def classified_outputs(root: Path) -> list[dict[str, object]]:
    """List every set and scheme that has a classification output.

    Args:
        root: Data repository root.

    Returns:
        Set id and name with scheme id and name, by set and scheme id.
    """
    with database(root) as connection:
        pairs = connection.execute(
            "SELECT s.id AS set_id, s.name AS set_name, c.id AS scheme_id, "
            "c.name AS scheme_name FROM harmonize_set s, harmonize_scheme c "
            "ORDER BY s.id, c.id"
        ).fetchall()
    return [
        dict(pair)
        for pair in pairs
        if _pointer(root / "classified" / f"set_{pair['set_id']}", pair["scheme_id"]).is_file()
    ]
