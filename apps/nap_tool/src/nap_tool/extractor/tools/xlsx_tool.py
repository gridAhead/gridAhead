# SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
# SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
#
# SPDX-License-Identifier: Apache-2.0

"""Spreadsheet extraction for the XLSX measure lists and compact sheets.

Deterministic: every data sheet becomes one raw grid with the cell values a user sees,
so row and column numbers match Excel. Taken over from the NAP 2026 import scripts
(`nap_data/scripts/extract/xlsx/`).
"""

from __future__ import annotations

import csv
import io
import re
import warnings
from datetime import date, datetime, time
from pathlib import Path

from nap_tool.classifier.compact_sheet import ANCHOR, fold
from nap_tool.extractor.models import ExtractedTable, ExtractionMetadata, write_metadata

# Helper sheets of the template and of single DSOs; they hold no data.
SKIP_SHEET = re.compile(r"vorblatt|lizen|impressum|deckblatt|dropdown|berechnung", re.IGNORECASE)
# Header cells that identify a measure table: a key column and a detail column.
_KEY_PREFIXES = ("lfd",)
_DETAIL_PREFIXES = (
    "projektkategorie",
    "kurze projektbeschreibung",
    "projektstatus",
    "betriebsmittel",
    "geprüfte alternativen",
)


def cell_text(value: object) -> str:
    """Render one spreadsheet cell as the string a user would see.

    Args:
        value: Cached cell value from openpyxl.

    Returns:
        Text; whole floats without decimals, other floats in machine format.
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.time() == time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return str(value)


def trim(rows: list[list[str]]) -> list[list[str]]:
    """Drop trailing empty rows and columns, keep leading ones so row numbers match Excel.

    Args:
        rows: Raw grid.

    Returns:
        Rectangular grid without trailing empty rows and columns.
    """
    rows = list(rows)
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    width = max(
        (max((i + 1 for i, cell in enumerate(row) if cell.strip()), default=0) for row in rows),
        default=0,
    )
    return [row[:width] + [""] * (width - len(row)) for row in rows]


def header_cell(value: str) -> str:
    """Normalize a header cell for comparison."""
    return re.sub(r"\s+", " ", value).strip().casefold()


def find_measure_header(rows: list[list[str]]) -> int | None:
    """Return the one-based header row of a measure table, or None.

    A header row has at least four cells, a key column (`lfd. Nr.` or `Maßnahme`) and a
    detail column such as `Projektkategorie`; the compact sheet's `Summe Teilnetz` rows
    are excluded.

    Args:
        rows: Raw grid of one sheet.

    Returns:
        One-based row number of the header, or None if the sheet is no measure table.
    """
    for index, row in enumerate(rows[:60]):
        cells = [header_cell(cell) for cell in row if cell.strip()]
        if len(cells) < 4 or any("summe teilnetz" in cell for cell in cells):
            continue
        has_key = any(cell.startswith(_KEY_PREFIXES) or cell == "massnahme" for cell in cells)
        has_detail = any(cell.startswith(_DETAIL_PREFIXES) for cell in cells)
        if has_key and has_detail:
            return index + 1
    return None


def drop_template_filler(rows: list[list[str]]) -> list[list[str]]:
    """Cut the pre-filled empty template rows after the last real measure of a measure sheet.

    The template carries thousands of rows with defaults such as 'Bitte auswählen!' or 0.
    A row is real when its number or name cell holds a value.

    Args:
        rows: Raw grid of one sheet.

    Returns:
        The grid up to the last real measure; unchanged if the sheet is no measure table.
    """
    header = find_measure_header(rows)
    if header is None:
        return rows
    key_columns = [
        index
        for index, cell in enumerate(rows[header - 1])
        if header_cell(cell).startswith(_KEY_PREFIXES) or header_cell(cell) == "massnahme"
    ]
    last_real = max(
        (
            number
            for number, row in enumerate(rows)
            if number >= header
            and any(index < len(row) and row[index].strip() for index in key_columns)
        ),
        default=None,
    )
    return rows if last_real is None else trim(rows[: last_real + 1])


def is_compact_sheet_grid(rows: list[list[str]]) -> bool:
    """Tell whether a sheet grid is the compact sheet (`B1` starts with the anchor).

    Args:
        rows: Raw grid of one sheet, leading rows and columns kept.

    Returns:
        True for the compact sheet of the template.
    """
    return bool(rows) and len(rows[0]) > 1 and fold(rows[0][1]).startswith(fold(ANCHOR))


def read_sheets(path: Path) -> list[dict[str, object]]:
    """Read every data sheet of a workbook as a raw grid.

    Args:
        path: XLSX workbook.

    Returns:
        One entry per non-empty data sheet with `title` and `rows`.
    """
    import openpyxl

    sheets: list[dict[str, object]] = []
    with warnings.catch_warnings():
        # openpyxl drops unsupported extensions (data validation, conditional formatting).
        warnings.simplefilter("ignore")
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in workbook.worksheets:
                if SKIP_SHEET.search(sheet.title):
                    continue
                rows = trim(
                    [[cell_text(cell) for cell in row] for row in sheet.iter_rows(values_only=True)]
                )
                if rows:
                    sheets.append({"title": sheet.title, "rows": drop_template_filler(rows)})
        finally:
            workbook.close()
    return sheets


def has_compact_sheet(path: Path) -> bool:
    """Tell whether a workbook contains the compact sheet, reading only cell B1 per sheet.

    Args:
        path: XLSX workbook.

    Returns:
        True if any sheet's `B1` starts with the compact sheet anchor.
    """
    import openpyxl

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl drops unsupported extensions
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in workbook.worksheets:
                first = next(
                    sheet.iter_rows(min_row=1, max_row=1, min_col=2, max_col=2, values_only=True),
                    (None,),
                )
                if fold(first[0]).startswith(fold(ANCHOR)):
                    return True
        finally:
            workbook.close()
    return False


def _csv_bytes(rows: list[list[str]]) -> bytes:
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode("utf-8")


def extract(
    xlsx_path: Path,
    output_dir: Path,
    provider_slug: str,
    original_filename: str,
    source_sha256: str | None,
) -> ExtractionMetadata:
    """Write one CSV per data sheet and the extraction metadata.

    Args:
        xlsx_path: Source workbook.
        output_dir: Target directory for CSVs and `metadata.json`.
        provider_slug: Provider slug.
        original_filename: Document title recorded by the downloader.
        source_sha256: Recorded workbook hash.

    Returns:
        Metadata of all extracted sheets; `title` and `source_id` are the sheet name.

    Raises:
        FileNotFoundError: If the workbook does not exist.
        RuntimeError: If the file is no readable workbook.
    """
    if not xlsx_path.is_file():
        raise FileNotFoundError(xlsx_path)
    try:
        sheets = read_sheets(xlsx_path)
    except (OSError, ValueError, KeyError) as exc:
        raise RuntimeError(f"Cannot read workbook {xlsx_path.name}: {exc}") from exc
    output_dir.mkdir(parents=True, exist_ok=True)
    for stale_csv in output_dir.glob("*.csv"):
        stale_csv.unlink()
    tables: list[ExtractedTable] = []
    for table_number, sheet in enumerate(sheets, start=1):
        rows: list[list[str]] = sheet["rows"]  # type: ignore[assignment]
        name = f"table_{table_number:03}.csv"
        (output_dir / name).write_bytes(_csv_bytes(rows))
        tables.append(
            ExtractedTable(
                table_number=table_number,
                file=name,
                rows=len(rows),
                columns=max((len(row) for row in rows), default=0),
                title=str(sheet["title"]),
                source_id=str(sheet["title"]),
            )
        )
    metadata = ExtractionMetadata(
        tool="xlsx",
        provider_slug=provider_slug,
        source_pdf=xlsx_path.name,
        original_filename=original_filename,
        source_sha256=source_sha256,
        tables=tables,
    )
    write_metadata(output_dir, metadata)
    return metadata
