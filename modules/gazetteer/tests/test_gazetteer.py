# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""End to end: `gazetteer setup` on local source files (no network), then `gazetteer match`."""

import io
import json
import sqlite3
from contextlib import closing

import pytest
from conftest import DSO_1, DSO_2

import gazetteer
from gazetteer import download


def match(capsys, *arguments: str) -> list[dict]:
    """Run `gazetteer match` and return its JSON lines."""
    gazetteer.main(["match", *arguments])
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def names(result: dict) -> list[str]:
    return [candidate["name"] for candidate in result["candidates"]]


@pytest.fixture
def built(data_dir, capsys):
    gazetteer.main(["setup"])
    capsys.readouterr()
    return data_dir


def test_candidates_come_from_the_dso_municipalities_with_kind_source_and_context(built, capsys):
    [albbruck] = match(capsys, "--dso", DSO_1, "-n", "1", "Albbruck")
    [fernau_1] = match(capsys, "--dso", DSO_1, "Fernau")
    [fernau_2] = match(capsys, "--dso", DSO_2, "-n", "1", "Fernau")

    assert albbruck["candidates"] == [
        {
            "name": "Albbruck",
            "kind": "place",
            "source": "gn250",
            "score": 100,
            "ref": "DEBKGGND00000001",
            "municipality": "Gemeinde A",
            "district": "Kreis Eins",
            "place_type": "AX_Ortslage",
        }
    ]
    assert "Fernau" not in names(fernau_1)
    assert fernau_2["candidates"] == [
        {
            "name": "Fernau",
            "kind": "place",
            "source": "osm",
            "score": 100,
            "ref": "node/13",
            "municipality": "Gemeinde C",
            "district": "Kreis Eins",
            "place_type": "hamlet",
        }
    ]


@pytest.mark.parametrize(
    "query,expected,kind",
    [
        ("UW Hochfeld", "Umspannwerk Hochfeld", "station"),
        ("Hochfeld Süd", "Umspannwerk Hochfeld", "station"),
        ("Dogern", "Windpark Dogern", "plant"),
        ("Waren", "Waren (Müritz)", "place"),
        ("GROSSWEILER", "Großweiler", "place"),
        ("Wjelka Wjas", "Großweiler", "place"),
    ],
)
def test_normalization_and_alternative_names(built, capsys, query, expected, kind):
    [result] = match(capsys, "--dso", DSO_1, query)

    assert result["candidates"][0]["name"] == expected
    assert result["candidates"][0]["kind"] == kind
    assert result["candidates"][0]["score"] == 100


def test_unknown_dso_is_an_error(built, capsys):
    with pytest.raises(SystemExit) as error:
        gazetteer.main(["match", "--dso", "SNB999999999999", "Albbruck"])

    assert "SNB999999999999" in str(error.value)


def test_missing_gazetteer_names_the_setup_command(data_dir):
    with pytest.raises(SystemExit) as error:
        gazetteer.main(["match", "--dso", DSO_1, "Albbruck"])

    assert "gazetteer setup" in str(error.value)


def test_mastr_operators_read_utf16_and_keep_only_operators_with_bnr():
    xml = (
        "<Marktakteure>"
        "<Marktakteur><MastrNummer>SNB900000000001</MastrNummer><Firmenname>Netze Eins"
        "</Firmenname><BundesnetzagenturBetriebsnummer>10000001"
        "</BundesnetzagenturBetriebsnummer></Marktakteur>"
        "<Marktakteur><MastrNummer>SNB900000000003</MastrNummer>"
        "<BundesnetzagenturBetriebsnummer></BundesnetzagenturBetriebsnummer></Marktakteur>"
        "<Marktakteur><MastrNummer>ABR900000000004</MastrNummer>"
        "<BundesnetzagenturBetriebsnummer>10000004</BundesnetzagenturBetriebsnummer>"
        "</Marktakteur></Marktakteure>"
    )
    rows = download.mastr_operators(io.BytesIO(xml.encode("utf-16")))

    assert rows == [("SNB900000000001", "10000001", "Netze Eins")]


def write_codes(data_dir, *rows: tuple[str, str, str, str]) -> None:
    """Store (DSO, code, name, status) rows in nap_tool's station_code table."""
    with closing(sqlite3.connect(data_dir / "nap_tool.sqlite")) as connection:
        connection.executemany(
            "INSERT INTO station_code(dso_mastr_nr,code,name,evidence,status,created_at) "
            "VALUES (?,?,?,'NAP',?,'2026-12-04')",
            rows,
        )
        connection.commit()


def test_an_accepted_station_code_returns_every_entry_of_its_name(built, capsys):
    write_codes(
        built,
        (DSO_1, "HOFE", "Hochfeld", "accepted"),
        (DSO_1, "ALBB", "Albbruck", "proposed"),
        (DSO_1, "KROL", "Krohnstieg", "rejected"),
        (DSO_2, "HOFE", "Fernau", "accepted"),
    )
    hofe, albb, krol = match(capsys, "--dso", DSO_1, "HOFE", "ALBB", "KROL")

    assert hofe["station_code"] == {"code": "HOFE", "name": "Hochfeld"}
    assert hofe["candidates"] == [
        {
            "name": "Umspannwerk Hochfeld",
            "kind": "station",
            "source": "osm",
            "score": 100,
            "ref": "way/11",
            "municipality": "Gemeinde A",
            "district": "Kreis Eins",
            "operator": "Netze Eins",
            "voltage": "110000;20000",
        }
    ]
    # Proposed and rejected codes are not resolved.
    assert "station_code" not in albb
    assert "station_code" not in krol


def test_a_station_code_without_gazetteer_entry_returns_its_name(built, capsys):
    write_codes(built, (DSO_1, "KROL", "Krohnstieg", "accepted"))
    [krol] = match(capsys, "--dso", DSO_1, "KROL")

    assert krol["candidates"] == [
        {"name": "Krohnstieg", "kind": "station", "source": "station_code", "score": 100}
    ]


def test_station_codes_are_case_sensitive(built, capsys):
    """A code such as WEST must not swallow the qualifier "West"."""
    write_codes(built, (DSO_1, "HOFE", "Hochfeld", "accepted"))
    [result] = match(capsys, "--dso", DSO_1, "hofe")

    assert "station_code" not in result


def test_match_without_station_codes_works_as_before(built, capsys):
    [result] = match(capsys, "--dso", DSO_1, "-n", "1", "HOFE")

    assert "station_code" not in result


def test_missing_station_code_table_names_the_upgrade_command(built):
    with closing(sqlite3.connect(built / "nap_tool.sqlite")) as connection:
        connection.execute("DROP TABLE station_code")
    with pytest.raises(SystemExit) as error:
        gazetteer.main(["match", "--dso", DSO_1, "HOFE"])

    assert "nap-tool upgrade" in str(error.value)
