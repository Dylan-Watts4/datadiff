"""CSV reader. UTF-8 only; a leading BOM is accepted and is not part of a name."""

from __future__ import annotations

import csv
from pathlib import Path

import polars as pl

from datadiff.errors import DatadiffError
from datadiff.model import Options


def read_csv(path: Path, options: Options) -> pl.DataFrame:
    if path.stat().st_size == 0:
        raise DatadiffError("DD001", f"unreadable file: {path} is empty")
    if not options.no_header:
        _reject_duplicate_header(path, options)
    null_values = [token for token in options.null_tokens if token != ""]
    empty_is_null = ("" in options.null_tokens) and not options.empty_is_string
    try:
        frame = pl.read_csv(
            path,
            has_header=not options.no_header,
            separator=options.delimiter,
            quote_char=options.quote,
            encoding="utf8",
            infer_schema=not options.text_exact,
            infer_schema_length=None,
            try_parse_dates=False,
            null_values=null_values or None,
            empty_string_is_null=empty_is_null,
            raise_if_empty=False,
            truncate_ragged_lines=False,
        )
    except pl.exceptions.NoDataError:
        return pl.DataFrame()
    except pl.exceptions.ComputeError as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} ({exc})") from exc
    if options.no_header:
        frame = frame.rename(
            {name: f"column_{index}" for index, name in enumerate(frame.columns, start=1)}
        )
    return frame.with_row_index("__row", offset=1)


def _reject_duplicate_header(path: Path, options: Options) -> None:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, delimiter=options.delimiter, quotechar=options.quote)
            header = next(reader, None)
    except UnicodeError as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} is not utf-8") from exc
    except csv.Error as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} ({exc})") from exc
    if header is None:
        return
    seen: set[str] = set()
    for name in header:
        if name in seen:
            raise DatadiffError("DD010", f"duplicate column {name!r} in {path}")
        seen.add(name)
