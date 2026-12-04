"""Deterministic synthetic tables for tests and the benchmark.

Seeds are fixed. Nothing here reads a network or a real dataset.
"""

from __future__ import annotations

import math
import struct
from datetime import datetime
from pathlib import Path

import polars as pl
from datadiff.model import Options, build_options
from openpyxl import Workbook


def _opts(**overrides: object) -> Options:
    base: dict[str, object] = {
        "keys": ["id"],
        "key_normalise": None,
        "ignore": [],
        "maps": [],
        "tols": [],
        "tol_cols": [],
        "coercions": [],
        "text_exact": False,
        "trim": False,
        "collapse_ws": False,
        "ignore_case": None,
        "null_tokens": None,
        "empty_is_string": False,
        "nan_unequal": False,
        "signed_zero": False,
        "delimiter": ",",
        "quote": '"',
        "no_header": False,
        "encoding": "utf-8",
        "sheet": None,
        "left_sheet": None,
        "right_sheet": None,
        "allow_dup_keys": None,
        "null_key_as_value": False,
        "exact_compare": False,
    }
    base.update(overrides)
    return build_options(**base)  # type: ignore[arg-type]


def scenario_basic(directory: Path) -> tuple[Path, Path, Options]:
    left = directory / "basic-left.csv"
    right = directory / "basic-right.csv"
    pl.DataFrame({"id": [1, 2, 3], "name": ["ada", "grace", "linus"], "qty": [1, 2, 3]}).write_csv(
        left
    )
    pl.DataFrame(
        {"id": [2, 3, 4], "name": ["grace", "LINUS", "edsger"], "qty": [2, 9, 1]}
    ).write_csv(right)
    return left, right, _opts()


def scenario_floats(directory: Path) -> tuple[Path, Path, Options]:
    nan = float("nan")
    left = directory / "float-left.parquet"
    right = directory / "float-right.parquet"
    pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "x": [0.0, -0.0, nan, float("inf"), float("-inf"), 1.0],
        }
    ).write_parquet(left)
    pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "x": [-0.0, 0.0, float("nan"), float("inf"), float("-inf"), math.nextafter(1.0, 2.0)],
        }
    ).write_parquet(right)
    return left, right, _opts()


def scenario_tolerance(directory: Path) -> tuple[Path, Path, Options]:
    left = directory / "tol-left.csv"
    right = directory / "tol-right.csv"
    pl.DataFrame({"id": [1, 2], "v": [1.0, 10.0]}).write_csv(left)
    pl.DataFrame({"id": [1, 2], "v": [1.0001, 10.5]}).write_csv(right)
    return left, right, _opts(tols=["abs:0.001"])


def scenario_schema(directory: Path) -> tuple[Path, Path, Options]:
    left = directory / "schema-left.csv"
    right = directory / "schema-right.csv"
    left.write_text("id,kept,gone\n1,a,x\n", encoding="utf-8")
    right.write_text("id,kept,extra\n1,a,y\n", encoding="utf-8")
    return left, right, _opts()


SCENARIOS = {
    "basic": scenario_basic,
    "floats": scenario_floats,
    "tolerance": scenario_tolerance,
    "schema": scenario_schema,
}


def write_bom_crlf_quoted(directory: Path) -> Path:
    path = directory / "bom.csv"
    path.write_bytes(b'\xef\xbb\xbfid,note\r\n1,"line1\r\nline2"\r\n2,plain\r\n')
    return path


def write_no_bom(directory: Path) -> Path:
    path = directory / "nobom.csv"
    path.write_bytes(b"id,note\n1,plain\n")
    return path


def write_duplicates(directory: Path) -> Path:
    path = directory / "dups.csv"
    path.write_text("id,v\n1,a\n1,b\n2,c\n", encoding="utf-8")
    return path


def write_null_keys(directory: Path) -> Path:
    path = directory / "nulls.csv"
    path.write_text("id,v\n,a\n2,b\n", encoding="utf-8")
    return path


