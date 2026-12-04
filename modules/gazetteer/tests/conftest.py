# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Tiny source files, laid out as `gazetteer setup` leaves them after its downloads.

Three municipalities side by side (EPSG:25832, 10 km squares): A (08000001), B (08000002)
and C (08000003), all in district "Kreis Eins". DSO 1 (bnr 10000001) has a small area
inside A, DSO 2 (bnr 10000002) one inside C, each covering 4 % of it. Every entry lies
in A or C but outside the DSO areas themselves, so it reaches its DSO only through its
municipality.
"""

import io
import json
import sqlite3
import struct
import zipfile
from contextlib import closing

import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import box

DSO_1 = "SNB900000000001"
DSO_2 = "SNB900000000002"
X0, Y0 = 500_000, 5_500_000
MUNICIPALITIES = {
    "08000001": ("Gemeinde A", box(X0, Y0, X0 + 10_000, Y0 + 10_000)),
    "08000002": ("Gemeinde B", box(X0 + 10_000, Y0, X0 + 20_000, Y0 + 10_000)),
    "08000003": ("Gemeinde C", box(X0 + 20_000, Y0, X0 + 30_000, Y0 + 10_000)),
}
DSO_AREAS = [
    (10000001, "Netze Eins", box(X0 + 1_000, Y0 + 1_000, X0 + 3_000, Y0 + 3_000)),
    (10000002, "Netze Zwei", box(X0 + 21_000, Y0 + 1_000, X0 + 23_000, Y0 + 3_000)),
    (10000099, "Netze ohne MaStR", box(X0 + 11_000, Y0 + 1_000, X0 + 13_000, Y0 + 3_000)),
]
TO_WGS84 = Transformer.from_crs(25832, 4326, always_xy=True)
TO_LAEA = Transformer.from_crs(25832, 3035, always_xy=True)


def gpkg_blob(geometry, srs_id: int) -> bytes:
    """GeoPackage geometry: header without envelope, then WKB."""
    return b"GP\x00\x01" + struct.pack("<i", srs_id) + shapely.to_wkb(geometry)


def write_layer(path, table: str, columns: str, rows: list[tuple], srs_id: int) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS gpkg_contents (table_name TEXT, data_type TEXT)"
        )
        connection.execute("INSERT INTO gpkg_contents VALUES (?, 'features')", (table,))
        connection.execute(f"CREATE TABLE {table} (fid INTEGER PRIMARY KEY, geom BLOB, {columns})")
        placeholders = ", ".join("?" * (len(rows[0]))) if rows else ""
        connection.executemany(
            f"INSERT INTO {table} VALUES (NULL, {placeholders})",
            [(gpkg_blob(row[0], srs_id), *row[1:]) for row in rows],
        )


def lat_lon(x: float, y: float) -> dict:
    lon, lat = TO_WGS84.transform(x, y)
    return {"lat": lat, "lon": lon}


OSM_ELEMENTS = [
    {
        "type": "way",
        "id": 11,
        "center": lat_lon(X0 + 5_000, Y0 + 5_000),
        "tags": {
            "power": "substation",
            "name": "Umspannwerk Hochfeld",
            "alt_name": "Hochfeld Süd;Hochfeld 1",
            "operator": "Netze Eins",
            "voltage": "110000;20000",
        },
    },
    {
        "type": "relation",
        "id": 12,
        "center": lat_lon(X0 + 6_000, Y0 + 6_000),
        "tags": {"power": "plant", "name": "Windpark Dogern", "operator": "Wind AG"},
    },
    {
        "type": "node",
        "id": 13,
        **lat_lon(X0 + 25_000, Y0 + 5_000),
        "tags": {"place": "hamlet", "name": "Fernau"},
    },
    # Outside every municipality (offshore): dropped.
    {
        "type": "node",
        "id": 14,
        **lat_lon(X0 - 50_000, Y0),
        "tags": {"place": "hamlet", "name": "Fernau"},
    },
]
GN250_ROWS = [
    ("DEBKGGND00000001", "AX_Ortslage", "Albbruck", "", X0 + 4_000, Y0 + 4_000),
    ("DEBKGGND00000002", "AX_Gemeinde", "Waren (Müritz)", "", X0 + 7_000, Y0 + 3_000),
    ("DEBKGGND00000003", "AX_Ortslage", "Großweiler", "Wjelka Wjas", X0 + 4_000, Y0 + 8_000),
    ("DEBKGGND00000004", "AX_Gewaesser", "Albbruck", "", X0 + 4_000, Y0 + 4_000),
]


STATION_CODE_TABLE = (
    "CREATE TABLE station_code (id INTEGER PRIMARY KEY, dso_mastr_nr TEXT NOT NULL, "
    "code TEXT NOT NULL, name TEXT NOT NULL, evidence TEXT NOT NULL, "
    "status TEXT NOT NULL DEFAULT 'proposed', created_at TEXT NOT NULL, reviewed_at TEXT)"
)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A temporary NAP_DATA_DIR whose gazetteer folder holds every source file."""
    root = tmp_path / "nap_data"
    folder = root / "gazetteer"
    folder.mkdir(parents=True)
    monkeypatch.setenv("NAP_DATA_DIR", str(root))
    # The station codes live in nap_tool's database (ADR-0010); a copy of its table.
    with closing(sqlite3.connect(root / "nap_tool.sqlite")) as connection:
        connection.execute(STATION_CODE_TABLE)
        connection.commit()

    write_layer(
        folder / "dso_areas_bnetza_2026-11-04.gpkg",
        "dso_areas_bnetza",
        "bnr INTEGER, name TEXT",
        [
            (shapely.transform(area, TO_LAEA.transform, interleaved=False), bnr, name)
            for bnr, name, area in DSO_AREAS
        ],
        3035,
    )
    vg250 = folder / "vg250.gpkg"
    write_layer(
        vg250,
        "vg250_gem",
        "AGS TEXT, GEN TEXT, GF INTEGER",
        [(geometry, ags, name, 4) for ags, (name, geometry) in MUNICIPALITIES.items()],
        25832,
    )
    write_layer(
        vg250,
        "vg250_krs",
        "AGS TEXT, GEN TEXT, GF INTEGER",
        [(box(X0, Y0, X0 + 30_000, Y0 + 10_000), "08000", "Kreis Eins", 4)],
        25832,
    )
    csv_text = "﻿NNID;OBA;NAME;NAME2;RECHTS;HOCH\n" + "".join(
        ";".join(map(str, row)) + "\n" for row in GN250_ROWS
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("gn250/GN250.csv", csv_text.encode("utf-8"))
    (folder / "gn250.csv.zip").write_bytes(buffer.getvalue())
    (folder / "osm.json").write_text(
        json.dumps(
            {"osm3s": {"timestamp_osm_base": "2026-12-01T10:00:00Z"}, "elements": OSM_ELEMENTS}
        ),
        encoding="utf-8",
    )
    (folder / "mastr_dso.csv").write_text(
        f"mastr_nr,bnr,name\n{DSO_1},10000001,Netze Eins\n{DSO_2},10000002,Netze Zwei\n",
        encoding="utf-8",
    )
    (folder / "sources.json").write_text(
        json.dumps(
            {
                "gn250": "14.04.2026",
                "vg250": "01.01.2026",
                "osm": "2026-12-01T10:00:00Z",
                "mastr": "20261203",
            }
        ),
        encoding="utf-8",
    )
    return root
