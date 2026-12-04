"""Float equality, tolerance, and IEEE-754 ulp distance.

ULP distance maps bits to an ordered integer. A negative value ``x`` becomes
``INT_MIN - bits`` at that width, which puts -0 and +0 zero ulps apart.
f32 distances are counted on the f32 bits and are never computed after an
upcast to f64.
"""

from __future__ import annotations

from decimal import Decimal

import polars as pl

from datadiff.model import Tolerance

_F64_NAN = 0x7FF8000000000000
_F32_NAN = 0x7FC00000
_F64_NEG0 = 1 << 63
_F32_NEG0 = 1 << 31


def canonical_bits(column: str, kind: str, *, signed_zero: bool) -> pl.Expr:
    """Join/hash bits. NaNs share one payload. Null becomes 0 (paired with a null flag)."""
    value = pl.col(column)
    if kind == "f64":
        bits = value.reinterpret(dtype=pl.UInt64)
        nan_bits = pl.lit(_F64_NAN, dtype=pl.UInt64)
        neg0 = pl.lit(_F64_NEG0, dtype=pl.UInt64)
        zero = pl.lit(0, dtype=pl.UInt64)
    else:
        bits = value.reinterpret(dtype=pl.UInt32).cast(pl.UInt64)
        nan_bits = pl.lit(_F32_NAN, dtype=pl.UInt64)
        neg0 = pl.lit(_F32_NEG0, dtype=pl.UInt64)
        zero = pl.lit(0, dtype=pl.UInt64)
    is_nan = value.is_nan().fill_null(False)
    bits = pl.when(is_nan).then(nan_bits).otherwise(bits)
    if not signed_zero:
        bits = pl.when(bits == neg0).then(zero).otherwise(bits)
    return pl.when(value.is_null()).then(zero).otherwise(bits)


def ulp_distance(left: pl.Expr, right: pl.Expr, kind: str) -> pl.Expr:
    if kind == "f32":
        return _distance32(left, right)
    return _distance64(left, right)


def _distance64(left: pl.Expr, right: pl.Expr) -> pl.Expr:
    def ordered(expr: pl.Expr) -> pl.Expr:
        signed = expr.reinterpret(dtype=pl.Int64)
        int_min = pl.lit(-9223372036854775808, dtype=pl.Int64)
        return pl.when(signed < 0).then(int_min - signed).otherwise(signed)

    left_u = ordered(left).reinterpret(dtype=pl.UInt64) ^ pl.lit(_F64_NEG0, dtype=pl.UInt64)
    right_u = ordered(right).reinterpret(dtype=pl.UInt64) ^ pl.lit(_F64_NEG0, dtype=pl.UInt64)
    return pl.when(left_u >= right_u).then(left_u - right_u).otherwise(right_u - left_u)


def _distance32(left: pl.Expr, right: pl.Expr) -> pl.Expr:
    def ordered(expr: pl.Expr) -> pl.Expr:
        signed = expr.reinterpret(dtype=pl.Int32)
        int_min = pl.lit(-2147483648, dtype=pl.Int32)
        return pl.when(signed < 0).then(int_min - signed).otherwise(signed)

    left_u = ordered(left).reinterpret(dtype=pl.UInt32).cast(pl.UInt64) ^ pl.lit(
        _F32_NEG0, dtype=pl.UInt64
    )
    right_u = ordered(right).reinterpret(dtype=pl.UInt32).cast(pl.UInt64) ^ pl.lit(
        _F32_NEG0, dtype=pl.UInt64
    )
    return pl.when(left_u >= right_u).then(left_u - right_u).otherwise(right_u - left_u)


def equal_expr(
    left: str,
    right: str,
    kind: str,
    tols: tuple[Tolerance, ...],
    *,
    signed_zero: bool,
    nan_unequal: bool,
) -> pl.Expr:
    """True when the two cells compare equal under datadiff rules."""
    if _is_float(kind):
        return _float_equal(
            left, right, kind, tols, signed_zero=signed_zero, nan_unequal=nan_unequal
        )
    if _is_decimal(kind):
        return _decimal_equal(left, right, tols)
    if tols and _is_int(kind):
        return _int_equal(left, right, tols)
    return pl.col(left).eq_missing(pl.col(right))


