"""Parquet reader. Local files only."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from datadiff.errors import DatadiffError


def read_parquet(path: Path) -> pl.DataFrame:
    if path.is_dir():
        raise DatadiffError("DD002", f"unsupported format: {path} is a directory")
    try:
        frame = pl.read_parquet(path)
    except pl.exceptions.ComputeError as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} ({exc})") from exc
    return _cast_categoricals(frame).with_row_index("__row", offset=1)


def _cast_categoricals(frame: pl.DataFrame) -> pl.DataFrame:
    expressions: list[pl.Expr] = []
    for name, dtype in zip(frame.columns, frame.dtypes, strict=True):
        if isinstance(dtype, (pl.Categorical, pl.Enum)):
            expressions.append(pl.col(name).cast(pl.String))
    if not expressions:
        return frame
    return frame.with_columns(expressions)
