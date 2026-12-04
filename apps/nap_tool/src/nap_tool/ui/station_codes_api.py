# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Review of DSO station codes in the settings (ADR-0010)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, model_validator

from nap_tool.database.repository import now
from nap_tool.database.schema import connect
from nap_tool.station_codes import Text

# A MaStR number is not unique in `dso`, so its name is looked up, not joined.
STATION_CODE_SELECT = (
    "SELECT s.*, (SELECT name FROM dso WHERE mastr_nr = s.dso_mastr_nr ORDER BY id LIMIT 1) "
    "AS dso_name FROM station_code s"
)


class Review(BaseModel):
    """A human decision on one station code, a corrected name, or both."""

    status: Literal["accepted", "rejected"] | None = None
    name: Text | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> Review:
        if self.status is None and self.name is None:
            raise ValueError("status or name is required")
        return self


def router(root: Path) -> APIRouter:
    """Build the station code routes for one data repository.

    Args:
        root: Data repository root.

    Returns:
        Router with the list and review routes.
    """
    routes = APIRouter(prefix="/api/station-codes")

    @routes.get("")
    def station_codes() -> list[dict]:
        """List every station code; the settings tab filters them by DSO and status."""
        with connect(root / "nap_tool.sqlite") as connection:
            sql = STATION_CODE_SELECT + " ORDER BY s.dso_mastr_nr, s.code"
            return [dict(row) for row in connection.execute(sql)]

    @routes.patch("/{code_id}")
    def review(code_id: int, change: Review) -> dict:
        """Accept or reject a station code, or correct its name; both may change again."""
        with connect(root / "nap_tool.sqlite") as connection:
            if change.name is not None:
                connection.execute(
                    "UPDATE station_code SET name=? WHERE id=?", (change.name, code_id)
                )
            if change.status is not None:
                connection.execute(
                    "UPDATE station_code SET status=?, reviewed_at=? WHERE id=?",
                    (change.status, now(), code_id),
                )
            row = connection.execute(STATION_CODE_SELECT + " WHERE s.id=?", (code_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="Station code not found")
            return dict(row)

    return routes
