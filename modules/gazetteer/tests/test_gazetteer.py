# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""End to end: `gazetteer setup` on local source files (no network), then `gazetteer match`."""

import io
import json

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


def write_codes(data_dir, *rows: str) -> None:
    (data_dir / "station_codes.csv").write_text(
        "dso_mastr_nr,code,name,evidence,confirmed\n" + "".join(f"{row}\n" for row in rows),
        encoding="utf-8",
    )


def test_a_confirmed_station_code_returns_every_entry_of_its_name(built, capsys):
    write_codes(
        built,
        f"{DSO_1},HOFE,Hochfeld,NAP p. 3,yes",
        f"{DSO_1},ALBB,Albbruck,inferred,",
        f"{DSO_2},HOFE,Fernau,NAP p. 9,yes",
    )
    hofe, albb = match(capsys, "--dso", DSO_1, "HOFE", "ALBB")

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
    # An unconfirmed code is not resolved.
    assert "station_code" not in albb


def test_a_station_code_without_gazetteer_entry_returns_its_name(built, capsys):
    write_codes(built, f"{DSO_1},KROL,Krohnstieg,inferred,yes")
    [krol] = match(capsys, "--dso", DSO_1, "KROL")

    assert krol["candidates"] == [
        {"name": "Krohnstieg", "kind": "station", "source": "station_code", "score": 100}
    ]


def test_station_codes_are_case_sensitive(built, capsys):
    """A code such as WEST must not swallow the qualifier "West"."""
    write_codes(built, f"{DSO_1},HOFE,Hochfeld,NAP p. 3,yes")
    [result] = match(capsys, "--dso", DSO_1, "hofe")

    assert "station_code" not in result


@pytest.mark.parametrize(
    "rows,message",
    [
        (
            (f"{DSO_1},HOFE,Hochfeld,,yes", f"{DSO_1},HOFE,Hofen,,"),
            "line 3: duplicate code HOFE for DSO",
        ),
        ((f"{DSO_1},HOFE,Hochfeld,,ja",), "line 2: confirmed must be yes or empty"),
        ((f"{DSO_1},,Hochfeld,,yes",), "line 2: dso_mastr_nr, code and name are required"),
        ((f"{DSO_1},HOFE,Hochfeld,,yes,",), "line 2: more values than columns"),
    ],
)
def test_codes_check_names_the_first_invalid_line(built, rows, message):
    write_codes(built, *rows)
    with pytest.raises(SystemExit) as error:
        gazetteer.main(["codes", "check"])

    assert message in str(error.value)


def test_codes_check_counts_confirmed_codes_per_dso(built, capsys):
    write_codes(
        built,
        f"{DSO_1},HOFE,Hochfeld,NAP p. 3,yes",
        f"{DSO_1},ALBB,Albbruck,inferred,",
        f"{DSO_2},HOFE,Fernau,NAP p. 9,yes",
    )
    gazetteer.main(["codes", "check"])

    assert capsys.readouterr().out.splitlines() == [
        f"{DSO_1}: 1 of 2 codes confirmed",
        f"{DSO_2}: 1 of 1 codes confirmed",
    ]


def test_match_without_station_code_list_works_as_before(built, capsys):
    [result] = match(capsys, "--dso", DSO_1, "-n", "1", "HOFE")

    assert "station_code" not in result
