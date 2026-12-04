"""XLSX reader via fastexcel (calamine).

Date-formatted cells come back as datetimes. Numbers that are not date-formatted
stay float64, which is the stored value rather than the 15-digit display.
A sheet cannot hold more than 1,048,576 rows; larger inputs must be CSV or Parquet.
"""

from __future__ import annotations

from pathlib import Path

import fastexcel
import polars as pl

from datadiff.errors import DatadiffError
from datadiff.model import Options

XLSX_MAX_ROWS = 1_048_576


def read_xlsx(path: Path, options: Options, request: str | None) -> tuple[pl.DataFrame, str]:
    try:
        book = fastexcel.read_excel(path)
    except Exception as exc:
        raise DatadiffError(
            "DD002", f"unsupported format: {path} is not a readable workbook"
        ) from exc
    names = [str(name) for name in book.sheet_names]
    resolved = _resolve_sheet(names, request, path)
    try:
        if options.no_header:
            sheet = book.load_sheet(resolved, header_row=None)
            frame = sheet.to_polars()
            frame = frame.rename(
                {name: f"column_{index}" for index, name in enumerate(frame.columns, start=1)}
            )
        else:
            sheet = book.load_sheet(resolved, header_row=0)
            frame = sheet.to_polars()
    except fastexcel.SheetNotFoundError as exc:
        raise DatadiffError("DD007", f"XLSX sheet {request!r} is missing in {path}") from exc
    except Exception as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} ({exc})") from exc
    if frame.height > XLSX_MAX_ROWS:
        raise DatadiffError(
            "DD002",
            f"XLSX sheet {resolved!r} exceeds {XLSX_MAX_ROWS} rows; use CSV or Parquet",
        )
    return frame.with_row_index("__row", offset=1), resolved


def _resolve_sheet(names: list[str], request: str | None, path: Path) -> str:
    if not names:
        raise DatadiffError("DD007", f"XLSX workbook {path} has no sheets")
    if request is None:
        return names[0]
    if request in names:
        return request
    if request.isdigit():
        index = int(request)
        if 0 <= index < len(names):
            return names[index]
    raise DatadiffError("DD007", f"XLSX sheet {request!r} is missing in {path}")
