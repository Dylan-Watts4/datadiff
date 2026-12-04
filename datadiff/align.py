"""Schema status and lossless casts performed before the join.

A zero-row input does not assert column types (a header-only CSV is otherwise
typed as string). A Null dtype does not assert a type either. int64 and float64
share a compare type only when every integer satisfies ``|int| <= 2^53``;
otherwise the cast is DD006. Strings are never cast to numbers implicitly.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from datadiff.errors import DatadiffError
from datadiff.kinds import FLOATS, INTEGERS, SIGNED, UNSIGNED, is_nonasserting, polars_dtype

_INT_LIMIT = 2**53


@dataclass(frozen=True)
class ColumnPlan:
    name: str
    role: str
    left_type: str | None
    right_type: str | None
    compare_kind: str | None
    status: str

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "role": self.role,
            "left_type": self.left_type,
            "right_type": self.right_type,
            "compare_type": self.compare_kind,
            "status": self.status,
        }


def align(
    left: pl.DataFrame,
    right: pl.DataFrame,
    left_kinds: dict[str, str],
    right_kinds: dict[str, str],
    keys: tuple[str, ...],
) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, str], list[ColumnPlan]]:
    left_present = _declared_types(left, left_kinds)
    right_present = _declared_types(right, right_kinds)
    order = _column_order(left, right, keys)
    plans: list[ColumnPlan] = []
    compare_kinds: dict[str, str] = {}
    for name in order:
        role = "key" if name in keys else "value"
        in_left = name in left_present
        in_right = name in right_present
        if role == "key" and not (in_left and in_right):
            side = "left" if not in_left else "right"
            raise DatadiffError("DD003", f"key column {name!r} is missing on the {side}")
        if not in_left:
            plans.append(ColumnPlan(name, role, None, right_present[name], None, "added"))
            continue
        if not in_right:
            plans.append(ColumnPlan(name, role, left_present[name], None, None, "removed"))
            continue
        status, compare_kind = _decide(
            name,
            role,
            left_present[name],
            right_present[name],
            left,
            right,
        )
        plans.append(
            ColumnPlan(name, role, left_present[name], right_present[name], compare_kind, status)
        )
        if compare_kind is not None:
            compare_kinds[name] = compare_kind
            left = _cast_to(left, name, left_present[name], compare_kind)
            right = _cast_to(right, name, right_present[name], compare_kind)
    keep = [
        "__row",
        *keys,
        *[plan.name for plan in plans if plan.compare_kind and plan.role == "value"],
    ]
    left_keep = [name for name in keep if name in left.columns]
    right_keep = [name for name in keep if name in right.columns]
    return left.select(left_keep), right.select(right_keep), compare_kinds, plans


def _declared_types(frame: pl.DataFrame, kinds: dict[str, str]) -> dict[str, str | None]:
    if frame.height == 0:
        return {name: None for name in kinds}
    declared: dict[str, str | None] = {}
    for name, kind in kinds.items():
        declared[name] = None if is_nonasserting(kind) else kind
    return declared


def _column_order(left: pl.DataFrame, right: pl.DataFrame, keys: tuple[str, ...]) -> list[str]:
    ordered = list(keys)
    for frame in (left, right):
        for name in frame.columns:
            if name.startswith("__") or name in ordered:
                continue
            ordered.append(name)
    return ordered


def _decide(
    name: str,
    role: str,
    left_kind: str | None,
    right_kind: str | None,
    left: pl.DataFrame,
    right: pl.DataFrame,
) -> tuple[str, str | None]:
    if is_nonasserting(left_kind) and is_nonasserting(right_kind):
        return "unchanged", "null"
    if is_nonasserting(left_kind):
        return "unchanged", right_kind
    if is_nonasserting(right_kind):
        return "unchanged", left_kind
    assert left_kind is not None and right_kind is not None
    if left_kind == right_kind:
        return "unchanged", _compare_name(left_kind)
    if _is_dec(left_kind) and _is_dec(right_kind):
        return "type_changed", "dec"
    if left_kind in INTEGERS and right_kind in INTEGERS:
        target = _common_int(name, role, left_kind, right_kind, left, right)
        if target is None:
            _fail_if_key(role, name, left_kind, right_kind)
            return "type_changed", None
        status = "unchanged" if target == left_kind == right_kind else "type_changed"
        return status, target
    if _is_float_pair(left_kind, right_kind):
        _require_int_fits(name, left_kind, left, right_kind, right)
        return "type_changed", "f64"
    if {left_kind, right_kind} <= FLOATS:
        return "type_changed", "f64"
    _fail_if_key(role, name, left_kind, right_kind)
    return "type_changed", None


def _compare_name(kind: str) -> str:
    if _is_dec(kind):
        return "dec"
    return kind


def _is_dec(kind: str) -> bool:
    return kind == "dec" or kind.startswith("dec:")


def _is_float_pair(left_kind: str, right_kind: str) -> bool:
    kinds = {left_kind, right_kind}
    return bool(kinds & INTEGERS) and bool(kinds & FLOATS)


def _common_int(
    name: str,
    role: str,
    left_kind: str,
    right_kind: str,
    left: pl.DataFrame,
    right: pl.DataFrame,
) -> str | None:
    if left_kind in SIGNED and right_kind in SIGNED:
        return left_kind if SIGNED[left_kind] >= SIGNED[right_kind] else right_kind
    if left_kind in UNSIGNED and right_kind in UNSIGNED:
        return left_kind if UNSIGNED[left_kind] >= UNSIGNED[right_kind] else right_kind
    if _fits_i64(left, name, left_kind) and _fits_i64(right, name, right_kind):
        return "i64"
    _fail_if_key(role, name, left_kind, right_kind)
    return None


def _fits_i64(frame: pl.DataFrame, column: str, kind: str) -> bool:
    if frame.height == 0 or column not in frame.columns:
        return True
    if kind in SIGNED:
        return True
    maximum = frame.select(pl.col(column).max()).item()
    if maximum is None:
        return True
    return int(maximum) <= 9223372036854775807


def _require_int_fits(
    name: str,
    left_kind: str,
    left: pl.DataFrame,
    right_kind: str,
    right: pl.DataFrame,
) -> None:
    for kind, frame in ((left_kind, left), (right_kind, right)):
        if kind not in INTEGERS:
            continue
        if frame.height == 0 or name not in frame.columns:
            continue
        maximum = frame.select(pl.col(name).abs().max()).item()
        if maximum is not None and int(maximum) > _INT_LIMIT:
            raise DatadiffError(
                "DD006",
                f"column {name!r} cannot cast int to float: |int| exceeds 2^53",
            )


def _fail_if_key(role: str, name: str, left_kind: str, right_kind: str) -> None:
    if role == "key":
        raise DatadiffError(
            "DD006",
            f"key column {name!r} cannot be compared ({left_kind} vs {right_kind})",
        )


def _cast_to(frame: pl.DataFrame, column: str, source: str | None, target: str) -> pl.DataFrame:
    if column not in frame.columns:
        return frame
    if target == "dec":
        return frame
    if target == "null":
        return frame
    if source == target:
        return frame
    if target.startswith("datetime"):
        dtype = polars_dtype(target)
    else:
        dtype = polars_dtype(target if target != "dec" else "str")
    return frame.with_columns(pl.col(column).cast(dtype).alias(column))