def write_header_only(directory: Path) -> Path:
    path = directory / "header.csv"
    path.write_text("id,v\n", encoding="utf-8")
    return path


def write_empty(directory: Path) -> Path:
    path = directory / "empty.csv"
    path.write_bytes(b"")
    return path


def write_big_ints(directory: Path) -> tuple[Path, Path]:
    left = directory / "big-left.csv"
    right = directory / "big-right.csv"
    left.write_text("id,v\n1,9007199254740993\n2,-9223372036854775808\n", encoding="utf-8")
    right.write_text("id,v\n1,9007199254740993\n2,-9223372036854775807\n", encoding="utf-8")
    return left, right


def write_float_edges(directory: Path) -> tuple[Path, Path]:
    """f32 and f64 edges: NaN, inf, signed zero, subnormals, one-ulp neighbours."""
    f32_one = struct.unpack(">f", struct.pack(">f", 1.0))[0]
    bits = struct.unpack(">I", struct.pack(">f", f32_one))[0]
    f32_next = struct.unpack(">f", struct.pack(">I", bits + 1))[0]
    sub = 5e-324
    left = directory / "edges-left.parquet"
    right = directory / "edges-right.parquet"
    pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "f64": [0.0, -0.0, float("nan"), float("inf"), sub, 1.0],
            "f32": pl.Series(
                [0.0, -0.0, float("nan"), float("inf"), 1e-45, f32_one], dtype=pl.Float32
            ),
        }
    ).write_parquet(left)
    pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "f64": [-0.0, 0.0, float("nan"), float("-inf"), -sub, math.nextafter(1.0, 2.0)],
            "f32": pl.Series(
                [0.0, -0.0, float("nan"), float("-inf"), 1e-45, f32_next], dtype=pl.Float32
            ),
        }
    ).write_parquet(right)
    return left, right


def write_cross_format(directory: Path) -> tuple[Path, Path, Path]:
    """The same string table as CSV, XLSX and Parquet."""
    rows = [("a", "alpha"), ("b", "beta")]
    csv_path = directory / "cross.csv"
    parquet_path = directory / "cross.parquet"
    xlsx_path = directory / "cross.xlsx"
    frame = pl.DataFrame({"id": [row[0] for row in rows], "name": [row[1] for row in rows]})
    frame.write_csv(csv_path)
    frame.write_parquet(parquet_path)
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Data"
    sheet.append(["id", "name"])
    for row in rows:
        sheet.append(list(row))
    book.save(xlsx_path)
    return csv_path, xlsx_path, parquet_path


def write_excel_dates(directory: Path) -> Path:
    path = directory / "dates.xlsx"
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Data"
    sheet["A1"] = "id"
    sheet["B1"] = "when"
    sheet["C1"] = "serial"
    sheet["A2"] = 7
    sheet["B2"] = datetime(2024, 5, 6, 7, 8, 9)
    sheet["B2"].number_format = "YYYY-MM-DD HH:MM:SS"
    sheet["C2"] = 45418.25
    sheet["C2"].number_format = "General"
    book.save(path)
    return path


def bench_frames(n_rows: int, seed: int = 20261123) -> tuple[pl.DataFrame, pl.DataFrame]:
    """1 id + 13 integer + 6 string columns. One percent of ids differ in n00."""
    del seed  # The hash seeds below are the fixed generator; the argument documents the contract.
    frame = pl.select(pl.int_range(0, n_rows, dtype=pl.Int64).alias("id")).with_columns(
        [(pl.col("id").hash(seed=index) % 1_000_000).alias(f"n{index:02d}") for index in range(13)]
        + [
            pl.col("id").hash(seed=50 + index).cast(pl.Utf8).alias(f"s{index:02d}")
            for index in range(6)
        ]
    )
    changed = frame.with_columns(
        pl.when(pl.col("id") % 100 == 0)
        .then(pl.col("n00") + 1)
        .otherwise(pl.col("n00"))
        .alias("n00")
    )
    return frame, changed
