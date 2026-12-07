# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""The gazetteer: place, station and plant names per DSO (ADR-0007).

`gazetteer setup` downloads the sources and builds the gazetteer; `gazetteer match`
fuzzy-matches names against the entries of one DSO and resolves its accepted station
codes, read from the `station_code` table of `$NAP_DATA_DIR/nap_tool.sqlite` (ADR-0010).
"""

import argparse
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


def accepted_codes(dso: str) -> dict[str, str]:
    """Read the accepted station codes of one DSO from nap_tool's database (ADR-0010).

    Args:
        dso: DSO MaStR number.

    Returns:
        Station name by code.

    Raises:
        SystemExit: If the database or its station_code table is missing.
    """
    path = data_dir() / "nap_tool.sqlite"
    if not path.is_file():
        raise SystemExit(f"error: {path} not found; check NAP_DATA_DIR")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        try:
            rows = connection.execute(
                "SELECT code, name FROM station_code WHERE dso_mastr_nr=? AND status='accepted'",
                (dso,),
            ).fetchall()
        except sqlite3.OperationalError as error:
            if "no such table" not in str(error):
                message = f"error: cannot read station codes from {path}: {error}"
                raise SystemExit(message) from error
            raise SystemExit(
                f"error: {path} has no station codes ({error}); run `nap-tool upgrade`"
            ) from error
    return dict(rows)


def resolve_code(
    entries: list[tuple[dict, set[str]]], codes: dict[str, str], query: str
) -> dict | None:
    """Resolve a query that is an accepted station code of the DSO.

    Codes match exactly, case included, so a code such as WEST never swallows "West".

    Args:
        entries: Entries from `load_entries`.
        codes: Accepted codes of the DSO and their station names.
        query: Queried name.

    Returns:
        The code and name with every entry of that name (any source), or with the name
        alone if the gazetteer has none; None if the query is no accepted code.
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
    args = parser.parse_args(argv)
    if args.command == "setup":
        setup(args.refresh)
        return
    path = gazetteer_path()
    if not path.is_file():
        raise SystemExit(
            f"error: gazetteer not found at {path}; build it with `gazetteer setup` "
            "and check NAP_DATA_DIR"
        )
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        check_dso(connection, args.dso)
        entries = load_entries(connection, args.dso)
    codes = accepted_codes(args.dso)
    for query in args.names:
        result = resolve_code(entries, codes, query) or {
            "candidates": match(entries, query, args.n)
        }
        print(json.dumps({"q": query, **result}, ensure_ascii=False))
