# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Proposal review: `nap-tool classify propose review export/import` and its effect
on `classify run`."""

import csv
import json
from collections import Counter
from pathlib import Path

import pytest
from test_proposals import ALBBRUCK, classified, propose, set_source
from typer.testing import CliRunner

from nap_tool.classifier.rules import LIST_SEPARATOR
from nap_tool.classifier.service import decide_proposal, proposal_overview
from nap_tool.cli import app
from nap_tool.data import sha256_file
from nap_tool.database.schema import connect

VIA = {**ALBBRUCK, "role": "via", "name": "Laufenburg"}
VIAS = [VIA, {**VIA, "name": "Dogern", "candidate": None}]
END = {**ALBBRUCK, "role": "end", "name": "Waldshut-Tiengen", "candidate": None}


@pytest.fixture
def root(repository, monkeypatch) -> Path:
    """The repository whose one record is a line with stage-1 start and end locations."""
    root, _, _ = repository
    monkeypatch.setenv("NAP_DATA_DIR", str(root))
    set_source(
        repository,
        upstream_grid_node="UW Albbruck",
        **{"Maßnahme": "Neubau 110 kV Leitung Albbruck - Waldshut"},
    )
    return root


def export(root: Path) -> list[dict[str, str]]:
    """Run `nap-tool classify propose review export` and read the written CSV."""
    path = root / "review.csv"
    result = CliRunner().invoke(
        app,
        ["classify", "propose", "review", "export", str(path), "--set-id", "1", "--scheme-id", "1"],
    )
    assert result.exit_code == 0, result.output
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_export_lists_each_column_of_a_line_as_its_own_proposal_with_its_quote(root):
    propose({"row_id": "1-2", "locations": [VIA, END]})
    common = {
        "row_id": "1-2",
        "measure_name": "Neubau 110 kV Leitung Albbruck - Waldshut",
        "measure_description": "Kabelneubau",
        "upstream_grid_node": "UW Albbruck",
        "stage1_location": "start: Albbruck; end: Waldshut",
        "quote": "uw  albbruck",
        "decision": "",
    }
    assert export(root) == [
        {
            **common,
            "proposal_id": "2",
            "reason": "conflict",
            "proposal": "end: Waldshut-Tiengen (substation)",
            "candidate": "",
        },
        {
            **common,
            "proposal_id": "1",
            "reason": "audit",
            "proposal": "via: Laufenburg (substation)",
            "candidate": "node/123456",
        },
    ]


def test_export_lists_only_the_newest_of_several_unreviewed_conflicts_of_a_column(root):
    propose({"row_id": "1-2", "locations": [END]})
    propose({"row_id": "1-2", "locations": [{**END, "name": "Tiengen"}]})
    assert [(row["proposal_id"], row["reason"]) for row in export(root)] == [("2", "conflict")]


def write_records(repository, dso_counts: dict[str, int]) -> list[str]:
    """Replace the harmonized table with unlocated records per DSO; return their row ids."""
    root, path, values = repository
    rows = []
    for dso, count in dso_counts.items():
        for _ in range(count):
            origin = {"extract_table_id": 1, "row_number": len(rows) + 2}
            rows.append(
                {
                    **values,
                    "dso_slug": dso,
                    "Maßnahme": "Neubau 20 kV Kabel",
                    "upstream_grid_node": "UW Albbruck",
                    "source_cells_json": json.dumps({"origin": origin, "sources": []}),
                }
            )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(values))
        writer.writeheader()
        writer.writerows(rows)
    with connect(root / "nap_tool.sqlite") as db:
        db.execute("UPDATE harmonize_set_output SET output_hash=?", (sha256_file(path),))
    return [f"1-{number}" for number in range(2, len(rows) + 2)]


def test_export_samples_auto_accepted_proposals_per_dso_and_kind_reproducibly(repository, root):
    row_ids = write_records(repository, {"a": 100, "b": 10, "c": 2})
    kinds = ["substation"] * 60 + ["place"] * 25 + ["local_substation"] * 15 + ["substation"] * 12
    propose(
        *(
            {"row_id": row, "locations": [{**ALBBRUCK, "kind": kind}]}
            for row, kind in zip(row_ids, kinds)
        )
    )
    sample = export(root)
    assert {row["reason"] for row in sample} == {"audit"}
    dso_of = {row: dso for row, dso in zip(row_ids, ["a"] * 100 + ["b"] * 10 + ["c"] * 2)}
    strata = Counter(
        (dso_of[row["row_id"]], row["proposal"].split("(")[1].rstrip(")")) for row in sample
    )
    # About 5 % per DSO, at least 3, split over the kinds in proportion (largest remainder).
    assert strata == {
        ("a", "substation"): 3,
        ("a", "place"): 1,
        ("a", "local_substation"): 1,
        ("b", "substation"): 3,
        ("c", "substation"): 2,
    }
    assert export(root) == sample


def review(root: Path, rows: list[dict[str, str]], **decisions: str):
    """Write decisions by proposal id into the review CSV and import it."""
    path = root / "review.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]))
        writer.writeheader()
        writer.writerows(
            {**row, "decision": decisions.get(f"p{row['proposal_id']}", "")} for row in rows
        )
    return CliRunner().invoke(app, ["classify", "propose", "review", "import", str(path)])


def stored(root: Path) -> list[dict]:
    with connect(root / "nap_tool.sqlite") as db:
        return [dict(row) for row in db.execute("SELECT * FROM proposal ORDER BY id")]


def test_an_accepted_conflicting_proposal_replaces_the_stage_1_location(root):
    propose({"row_id": "1-2", "locations": [END]})
    result = review(root, export(root), p1="accept")
    assert result.exit_code == 0, result.output
    [proposal] = stored(root)
    assert proposal["status"] == "accepted" and proposal["reviewed_at"]
    [row] = classified(root)
    assert (
        row["inferred_location_start"],
        row["inferred_location_end"],
        row["inferred_location_end_kind"],
    ) == ("Albbruck", "Waldshut-Tiengen", "substation")
    flags = row["inferred_flags"].split(",")
    assert {"location_source:llm_proposal", "llm_proposal_reviewed"} <= set(flags)
    assert "llm_proposal_conflict" not in flags
    assert row["inferred_quality_location"] == "high"


def test_a_rejected_proposal_is_never_applied_and_stays_in_the_database(root):
    [before] = classified(root)
    propose({"row_id": "1-2", "locations": [END]})
    assert review(root, export(root), p1="reject").exit_code == 0
    [after] = classified(root)
    assert after == before
    assert [proposal["status"] for proposal in stored(root)] == ["rejected"]
    assert export(root) == []


def test_a_correction_stores_an_accepted_human_proposal_that_classify_applies(root):
    propose({"row_id": "1-2", "locations": VIAS})
    result = review(root, export(root), p1="Laufenburg; Dogern-Nord")
    assert result.exit_code == 0, result.output
    original, corrected = stored(root)
    assert (original["status"], original["reviewed_at"]) == ("rejected", corrected["reviewed_at"])
    assert (corrected["model"], corrected["skill_version"], corrected["status"]) == (
        "human",
        None,
        "accepted",
    )
    assert corrected["input_sha256"] == original["input_sha256"]
    with connect(root / "nap_tool.sqlite") as db:
        locations = [
            (row["role"], row["name"], row["candidate"])
            for row in db.execute("SELECT * FROM proposal_location WHERE proposal_id=2")
        ]
    assert locations == [("via", "Laufenburg", "node/123456"), ("via", "Dogern-Nord", None)]
    [row] = classified(root)
    assert row["inferred_location_via"] == LIST_SEPARATOR.join(["Laufenburg", "Dogern-Nord"])


@pytest.mark.parametrize(
    "decisions,message",
    [
        ({"p1": "accept", "p9": "reject"}, "unknown proposal id '9'"),
        ({"p1": "accept", "p2": "only one name"}, "invalid decision 'only one name'"),
    ],
)
def test_import_refuses_an_unknown_id_or_invalid_decision_and_writes_nothing(
    repository, root, decisions, message
):
    propose({"row_id": "1-2", "locations": VIAS})
    rows = export(root)
    set_source(repository, measure_description="Kabelneubau Albbruck")
    propose({"row_id": "1-2", "locations": VIAS})
    rows += [{**rows[0], "proposal_id": "2"}, {**rows[0], "proposal_id": "9"}]
    before = stored(root)
    result = review(root, rows, **decisions)
    assert result.exit_code == 1
    assert message in result.output
    assert stored(root) == before


def test_an_accepted_proposal_for_some_locations_keeps_the_stage_1_flags_of_the_others(root):
    [before] = classified(root)
    assert "location_source:measure_name" in before["inferred_flags"].split(",")
    propose({"row_id": "1-2", "locations": [END]})
    assert review(root, export(root), p1="accept").exit_code == 0
    [row] = classified(root)
    assert (row["inferred_location_start"], row["inferred_location_end"]) == (
        "Albbruck",
        "Waldshut-Tiengen",
    )
    assert "location_source:measure_name" in row["inferred_flags"].split(",")


def test_a_conflicting_proposal_does_not_block_a_gap_filling_one_of_the_same_record(
    repository, root
):
    set_source(
        repository,
        measure_description="Kabel von Dogern nach Waldshut",
        **{"Maßnahme": "Neubau 20 kV Kabel Albbruck"},
    )
    end = {
        **END,
        "name": "Waldshut",
        "evidence": {"field": "measure_description", "quote": "Waldshut"},
    }
    start = {
        **end,
        "role": "start",
        "name": "Dogern",
        "evidence": {**end["evidence"], "quote": "Dogern"},
    }
    propose({"row_id": "1-2", "locations": [end]}, {"row_id": "1-2", "locations": [start, end]})
    [row] = classified(root)
    assert (row["inferred_location_start"], row["inferred_location_end"]) == (
        "Albbruck",
        "Waldshut",
    )
    flags = row["inferred_flags"].split(",")
    assert {"location_source:llm_proposal", "llm_proposal_conflict"} <= set(flags)
    rows = export(root)
    # The second line's end supersedes the first line's, so only proposal 3 is sampled.
    assert [(item["proposal_id"], item["reason"]) for item in rows] == [
        ("2", "conflict"),
        ("3", "audit"),
    ]
    assert review(root, rows[:1], p2="accept").exit_code == 0
    [row] = classified(root)
    assert (row["inferred_location_start"], row["inferred_location_end"]) == ("Dogern", "Waldshut")
    assert "llm_proposal_conflict" not in row["inferred_flags"].split(",")


def test_an_accepted_correction_repeating_stage_1_does_not_block_a_gap_filling_proposal(root):
    propose({"row_id": "1-2", "locations": [END]})
    assert review(root, export(root), p1="waldshut").exit_code == 0
    propose({"row_id": "1-2", "locations": [VIA]})
    [row] = classified(root)
    assert (row["inferred_location_end"], row["inferred_location_via"]) == (
        "Waldshut",
        "Laufenburg",
    )


def test_rejecting_the_newest_proposal_does_not_revive_an_older_superseded_one(root):
    via = [VIA, {**VIA, "name": "Dogern"}]
    propose({"row_id": "1-2", "locations": via[:1]}, {"row_id": "1-2", "locations": via[1:]})
    rows = export(root)
    assert [row["proposal_id"] for row in rows] == ["2"]
    assert review(root, rows, p2="reject").exit_code == 0
    [row] = classified(root)
    assert row["inferred_location_via"] == ""
    assert export(root) == []


def test_a_newer_proposal_for_an_accepted_column_is_a_conflict_even_if_stage_1_is_empty(root):
    propose({"row_id": "1-2", "locations": [VIA]})
    assert review(root, export(root), p1="accept").exit_code == 0
    propose({"row_id": "1-2", "locations": [{**VIA, "name": "Dogern"}]})
    [row] = classified(root)
    assert row["inferred_location_via"] == "Laufenburg"
    assert "llm_proposal_conflict" in row["inferred_flags"].split(",")
    assert [(item["proposal_id"], item["reason"]) for item in export(root)] == [("2", "conflict")]


def overview(root: Path) -> list[dict]:
    """Classify, then list the stored proposals of set 1 and scheme 1 as the UI tab shows them."""
    classified(root)
    return proposal_overview(root, 1, 1)


def test_overview_lists_each_stored_proposal_with_the_current_output_value(root):
    propose({"row_id": "1-2", "locations": [END, VIA]})
    end, via = overview(root)
    assert end == {
        "proposal_id": 1,
        "row_id": "1-2",
        "dso_slug": end["dso_slug"],
        "asset_type": end["asset_type"],
        "measure_type": end["measure_type"],
        "measure_name": "Neubau 110 kV Leitung Albbruck - Waldshut",
        "measure_description": "Kabelneubau",
        "upstream_grid_node": "UW Albbruck",
        "column": "end",
        "stage1": "Waldshut",
        "locations": [
            {
                "name": "Waldshut-Tiengen",
                "kind": "substation",
                "quote": "uw  albbruck",
                "candidate": None,
            }
        ],
        "state": "proposed",
        "created_at": end["created_at"],
    }
    assert end["dso_slug"] and end["created_at"]
    # The gap fill is already applied in the output, so its current value is the proposal.
    assert (via["proposal_id"], via["column"], via["stage1"], via["state"]) == (
        2,
        "via",
        "Laufenburg",
        "proposed",
    )


def test_overview_shows_reviewed_superseded_and_stale_proposals(repository, root):
    via = [VIA, {**VIA, "name": "Dogern"}]
    propose({"row_id": "1-2", "locations": via[:1]}, {"row_id": "1-2", "locations": via[1:]})
    start = {**ALBBRUCK, "name": "Laufenburg"}
    propose({"row_id": "1-2", "locations": [END]}, {"row_id": "1-2", "locations": [start]})
    assert review(root, export(root), p3="accept", p4="reject").exit_code == 0
    assert [(entry["proposal_id"], entry["state"]) for entry in overview(root)] == [
        (4, "rejected"),
        (3, "accepted"),
        (2, "proposed"),
        (1, "superseded"),
    ]
    set_source(repository, measure_description="Kabelneubau zum UW")
    assert {entry["state"] for entry in overview(root)} == {"stale"}


def test_a_decision_from_the_ui_accepts_a_proposal_and_refuses_a_second_verdict(root):
    propose({"row_id": "1-2", "locations": [END]})
    assert decide_proposal(root, 1, "accept") == "accepted"
    assert [entry["state"] for entry in overview(root)] == ["accepted"]
    with pytest.raises(ValueError, match="proposal 1 is already reviewed"):
        decide_proposal(root, 1, "reject")


def test_a_ui_correction_of_an_accepted_proposal_adds_a_human_one_with_its_kind(root):
    propose({"row_id": "1-2", "locations": [END]})
    assert decide_proposal(root, 1, "accept") == "accepted"
    assert decide_proposal(root, 1, "Tiengen", kind="switching_station") == "corrected"
    original, corrected = stored(root)
    assert original["status"] == "accepted"
    assert (corrected["model"], corrected["status"]) == ("human", "accepted")
    [row] = classified(root)
    assert (row["inferred_location_end"], row["inferred_location_end_kind"]) == (
        "Tiengen",
        "switching_station",
    )
