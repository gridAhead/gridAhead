# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""The gazetteer: place, station and plant names per DSO (ADR-0007).

`gazetteer setup` downloads the sources and builds the gazetteer; `gazetteer match`
fuzzy-matches names against the entries of one DSO and resolves its confirmed station
codes from the hand-kept `$NAP_DATA_DIR/station_codes.csv`; `gazetteer codes check`
validates that list.
"""

import argparse
import csv
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from rapidfuzz import fuzz

# Leading words that only say "this is a station" or "this is a plant", with any separator.
TYPE_PREFIX = re.compile(
    r"^(?:uw|umspannwerk|umspannstation|umspannanlage|ons|ortsnetzstation|netzstation"
    r"|trafostation|schaltwerk|schaltstation|station"
    r"|kraftwerk|heizkraftwerk|hkw|windpark|solarpark)\b[\s.:-]*"
)
# A trailing qualifier in parentheses, as in "Waren (Müritz)".
QUALIFIER = re.compile(r"\s*\([^)]*\)$")
STATION_CODE_COLUMNS = ["dso_mastr_nr", "code", "name", "evidence", "confirmed"]


def data_dir() -> Path:
    """Return NAP_DATA_DIR.

    Raises:
        SystemExit: If NAP_DATA_DIR is unset.
    """
    value = os.environ.get("NAP_DATA_DIR")
    if not value:
        raise SystemExit("error: NAP_DATA_DIR is required; set it to the nap_data directory")
    return Path(value).expanduser().resolve()


def gazetteer_path() -> Path:
    """Return the gazetteer file, `gazetteer/gazetteer.sqlite` inside NAP_DATA_DIR."""
    return data_dir() / "gazetteer" / "gazetteer.sqlite"


def station_codes_path() -> Path:
    """Return the station code list, hand-kept and tracked in nap_data, unlike the
    local-only gazetteer folder (ADR-0007)."""
    return data_dir() / "station_codes.csv"


def normalize(name: str) -> str:
    """Casefold (which maps ß to ss), collapse whitespace, strip type prefixes and qualifiers.

    Args:
        name: A queried or stored name.

    Returns:
        The comparable form; never empty for a non-blank name.
    """
    normalized = QUALIFIER.sub("", " ".join(name.casefold().split())) or name.casefold()
    return TYPE_PREFIX.sub("", normalized) or normalized


def check_dso(connection: sqlite3.Connection, dso: str) -> None:
    """Fail unless the gazetteer has an area for the DSO.

    Args:
        connection: Open gazetteer.
        dso: DSO MaStR number.

    Raises:
        SystemExit: For an unknown DSO MaStR number.
    """
    if not connection.execute("SELECT 1 FROM dso WHERE mastr_nr = ?", (dso,)).fetchone():
        raise SystemExit(f"error: unknown DSO MaStR number {dso}; it has no DSO area")


def load_entries(connection: sqlite3.Connection, dso: str) -> list[tuple[dict, set[str]]]:
    """Load the gazetteer entries in the municipalities of one DSO.

    Args:
        connection: Open gazetteer.
        dso: DSO MaStR number.

    Returns:
        Per entry its candidate fields (without score, empty ones left out) and its
        normalized names.
    """
    rows = connection.execute(
        """
        SELECT entry.name, entry.kind, entry.source, entry.ref, municipality.name,
            municipality.district, entry.place_type, entry.operator, entry.voltage,
            entry.alt_names
        FROM municipality_dso
        JOIN entry ON entry.ags = municipality_dso.ags
        JOIN municipality ON municipality.ags = entry.ags
        WHERE municipality_dso.mastr_nr = ?
        """,
        (dso,),
    )
    keys = ["name", "kind", "source", "ref", "municipality", "district", "place_type"]
    keys += ["operator", "voltage"]
    entries = []
    for *values, alt_names in rows:
        fields = {key: value for key, value in zip(keys, values) if value is not None}
        names = {normalize(each) for each in [fields["name"], *json.loads(alt_names)]}
        entries.append((fields, names))
    return entries


def match(entries: list[tuple[dict, set[str]]], query: str, limit: int) -> list[dict]:
    """Rank the entries for one query by their best-matching name.

    Args:
        entries: Entries from `load_entries`.
        query: Queried name.
        limit: Maximum number of candidates.

    Returns:
        Up to `limit` candidates, best first; entries scoring 0 are left out.
    """
    query = normalize(query)
    candidates = []
    # ponytail: linear scan over one DSO's entries; use rapidfuzz.process.cdist if DSOs get huge.
    for candidate, names in entries:
        score = round(max(fuzz.WRatio(query, name) for name in names), 1)
        if score > 0:
            candidates.append(
                {
                    "name": candidate["name"],
                    "kind": candidate["kind"],
                    "source": candidate["source"],
                    "score": score,
                    **candidate,
                }
            )
    candidates.sort(key=lambda candidate: (-candidate["score"], candidate["name"]))
    return candidates[:limit]


def load_station_codes(path: Path) -> list[dict[str, str]]:
    """Read and validate the station code list.

    Args:
        path: `station_codes.csv` with STATION_CODE_COLUMNS.

    Returns:
        Its rows, confirmed or not.

    Raises:
        SystemExit: Naming the first invalid line: wrong header, a missing value, a
            `confirmed` other than `yes` or empty, or a code listed twice for one DSO.
    """
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != STATION_CODE_COLUMNS:
            raise SystemExit(f"error: {path} needs the columns {','.join(STATION_CODE_COLUMNS)}")
        rows, seen = [], set()
        for line, raw in enumerate(reader, 2):
            if None in raw:
                raise SystemExit(f"error: {path} line {line}: more values than columns")
            row = {key: (value or "").strip() for key, value in raw.items()}
            key = (row["dso_mastr_nr"], row["code"])
            if not all(key) or not row["name"]:
                problem = "dso_mastr_nr, code and name are required"
            elif row["confirmed"] not in ("yes", ""):
                problem = "confirmed must be yes or empty"
            elif key in seen:
                problem = f"duplicate code {row['code']} for DSO {row['dso_mastr_nr']}"
            else:
                seen.add(key)
                rows.append(row)
                continue
            raise SystemExit(f"error: {path} line {line}: {problem}")
    return rows


def resolve_code(
    entries: list[tuple[dict, set[str]]], codes: dict[str, str], query: str
) -> dict | None:
    """Resolve a query that is a confirmed station code of the DSO.

    Codes match exactly, case included, so a code such as WEST never swallows "West".

    Args:
        entries: Entries from `load_entries`.
        codes: Confirmed codes of the DSO and their station names.
        query: Queried name.

    Returns:
        The code and name with every entry of that name (any source), or with the name
        alone if the gazetteer has none; None if the query is no confirmed code.
    """
    code = query.strip()
    if code not in codes:
        return None
    name = codes[code]
    wanted = normalize(name)
    candidates = [{**fields, "score": 100} for fields, names in entries if wanted in names]
    candidates.sort(key=lambda candidate: (candidate["source"], candidate["name"]))
    return {
        "station_code": {"code": code, "name": name},
        "candidates": candidates
        or [{"name": name, "kind": "station", "source": "station_code", "score": 100}],
    }


def positive_int(value: str) -> int:
    """Parse a count of at least 1 for argparse.

    Args:
        value: Command-line value.

    Returns:
        The count.

    Raises:
        argparse.ArgumentTypeError: If the value is not a positive integer.
    """
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer: {value}")
    return int(value)


def setup(refresh: bool) -> None:
    """Download the missing sources and rebuild the gazetteer.

    Args:
        refresh: Download every source again.
    """
    # Imported here, so that `match` does not load the geo packages.
    from . import build, download

    target = gazetteer_path()
    folder = target.parent
    folder.mkdir(parents=True, exist_ok=True)
    build.dso_areas_file(folder)  # fail before downloading hundreds of megabytes
    download.download(folder, refresh)
    counts = build.build(folder, target)
    print(
        f"Wrote {target}: {counts['entries']} entries, {counts['dsos']} DSOs, "
        f"{counts['municipalities']} municipalities with a DSO"
    )


def main(argv: list[str] | None = None) -> None:
    """Run `gazetteer`.

    Args:
        argv: Command-line arguments; defaults to `sys.argv`.

    Raises:
        SystemExit: For a missing gazetteer, an unknown DSO or invalid arguments.
    """
    parser = argparse.ArgumentParser(prog="gazetteer")
    commands = parser.add_subparsers(dest="command", required=True)
    setup_parser = commands.add_parser(
        "setup",
        help="Download the missing sources into $NAP_DATA_DIR/gazetteer and build the gazetteer.",
    )
    setup_parser.add_argument("--refresh", action="store_true", help="download every source again")
    match_parser = commands.add_parser(
        "match", help="Print one JSON line of ranked candidates per queried name."
    )
    match_parser.add_argument("--dso", required=True, help="MaStR number of the DSO")
    match_parser.add_argument(
        "-n", type=positive_int, default=5, help="candidates per name (default: 5)"
    )
    match_parser.add_argument("names", nargs="+", metavar="NAME")
    codes_parser = commands.add_parser("codes", help="Station codes in station_codes.csv.")
    codes_commands = codes_parser.add_subparsers(dest="codes_command", required=True)
    codes_commands.add_parser("check", help="Validate the list and count confirmed codes per DSO.")
    args = parser.parse_args(argv)
    if args.command == "setup":
        setup(args.refresh)
        return
    path = gazetteer_path()
    codes_path = station_codes_path()
    if args.command == "codes":
        if not codes_path.is_file():
            raise SystemExit(f"error: {codes_path} not found")
        totals: dict[str, list[int]] = {}
        for row in load_station_codes(codes_path):
            counts = totals.setdefault(row["dso_mastr_nr"], [0, 0])
            counts[0] += row["confirmed"] == "yes"
            counts[1] += 1
        for dso, (confirmed, total) in sorted(totals.items()):
            print(f"{dso}: {confirmed} of {total} codes confirmed")
        return
    if not path.is_file():
        raise SystemExit(
            f"error: gazetteer not found at {path}; build it with `gazetteer setup` "
            "and check NAP_DATA_DIR"
        )
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        check_dso(connection, args.dso)
        entries = load_entries(connection, args.dso)
    codes = {
        row["code"]: row["name"]
        for row in (load_station_codes(codes_path) if codes_path.is_file() else [])
        if row["dso_mastr_nr"] == args.dso and row["confirmed"] == "yes"
    }
    for query in args.names:
        result = resolve_code(entries, codes, query) or {
            "candidates": match(entries, query, args.n)
        }
        print(json.dumps({"q": query, **result}, ensure_ascii=False))
