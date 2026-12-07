# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Station codes: added from the CLI, reviewed through the UI API (ADR-0010)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from nap_tool.cli import app
from nap_tool.database.schema import connect
from nap_tool.ui.server import create_app

DSO = "SNB948311994307"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty data repository with one DSO."""
    with connect(tmp_path / "nap_tool.sqlite") as connection:
        connection.execute(
            "INSERT INTO dso(id, name, slug, mastr_nr, created_at, updated_at) "
            "VALUES (1, 'Netze BW GmbH', 'netze-bw', ?, '2026-01-01', '2026-01-01')",
            (DSO,),
        )
    monkeypatch.setenv("NAP_DATA_DIR", str(tmp_path))
    return tmp_path


def _add(*lines: dict | str) -> list[dict]:
    text = "\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines)
    result = CliRunner().invoke(app, ["station-codes", "add"], input=text)
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in result.output.splitlines()]


def _code(code: str, name: str, dso: str = DSO) -> dict:
    return {"dso_mastr_nr": dso, "code": code, "name": name, "evidence": f"UW {code}"}


def test_added_codes_are_proposed_and_listed(root: Path) -> None:
    report = _add(_code("KUPZL", "Kupferzell"), _code("SINSH", "Sinsheim"))
    assert [(line["line"], line["code"], line["status"]) for line in report] == [
        (1, "KUPZL", "stored"),
        (2, "SINSH", "stored"),
    ]
    listed = TestClient(create_app(root)).get("/api/station-codes").json()
    assert [(c["code"], c["name"], c["status"], c["dso_name"]) for c in listed] == [
        ("KUPZL", "Kupferzell", "proposed", "Netze BW GmbH"),
        ("SINSH", "Sinsheim", "proposed", "Netze BW GmbH"),
    ]


def test_existing_code_is_skipped_and_malformed_line_invalid(root: Path) -> None:
    _add(_code("KUPZL", "Kupferzell"))
    report = _add(
        _code("KUPZL", "Kupferzeller Wald"), '{"code": "X"}', "", _code("KUPZL", "K", "SNB1")
    )
    assert [(line["line"], line["status"]) for line in report] == [
        (1, "skipped"),
        (2, "invalid"),
        (4, "stored"),
    ]
    assert "dso_mastr_nr" in report[1]["reason"]
    listed = TestClient(create_app(root)).get("/api/station-codes").json()
    assert [(c["dso_mastr_nr"], c["code"], c["name"]) for c in listed] == [
        ("SNB1", "KUPZL", "K"),
        (DSO, "KUPZL", "Kupferzell"),
    ]


def test_codes_are_accepted_rejected_and_renamed(root: Path) -> None:
    _add(_code("ALHIM", "Walheim"), _code("KUPZL", "Kupferzell"))
    client = TestClient(create_app(root))
    ids = {c["code"]: c["id"] for c in client.get("/api/station-codes").json()}
    accepted = client.patch(f"/api/station-codes/{ids['KUPZL']}", json={"status": "accepted"})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted" and accepted.json()["reviewed_at"]
    client.patch(f"/api/station-codes/{ids['ALHIM']}", json={"status": "rejected"})
    renamed = client.patch(
        f"/api/station-codes/{ids['ALHIM']}", json={"name": " Altheim ", "status": "accepted"}
    )
    assert (renamed.json()["name"], renamed.json()["status"]) == ("Altheim", "accepted")
    client.patch(f"/api/station-codes/{ids['KUPZL']}", json={"status": "rejected"})
    statuses = {c["code"]: c["status"] for c in client.get("/api/station-codes").json()}
    assert statuses == {"ALHIM": "accepted", "KUPZL": "rejected"}


@pytest.mark.parametrize(
    ("change", "status_code"),
    [({"status": "maybe"}, 422), ({"name": "  "}, 422), ({}, 422)],
)
def test_invalid_review_is_refused(root: Path, change: dict, status_code: int) -> None:
    _add(_code("KUPZL", "Kupferzell"))
    client = TestClient(create_app(root))
    (code,) = client.get("/api/station-codes").json()
    assert client.patch(f"/api/station-codes/{code['id']}", json=change).status_code == status_code
    assert client.patch("/api/station-codes/999", json={"status": "accepted"}).status_code == 404
