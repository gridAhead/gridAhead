# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""DSO station codes: added as proposals, accepted or rejected by a human (ADR-0010)."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Annotated, Iterable

import typer
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from nap_tool.data import data_dir
from nap_tool.database.repository import now
from nap_tool.database.schema import connect

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

station_codes_app = typer.Typer(help="DSO station codes for the gazetteer (ADR-0010).")


class StationCodeLine(BaseModel):
    """One station code line as read by `nap-tool station-codes add`."""

    model_config = ConfigDict(extra="forbid")
    dso_mastr_nr: Text
    code: Text
    name: Text
    evidence: Text


def add_station_codes(root: Path, lines: Iterable[str]) -> list[dict]:
    """Store each new station code as `proposed`; never change an existing one.

    Args:
        root: Data repository root.
        lines: Station code JSON lines; blank lines are skipped.

    Returns:
        One report per non-blank line: its line number, code and status (`stored`,
        `skipped` for a code the DSO already has, `invalid` for a malformed line),
        with the reason unless stored.
    """
    report = []
    created_at = now()
    with connect(root / "nap_tool.sqlite") as db:
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                item = StationCodeLine.model_validate_json(line)
            except ValidationError as error:
                first = error.errors()[0]
                where = ".".join(str(part) for part in first["loc"])
                reason = f"{where}: {first['msg']}" if where else first["msg"]
                report.append(dict(line=number, code=None, status="invalid", reason=reason))
                continue
            try:
                db.execute(
                    "INSERT INTO station_code(dso_mastr_nr,code,name,evidence,created_at) "
                    "VALUES (?,?,?,?,?)",
                    (item.dso_mastr_nr, item.code, item.name, item.evidence, created_at),
                )
            except sqlite3.IntegrityError:
                report.append(
                    dict(line=number, code=item.code, status="skipped", reason="code exists")
                )
                continue
            report.append(dict(line=number, code=item.code, status="stored"))
    return report


@station_codes_app.command(name="add")
def add_command() -> None:
    """Store station code JSON lines from stdin as proposed and report every line."""
    try:
        report = add_station_codes(data_dir(), sys.stdin.read().splitlines())
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as error:
        typer.echo(f"Station code error: {error}", err=True)
        raise typer.Exit(1) from error
    for line in report:
        typer.echo(json.dumps(line, ensure_ascii=False))
