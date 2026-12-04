"""Column-type names used in the schema and the value encoding."""

from __future__ import annotations

import polars as pl

from datadiff.errors import DatadiffError

SIGNED = {"i8": 8, "i16": 16, "i32": 32, "i64": 64}
UNSIGNED = {"u8": 8, "u16": 16, "u32": 32, "u64": 64}
INTEGERS = set(SIGNED) | set(UNSIGNED)
FLOATS = {"f32", "f64"}

_DTYPES: dict[str, pl.DataType] = {
    "i8": pl.Int8(),
    "i16": pl.Int16(),
    "i32": pl.Int32(),
    "i64": pl.Int64(),
    "u8": pl.UInt8(),
    "u16": pl.UInt16(),
    "u32": pl.UInt32(),
    "u64": pl.UInt64(),
    "f32": pl.Float32(),
    "f64": pl.Float64(),
    "bool": pl.Boolean(),
    "str": pl.String(),
    "date": pl.Date(),
    "time": pl.Time(),
    "bytes": pl.Binary(),
    "null": pl.Null(),
}


def dtype_name(dtype: pl.DataType) -> str:
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone:
            return f"datetime[{dtype.time_zone}]"
        return "datetime"
    if isinstance(dtype, pl.Decimal):
        return f"dec:{dtype.scale}"
    if isinstance(dtype, (pl.Categorical, pl.Enum)):
        return "str"
    if dtype == pl.Null:
        return "null"
    if dtype == pl.Boolean:
        return "bool"
    if dtype == pl.Int8:
        return "i8"
    if dtype == pl.Int16:
        return "i16"
    if dtype == pl.Int32:
        return "i32"
    if dtype == pl.Int64:
        return "i64"
    if dtype == pl.UInt8:
        return "u8"
    if dtype == pl.UInt16:
        return "u16"
    if dtype == pl.UInt32:
        return "u32"
    if dtype == pl.UInt64:
        return "u64"
    if dtype == pl.Float32:
        return "f32"
    if dtype == pl.Float64:
        return "f64"
    if dtype == pl.String:
        return "str"
    if dtype == pl.Date:
        return "date"
    if dtype == pl.Time:
        return "time"
    if dtype == pl.Binary:
        return "bytes"
    raise DatadiffError("DD002", f"unsupported column type {dtype}")


def polars_dtype(kind: str) -> pl.DataType:
    if kind in _DTYPES:
        return _DTYPES[kind]
    if kind.startswith("dec:"):
        return pl.Decimal(38, int(kind.split(":", 1)[1]))
    if kind == "datetime" or kind.startswith("datetime["):
        zone = None
        if kind.startswith("datetime[") and kind.endswith("]"):
            zone = kind[len("datetime[") : -1]
        return pl.Datetime(time_unit="us", time_zone=zone)
    raise DatadiffError("DD002", f"unsupported column type {kind}")


def is_numeric(kind: str | None) -> bool:
    if kind is None:
        return False
    base = kind.split(":", 1)[0]
    return base in INTEGERS or base in FLOATS or base == "dec" or kind.startswith("dec:")


def is_float(kind: str | None) -> bool:
    return kind in FLOATS


def is_nonasserting(kind: str | None) -> bool:
    """A side with no rows, or a Null dtype, does not declare a column type."""
    return kind is None or kind == "null"


def initial_kinds(frame: pl.DataFrame) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for name, dtype in zip(frame.columns, frame.dtypes, strict=True):
        if name.startswith("__"):
            continue
        kinds[name] = dtype_name(dtype)
    return kinds


def user_columns(frame: pl.DataFrame) -> list[str]:
    return [name for name in frame.columns if not name.startswith("__")]
