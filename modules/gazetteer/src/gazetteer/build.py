# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Build `gazetteer.sqlite` from the source files in the gazetteer folder (ADR-0007).

Every place, station and plant is located in its VG250 municipality. A municipality
belongs to each DSO whose BNetzA area overlaps it, so an entry reaches a DSO through its
municipality: the BNetzA areas cover their municipalities only in part, and recall
matters more than precision for name candidates. DSOs are keyed by MaStR number through
the BNetzA Betriebsnummer.
"""

import csv
import io
import json
import re
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path

import numpy as np
import shapely
from pyproj import Transformer

from .download import FILES

CRS = 25832  # VG250 and GN250
GN250_MEMBER = "gn250/GN250.csv"
GN250_CLASSES = {"AX_Gemeinde", "AX_Ortslage"}
OSM_KINDS = {"substation": "station", "plant": "plant"}
ALT_NAME_KEYS = ["alt_name", "old_name", "short_name"]
# ponytail: a DSO area must cover this share of a municipality, so that slivers along a
# shared border (the sources are digitized differently) do not pull in the neighbours.
MIN_OVERLAP = 0.01

SCHEMA = """
CREATE TABLE source (name TEXT PRIMARY KEY, snapshot_date TEXT NOT NULL);
CREATE TABLE dso (mastr_nr TEXT PRIMARY KEY, bnr TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE municipality (ags TEXT PRIMARY KEY, name TEXT NOT NULL, district TEXT);
CREATE TABLE municipality_dso (
    ags TEXT NOT NULL REFERENCES municipality (ags),
    mastr_nr TEXT NOT NULL REFERENCES dso (mastr_nr),
    PRIMARY KEY (mastr_nr, ags)
);
CREATE TABLE entry (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('place', 'station', 'plant')),
    source TEXT NOT NULL CHECK (source IN ('gn250', 'osm')),
    name TEXT NOT NULL,
    alt_names TEXT NOT NULL,
    ref TEXT NOT NULL,
    ags TEXT NOT NULL REFERENCES municipality (ags),
    place_type TEXT,
    operator TEXT,
    voltage TEXT
);
CREATE INDEX entry_ags ON entry (ags);
"""


def dso_areas_file(folder: Path) -> tuple[Path, str]:
    """Return the one BNetzA DSO area file placed in the folder by hand.

    Args:
        folder: The gazetteer folder.

    Returns:
        The file and its snapshot date, taken from the name (`dso_areas_*_YYYY-MM-DD.gpkg`).

    Raises:
        SystemExit: Unless there is exactly one `dso_areas_*.gpkg` with a date in its name.
    """
    found = sorted(folder.glob("dso_areas_*.gpkg"))
    if len(found) != 1:
        raise SystemExit(
            f"error: expected exactly one dso_areas_*.gpkg in {folder}, found {len(found)}"
        )
    date = re.search(r"\d{4}-\d{2}-\d{2}", found[0].name)
    if not date:
        raise SystemExit(f"error: {found[0].name} has no snapshot date (YYYY-MM-DD) in its name")
    return found[0], date.group(0)


def geometry(blob: bytes) -> shapely.Geometry:
    """Decode a GeoPackage geometry: skip the header and its envelope, then read WKB.

    Args:
        blob: GeoPackage geometry blob.

    Returns:
        The geometry.
    """
    envelope = (0, 32, 48, 48, 64)[(blob[3] >> 1) & 0b111]
    return shapely.from_wkb(blob[8 + envelope :])


def read_layer(path: Path, table: str, columns: str, where: str = "") -> list[tuple]:
    """Read rows of a GeoPackage layer.

    Args:
        path: GeoPackage file.
        table: Layer table; its geometry column is `geom`.
        columns: SQL list of the other columns to read.
        where: Optional SQL WHERE clause.

    Returns:
        (geometry, *columns) per row.
    """
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        rows = connection.execute(f'SELECT geom, {columns} FROM "{table}" {where}').fetchall()
    return [(geometry(blob), *rest) for blob, *rest in rows]


def reproject(geometries: list[shapely.Geometry], source_crs: int) -> np.ndarray:
    """Reproject geometries to EPSG:25832 and repair invalid ones.

    Args:
        geometries: Geometries in the source CRS.
        source_crs: EPSG code of the source CRS.

    Returns:
        Valid geometries in EPSG:25832.
    """
    transformer = Transformer.from_crs(source_crs, CRS, always_xy=True)
    # Sources ship invalid polygons; an intersection with them can abort the build.
    return shapely.make_valid(
        shapely.transform(
            np.asarray(geometries, dtype=object),
            lambda xy: np.column_stack(transformer.transform(*xy.T)),
        )
    )


def dso_areas(path: Path, mastr: dict[str, tuple[str, str]]) -> tuple[list[tuple], list]:
    """DSO areas with a MaStR number, in EPSG:25832.

    Args:
        path: BNetzA DSO area GeoPackage.
        mastr: MaStR number and name per Betriebsnummer.

    Returns:
        (mastr_nr, bnr, name) per kept area and the area geometries.
    """
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        [(table,)] = connection.execute(
            "SELECT table_name FROM gpkg_contents WHERE data_type = 'features'"
        ).fetchall()
    rows = [row for row in read_layer(path, table, "bnr") if str(row[1]) in mastr]
    dsos = [(mastr[str(bnr)][0], str(bnr), mastr[str(bnr)][1]) for _, bnr in rows]
    return dsos, reproject([row[0] for row in rows], 3035)


def gn250_entries(path: Path) -> list[dict]:
    """GN250 municipalities and settlements.

    Args:
        path: The downloaded GN250 ZIP.

    Returns:
        Entry fields with an EPSG:25832 `point`.
    """
    with zipfile.ZipFile(path) as archive, archive.open(GN250_MEMBER) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"), delimiter=";")
        return [
            {
                "kind": "place",
                "source": "gn250",
                "name": row["NAME"],
                "alt_names": [row["NAME2"]] if row["NAME2"] else [],
                "ref": row["NNID"],
                "place_type": row["OBA"],
                "point": shapely.Point(float(row["RECHTS"]), float(row["HOCH"])),
            }
            for row in reader
            if row["OBA"] in GN250_CLASSES and row["NAME"]
        ]


def osm_entries(path: Path) -> list[dict]:
    """OSM places, substations and plants.

    Args:
        path: The Overpass answer.

    Returns:
        Entry fields with an EPSG:25832 `point`.
    """
    elements = json.loads(path.read_text(encoding="utf-8"))["elements"]
    entries = []
    for element in elements:
        tags = element["tags"]
        position = element.get("center", element)
        kind = OSM_KINDS.get(tags.get("power"), "place")
        entries.append(
            {
                "kind": kind,
                "source": "osm",
                "name": tags["name"],
                "alt_names": [
                    name.strip()
                    for key in ALT_NAME_KEYS
                    for name in tags.get(key, "").split(";")
                    if name.strip()
                ],
                "ref": f"{element['type']}/{element['id']}",
                "place_type": tags.get("place") if kind == "place" else None,
                "operator": tags.get("operator"),
                "voltage": tags.get("voltage"),
                "point": shapely.Point(position["lon"], position["lat"]),
            }
        )
    points = reproject([entry["point"] for entry in entries], 4326)
    for entry, point in zip(entries, points):
        entry["point"] = point
    return entries


def build(folder: Path, target: Path) -> dict[str, int]:
    """Write the gazetteer, replacing any previous file.

    Args:
        folder: Gazetteer folder with the downloaded sources and the DSO area file.
        target: Gazetteer file to write.

    Returns:
        Counts of DSOs, municipalities with a DSO, and entries.
    """
    area_file, area_date = dso_areas_file(folder)
    dates = json.loads((folder / "sources.json").read_text(encoding="utf-8"))
    dates["dso_areas"] = area_date

    with (folder / FILES["mastr"]).open(encoding="utf-8", newline="") as source:
        mastr = {row["bnr"]: (row["mastr_nr"], row["name"]) for row in csv.DictReader(source)}
    dsos, areas = dso_areas(area_file, mastr)

    vg250 = folder / FILES["vg250"]
    districts = {
        ags: name for _, ags, name in read_layer(vg250, "vg250_krs", "AGS, GEN", "WHERE GF = 4")
    }
    municipalities = read_layer(vg250, "vg250_gem", "AGS, GEN", "WHERE GF = 4")
    tree = shapely.STRtree(shapely.make_valid([row[0] for row in municipalities]))

    area_index, municipality_index = tree.query(areas, predicate="intersects")
    overlaps = shapely.area(
        shapely.intersection(areas[area_index], tree.geometries[municipality_index])
    ) / shapely.area(tree.geometries[municipality_index])
    municipality_dso = {
        (municipalities[municipality][1], dsos[area][0])
        for area, municipality, overlap in zip(area_index, municipality_index, overlaps)
        if overlap >= MIN_OVERLAP
    }

    entries = gn250_entries(folder / FILES["gn250"]) + osm_entries(folder / FILES["osm"])
    entry_index, municipality_index = tree.query(
        [entry["point"] for entry in entries], predicate="intersects"
    )
    ags = {}
    for entry, municipality in zip(entry_index, municipality_index):
        ags.setdefault(int(entry), municipalities[municipality][1])

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{target.name}.partial")
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(partial)) as connection, connection:
        connection.executescript(SCHEMA)
        connection.executemany("INSERT INTO source VALUES (?, ?)", dates.items())
        connection.executemany("INSERT OR IGNORE INTO dso VALUES (?, ?, ?)", dsos)
        connection.executemany(
            "INSERT INTO municipality VALUES (?, ?, ?)",
            [(code, name, districts.get(code[:5])) for _, code, name in municipalities],
        )
        connection.executemany(
            "INSERT INTO municipality_dso VALUES (?, ?)", sorted(municipality_dso)
        )
        connection.executemany(
            "INSERT INTO entry (kind, source, name, alt_names, ref, ags, place_type, operator,"
            " voltage) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    entry["kind"],
                    entry["source"],
                    entry["name"],
                    json.dumps(entry["alt_names"], ensure_ascii=False),
                    entry["ref"],
                    ags[index],
                    entry.get("place_type"),
                    entry.get("operator"),
                    entry.get("voltage"),
                )
                for index, entry in enumerate(entries)
                if index in ags
            ],
        )
    partial.replace(target)
    return {
        "dsos": len({dso[0] for dso in dsos}),
        "municipalities": len({pair[0] for pair in municipality_dso}),
        "entries": len(ags),
    }
