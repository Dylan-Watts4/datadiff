"""Local table readers. Nothing here opens a network connection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import polars as pl

from datadiff.errors import DatadiffError
from datadiff.hashing import file_sha256
from datadiff.io.csv import read_csv
from datadiff.io.parquet import read_parquet
from datadiff.io.xlsx import XLSX_MAX_ROWS, read_xlsx
from datadiff.kinds import initial_kinds
from datadiff.model import Options

__all__ = ["XLSX_MAX_ROWS", "LoadedTable", "detect_format", "load_table"]


@dataclass
class LoadedTable:
    frame: pl.DataFrame
    kinds: dict[str, str]
    sha256: str
    format: str
    sheet: str | None
    path: str
    size: int


def load_table(path: str | Path, options: Options, side: str) -> LoadedTable:
    source = Path(path)
    _reject_remote(source)
    if not source.exists() or not source.is_file():
        raise DatadiffError("DD001", f"unreadable file: {source}")
    try:
        digest = file_sha256(str(source))
        size = source.stat().st_size
    except OSError as exc:
        raise DatadiffError("DD001", f"unreadable file: {source} ({exc})") from exc
    fmt = detect_format(source)
    sheet: str | None = None
    try:
        if fmt == "csv":
            frame = read_csv(source, options)
        elif fmt == "parquet":
            frame = read_parquet(source)
        else:
            request = options.left_sheet if side == "left" else options.right_sheet
            if request is None:
                request = options.sheet
            frame, sheet = read_xlsx(source, options, request)
    except DatadiffError:
        raise
    except OSError as exc:
        raise DatadiffError("DD001", f"unreadable file: {source} ({exc})") from exc
    except Exception as exc:
        raise DatadiffError("DD001", f"unreadable file: {source} ({exc})") from exc
    _reject_reserved(frame, source)
    if "__row" not in frame.columns:
        frame = frame.with_row_index("__row", offset=1)
    return LoadedTable(
        frame=frame,
        kinds=initial_kinds(frame),
        sha256=digest,
        format=fmt,
        sheet=sheet,
        path=str(path),
        size=size,
    )


def detect_format(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            magic = handle.read(8)
    except OSError as exc:
        raise DatadiffError("DD001", f"unreadable file: {path} ({exc})") from exc
    suffix = path.suffix.lower()
    if suffix == ".parquet" or magic.startswith(b"PAR1"):
        if not magic.startswith(b"PAR1"):
            code = "DD001" if path.stat().st_size == 0 else "DD002"
            raise DatadiffError(code, f"unreadable or unsupported Parquet file: {path}")
        return "parquet"
    if suffix in {".xlsx", ".xlsm"} or magic.startswith(b"PK"):
        if not magic.startswith(b"PK"):
            code = "DD001" if path.stat().st_size == 0 else "DD002"
            raise DatadiffError(code, f"unreadable or unsupported XLSX file: {path}")
        return "xlsx"
    return "csv"


def _reject_remote(path: Path) -> None:
    text = str(path)
    if "://" in text:
        raise DatadiffError("DD002", f"unsupported remote source: {path}")


def _reject_reserved(frame: pl.DataFrame, path: Path) -> None:
    seen: set[str] = set()
    for name in frame.columns:
        if name == "__row":
            continue
        if name.startswith("__") or name in seen or "_duplicated_" in name:
            raise DatadiffError(
                "DD010",
                f"column {name!r} in {path} is duplicated or uses a reserved name",
            )
        seen.add(name)