def _float_equal(
    left: str,
    right: str,
    kind: str,
    tols: tuple[Tolerance, ...],
    *,
    signed_zero: bool,
    nan_unequal: bool,
) -> pl.Expr:
    left_v = pl.col(left)
    right_v = pl.col(right)
    both_null = left_v.is_null() & right_v.is_null()
    either_null = left_v.is_null() | right_v.is_null()
    left_nan = left_v.is_nan().fill_null(False)
    right_nan = right_v.is_nan().fill_null(False)
    any_nan = left_nan | right_nan
    any_inf = left_v.is_infinite().fill_null(False) | right_v.is_infinite().fill_null(False)
    exact = left_v.eq_missing(right_v)
    if signed_zero:
        exact = exact & ~_neg_zero_mismatch(left_v, right_v, kind)
    if nan_unequal:
        exact = exact & ~(left_nan & right_nan)
    if not tols:
        return exact
    finite = (~either_null) & (~any_nan) & (~any_inf)
    diff = (left_v - right_v).abs()
    passed = pl.lit(False)
    for tol in tols:
        if tol.mode == "abs":
            passed = passed | (diff <= float(tol.value))
        elif tol.mode == "rel":
            denom = pl.max_horizontal(left_v.abs(), right_v.abs())
            passed = passed | (diff <= float(tol.value) * denom)
        elif tol.mode == "ulp":
            passed = passed | (ulp_distance(left_v, right_v, kind) <= int(tol.value))
    return both_null | ((exact | passed) & finite) | (exact & ~either_null & ~finite)


def _neg_zero_mismatch(left: pl.Expr, right: pl.Expr, kind: str) -> pl.Expr:
    if kind == "f64":
        left_bits = left.reinterpret(dtype=pl.UInt64)
        right_bits = right.reinterpret(dtype=pl.UInt64)
        neg0 = pl.lit(_F64_NEG0, dtype=pl.UInt64)
    else:
        left_bits = left.reinterpret(dtype=pl.UInt32).cast(pl.UInt64)
        right_bits = right.reinterpret(dtype=pl.UInt32).cast(pl.UInt64)
        neg0 = pl.lit(_F32_NEG0, dtype=pl.UInt64)
    left_neg0 = (left_bits == neg0).fill_null(False)
    right_neg0 = (right_bits == neg0).fill_null(False)
    return left_neg0 != right_neg0


def _int_equal(left: str, right: str, tols: tuple[Tolerance, ...]) -> pl.Expr:
    left_v = pl.col(left)
    right_v = pl.col(right)
    both_null = left_v.is_null() & right_v.is_null()
    either_null = left_v.is_null() | right_v.is_null()
    left_d = left_v.cast(pl.Decimal(38, 0))
    right_d = right_v.cast(pl.Decimal(38, 0))
    diff = (left_d - right_d).abs()
    exact = left_v.eq_missing(right_v)
    passed = pl.lit(False)
    for tol in tols:
        if tol.mode == "abs":
            passed = passed | (diff <= pl.lit(Decimal(tol.value)))
        elif tol.mode == "rel":
            denom = pl.max_horizontal(left_d.abs(), right_d.abs())
            passed = passed | (diff <= pl.lit(Decimal(tol.value)) * denom)
    finite = ~either_null
    return both_null | (finite & (exact | passed))


def _decimal_equal(left: str, right: str, tols: tuple[Tolerance, ...]) -> pl.Expr:
    left_key = pl.col(f"__ceq_{left}")
    right_key = pl.col(f"__ceq_{right}")
    exact = left_key.eq_missing(right_key)
    if not tols:
        return exact
    both_null = left_key.is_null() & right_key.is_null()
    either_null = left_key.is_null() | right_key.is_null()
    left_d = left_key.cast(pl.Decimal(38, 18), strict=False)
    right_d = right_key.cast(pl.Decimal(38, 18), strict=False)
    diff = (left_d - right_d).abs()
    passed = pl.lit(False)
    for tol in tols:
        if tol.mode == "abs":
            passed = passed | (diff <= pl.lit(Decimal(tol.value)))
        elif tol.mode == "rel":
            denom = pl.max_horizontal(left_d.abs(), right_d.abs())
            passed = passed | (diff <= pl.lit(Decimal(tol.value)) * denom)
    finite = ~either_null
    return both_null | (finite & (exact | passed))


def _is_float(kind: str) -> bool:
    return kind in {"f32", "f64"}


def _is_int(kind: str) -> bool:
    return kind in {"i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64"}


def _is_decimal(kind: str) -> bool:
    return kind == "dec" or kind.startswith("dec:")
