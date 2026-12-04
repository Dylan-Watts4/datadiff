"""Mapping, coercion, string rules, and CSV null tokens.

Order, matching the pipeline in the spec: rename columns, drop ignored ones,
coerce, then trim / collapse / case. NFC is applied only to columns that
receive one of those string rules. CSV null tokens are applied again after
trimming so a field that becomes ``NA`` is still null. Parquet and XLSX keep
their native nulls.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

import polars as pl

from datadiff.errors import DatadiffError
from datadiff.hashing import format_float
from datadiff.io import LoadedTable
from datadiff.kinds import initial_kinds, is_numeric, user_columns
from datadiff.model import Options, Tolerance

_NUMERIC = {"i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64", "f32", "f64"}


def prepare(
    left: LoadedTable, right: LoadedTable, options: Options
) -> tuple[LoadedTable, LoadedTable]:
    """Return tables that share comparison names and post-coercion kinds."""
    right_frame = _apply_map(right.frame, options)
    _require_columns(left.frame, right_frame, options, left.path, right.path)
    left_frame = _drop_ignored(left.frame, options)
    right_frame = _drop_ignored(right_frame, options)
    left_kinds = initial_kinds(left_frame)
    right_kinds = initial_kinds(right_frame)
    left_frame, left_kinds = _coerce(left_frame, left_kinds, options)
    right_frame, right_kinds = _coerce(right_frame, right_kinds, options)
    left_frame = _strings(left_frame, left_kinds, options)
    right_frame = _strings(right_frame, right_kinds, options)
    if left.format == "csv":
        left_frame = _renull(left_frame, left_kinds, options)
    if right.format == "csv":
        right_frame = _renull(right_frame, right_kinds, options)
    _check_tolerances(left_kinds, right_kinds, options)
    return (
        LoadedTable(
            left_frame, left_kinds, left.sha256, left.format, left.sheet, left.path, left.size
        ),
        LoadedTable(
            right_frame,
            right_kinds,
            right.sha256,
            right.format,
            right.sheet,
            right.path,
            right.size,
        ),
    )


def effective_tolerances(kind: str, column: str, options: Options) -> tuple[Tolerance, ...]:
    """Tolerances that apply to a compared column. Explicit column rules replace the global list."""
    explicit = dict(options.tolerance_columns)
    chosen = explicit[column] if column in explicit else options.tolerance
    if not chosen:
        return ()
    applicable: list[Tolerance] = []
    for tol in chosen:
        if tol.mode == "ulp" and kind not in {"f32", "f64"}:
            continue
        if tol.mode in {"abs", "rel"} and not _numeric_kind(kind):
            continue
        applicable.append(tol)
    if column in explicit and not applicable:
        raise DatadiffError(
            "DD010",
            f"--tol-col {column} does not apply to type {kind}",
        )
    return tuple(applicable)


def _apply_map(frame: pl.DataFrame, options: Options) -> pl.DataFrame:
    if not options.map:
        return frame
    rename: dict[str, str] = {}
    for left_name, right_name in options.map:
        if right_name not in frame.columns:
            raise DatadiffError("DD010", f"--map source column {right_name!r} is not on the right")
        if left_name in frame.columns and left_name != right_name:
            raise DatadiffError(
                "DD010",
                f"--map destination {left_name!r} already exists on the right",
            )
        if left_name in rename.values():
            raise DatadiffError("DD010", f"--map repeats destination {left_name!r}")
        rename[right_name] = left_name
    return frame.rename(rename)


def _require_columns(
    left: pl.DataFrame,
    right: pl.DataFrame,
    options: Options,
    left_path: str,
    right_path: str,
) -> None:
    for key in options.keys:
        if key not in user_columns(left):
            raise DatadiffError("DD003", f"key column {key!r} is missing on the left ({left_path})")
        if key not in user_columns(right):
            raise DatadiffError(
                "DD003", f"key column {key!r} is missing on the right ({right_path})"
            )
    known = set(user_columns(left)) | set(user_columns(right))
    for name in options.ignore:
        if name not in known:
            raise DatadiffError("DD010", f"--ignore column {name!r} is on neither input")
    for name, _target in options.coerce:
        if name not in known:
            raise DatadiffError("DD010", f"--coerce column {name!r} is on neither input")
    if options.ignore_case is not None and options.ignore_case != ("*",):
        for name in options.ignore_case:
            if name not in known:
                raise DatadiffError("DD010", f"--ignore-case column {name!r} is on neither input")


def _drop_ignored(frame: pl.DataFrame, options: Options) -> pl.DataFrame:
    drop = [name for name in options.ignore if name in frame.columns]
    if not drop:
        return frame
    return frame.drop(drop)


def _coerce(
    frame: pl.DataFrame, kinds: dict[str, str], options: Options
) -> tuple[pl.DataFrame, dict[str, str]]:
    updated = dict(kinds)
    for column, target in options.coerce:
        if column not in frame.columns:
            continue
        frame, kind = _coerce_column(frame, column, updated[column], target)
        updated[column] = kind
    return frame, updated


def _coerce_column(
    frame: pl.DataFrame, column: str, kind: str, target: str
) -> tuple[pl.DataFrame, str]:
    if target == "str":
        return _coerce_string(frame, column, kind), "str"
    if target == "int":
        return _coerce_int(frame, column, kind), "i64"
    if target == "float":
        return _coerce_float(frame, column), "f64"
    if target == "decimal":
        return _coerce_decimal(frame, column, kind), "dec"
    if target == "date":
        return _coerce_date(frame, column, kind), "date"
    if target == "datetime":
        return _coerce_datetime(frame, column, kind), "datetime"
    raise DatadiffError("DD010", f"unknown coerce type {target!r}")


def _coerce_string(frame: pl.DataFrame, column: str, kind: str) -> pl.DataFrame:
    if kind == "str":
        return frame

    def _one(value: object) -> str | None:
        if value is None:
            return None
        if kind in {"f32", "f64"} and isinstance(value, float):
            return format_float(value)
        return str(value)

    return frame.with_columns(
        pl.col(column).map_elements(_one, return_dtype=pl.String).alias(column)
    )


def _coerce_int(frame: pl.DataFrame, column: str, kind: str) -> pl.DataFrame:
    if kind in {"i8", "i16", "i32", "i64"}:
        return frame.with_columns(pl.col(column).cast(pl.Int64))
    parsed = pl.col(column).cast(pl.Int64, strict=False)
    if kind in {"f32", "f64"}:
        as_int = parsed
        bad = pl.col(column).is_not_null() & (
            pl.col(column).is_nan().fill_null(False)
            | pl.col(column).is_infinite().fill_null(False)
            | as_int.is_null()
            | (as_int.cast(pl.Float64) != pl.col(column))
        )
    else:
        text = pl.col(column).cast(pl.String)
        bad = pl.col(column).is_not_null() & (parsed.is_null() | text.str.contains(r"[.eE]"))
    _raise_if_any(frame, column, "int", bad)
    return frame.with_columns(parsed.alias(column))


def _coerce_float(frame: pl.DataFrame, column: str) -> pl.DataFrame:
    parsed = pl.col(column).cast(pl.Float64, strict=False)
    bad = pl.col(column).is_not_null() & parsed.is_null()
    _raise_if_any(frame, column, "float", bad)
    return frame.with_columns(parsed.alias(column))


def _coerce_decimal(frame: pl.DataFrame, column: str, kind: str) -> pl.DataFrame:
    def _one(value: object) -> str | None:
        if value is None:
            return None
        try:
            if isinstance(value, Decimal):
                number = value
            elif isinstance(value, float):
                if value != value or value in {float("inf"), float("-inf")}:
                    return None
                number = Decimal(str(value))
            else:
                number = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            return None
        if not number.is_finite():
            return None
        return format(number, "f")

    converted = pl.col(column).map_elements(_one, return_dtype=pl.String)
    bad = pl.col(column).is_not_null() & converted.is_null()
    _raise_if_any(frame, column, "decimal", bad)
    del kind
    return frame.with_columns(converted.alias(column))


def _coerce_date(frame: pl.DataFrame, column: str, kind: str) -> pl.DataFrame:
    if kind == "date":
        return frame
    if kind.startswith("datetime"):
        return frame.with_columns(pl.col(column).cast(pl.Date))
    parsed = pl.col(column).cast(pl.String).str.to_date("%Y-%m-%d", strict=False)
    bad = pl.col(column).is_not_null() & parsed.is_null()
    _raise_if_any(frame, column, "date", bad)
    return frame.with_columns(parsed.alias(column))


def _coerce_datetime(frame: pl.DataFrame, column: str, kind: str) -> pl.DataFrame:
    if kind.startswith("datetime"):
        return frame
    if kind == "date":
        return frame.with_columns(pl.col(column).cast(pl.Datetime(time_unit="us")))
    parsed = pl.col(column).cast(pl.String).str.to_datetime(strict=False)
    bad = pl.col(column).is_not_null() & parsed.is_null()
    _raise_if_any(frame, column, "datetime", bad)
    return frame.with_columns(parsed.alias(column))


def _raise_if_any(frame: pl.DataFrame, column: str, target: str, bad: pl.Expr) -> None:
    rows = frame.filter(bad).select(pl.col("__row")).head(20).get_column("__row").to_list()
    if rows:
        shown = ", ".join(str(int(row)) for row in rows)
        raise DatadiffError(
            "DD006",
            f"coercion of {column!r} to {target} failed",
            [f"data_rows={shown}"],
        )


def _strings(frame: pl.DataFrame, kinds: dict[str, str], options: Options) -> pl.DataFrame:
    expressions: list[pl.Expr] = []
    for column, kind in kinds.items():
        if kind != "str" or column not in frame.columns:
            continue
        plan = _string_plan(column, options, is_key=column in options.keys)
        if plan is None:
            continue
        _nfc, trim, collapse, lower = plan
        expr = pl.col(column)
        if _nfc:
            expr = expr.str.normalize("NFC")
        if trim:
            expr = expr.str.strip_chars()
        if collapse:
            expr = expr.str.replace_all(r"\s+", " ")
        if lower:
            expr = expr.str.to_lowercase()
        expressions.append(expr.alias(column))
    if not expressions:
        return frame
    return frame.with_columns(expressions)


def _string_plan(
    column: str, options: Options, *, is_key: bool
) -> tuple[bool, bool, bool, bool] | None:
    trim = options.trim or (is_key and "trim" in options.key_normalise)
    lower = is_key and "case" in options.key_normalise
    if options.ignore_case is not None and (
        options.ignore_case == ("*",) or column in options.ignore_case
    ):
        lower = True
    collapse = options.collapse_ws
    if not (trim or lower or collapse):
        return None
    return True, trim, collapse, lower


def _renull(frame: pl.DataFrame, kinds: dict[str, str], options: Options) -> pl.DataFrame:
    if not options.null_tokens:
        return frame
    expressions: list[pl.Expr] = []
    for column, kind in kinds.items():
        if kind != "str":
            continue
        expr = pl.col(column)
        for token in options.null_tokens:
            expr = pl.when(expr == token).then(pl.lit(None, dtype=pl.String)).otherwise(expr)
        expressions.append(expr.alias(column))
    if not expressions:
        return frame
    return frame.with_columns(expressions)


def _check_tolerances(left: dict[str, str], right: dict[str, str], options: Options) -> None:
    for column, _tols in options.tolerance_columns:
        if column not in left and column not in right:
            raise DatadiffError("DD010", f"--tol-col column {column!r} is on neither input")
        kind = left.get(column) or right.get(column) or "null"
        if not is_numeric(kind) and not _numeric_kind(kind):
            raise DatadiffError("DD010", f"--tol-col {column} does not apply to type {kind}")
        effective_tolerances(kind, column, options)


def _numeric_kind(kind: str) -> bool:
    base = kind.split(":", 1)[0]
    return base in _NUMERIC or base == "dec" or kind.startswith("dec:")
