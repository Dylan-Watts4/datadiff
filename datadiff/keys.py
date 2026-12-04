"""Duplicate and null keys.

Join keys are not the raw columns. Floats use canonical IEEE bits (NaNs share
one payload; -0 matches +0 unless --signed-zero). Nulls use an explicit flag
so they match each other only when --null-key-as-value is set, and a null never
collides with a real value.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from datadiff.errors import DatadiffError
from datadiff.floatcmp import canonical_bits
from datadiff.hashing import encode_value, key_bytes
from datadiff.kinds import INTEGERS
from datadiff.model import Options


@dataclass
class KeyPrep:
    frame: pl.DataFrame
    join_columns: list[str]
    dropped: int
    duplicates: list[dict[str, object]]


def prepare_keys(
    frame: pl.DataFrame, keys: tuple[str, ...], kinds: dict[str, str], options: Options, side: str
) -> KeyPrep:
    _reject_null_keys(frame, keys, options, side)
    keyed, join_columns = _attach_join_keys(frame, keys, kinds, signed_zero=options.signed_zero)
    duplicates, grouped = _duplicate_rows(keyed, keys, join_columns, kinds, options)
    dropped = 0
    if duplicates:
        if options.allow_dup_keys != "first":
            _raise_duplicates(side, duplicates)
        for item in duplicates:
            count = item["count"]
            if isinstance(count, int):
                dropped += count - 1
        keyed = keyed.sort("__row").unique(subset=join_columns, keep="first", maintain_order=True)
    del grouped
    return KeyPrep(
        keyed, join_columns, dropped, duplicates if options.allow_dup_keys == "first" else []
    )


def _reject_null_keys(
    frame: pl.DataFrame, keys: tuple[str, ...], options: Options, side: str
) -> None:
    if options.null_key_as_value or frame.height == 0:
        return
    mask = pl.any_horizontal([pl.col(key).is_null() for key in keys])
    rows = frame.filter(mask).select(pl.col("__row")).head(50).get_column("__row").to_list()
    if not rows:
        return
    total = frame.filter(mask).height
    shown = ", ".join(str(int(row)) for row in rows)
    extra = "" if total <= len(rows) else f" (showing {len(rows)} of {total})"
    raise DatadiffError(
        "DD005",
        f"null key on the {side}",
        [f"data_rows={shown}{extra}"],
    )


def _attach_join_keys(
    frame: pl.DataFrame,
    keys: tuple[str, ...],
    kinds: dict[str, str],
    *,
    signed_zero: bool,
) -> tuple[pl.DataFrame, list[str]]:
    expressions: list[pl.Expr] = []
    names: list[str] = []
    for index, key in enumerate(keys):
        null_name = f"__jn_{index}"
        value_name = f"__jk_{index}"
        names.extend([null_name, value_name])
        expressions.append(pl.col(key).is_null().alias(null_name))
        expressions.append(_join_value(key, kinds[key], signed_zero=signed_zero).alias(value_name))
    return frame.with_columns(expressions), names


def _join_value(key: str, kind: str, *, signed_zero: bool) -> pl.Expr:
    if kind in {"f32", "f64"}:
        return canonical_bits(key, kind, signed_zero=signed_zero)
    if kind == "dec" or kind.startswith("dec"):
        return pl.col(f"__ceq_{key}").fill_null("")
    if kind == "null":
        return pl.lit(0, dtype=pl.Int64)
    if kind in INTEGERS:
        return pl.col(key).fill_null(0)
    if kind == "bool":
        return pl.col(key).fill_null(False)
    if kind in {"str", "bytes"}:
        return pl.col(key).fill_null(b"" if kind == "bytes" else "")
    return pl.col(key).cast(pl.String).fill_null("")


def _duplicate_rows(
    frame: pl.DataFrame,
    keys: tuple[str, ...],
    join_columns: list[str],
    kinds: dict[str, str],
    options: Options,
) -> tuple[list[dict[str, object]], pl.DataFrame]:
    if frame.height == 0:
        return [], frame.clear()
    # Group only keys that occur more than once. A full group_by builds a row
    # list for every key, which is the whole table when keys are unique.
    duplicated = frame.filter(pl.struct(join_columns).is_duplicated())
    if duplicated.height == 0:
        return [], duplicated.clear()
    grouped = (
        duplicated.sort("__row")
        .group_by(join_columns, maintain_order=True)
        .agg(
            pl.col("__row").sort().alias("rows"),
            pl.len().alias("n"),
            *[pl.col(key).first().alias(key) for key in keys],
        )
        .filter(pl.col("n") > 1)
    )
    records: list[tuple[bytes, dict[str, object]]] = []
    for row in grouped.iter_rows(named=True):
        values = [(row[key], kinds[key]) for key in keys]
        encoded = {key: encode_value(row[key], kinds[key]) for key in keys}
        data_rows = [int(item) for item in row["rows"]]
        record: dict[str, object] = {
            "key": encoded,
            "count": int(row["n"]),
            "kept_data_row": data_rows[0],
            "data_rows": data_rows,
        }
        records.append((key_bytes(values, signed_zero=options.signed_zero), record))
    records.sort(key=lambda item: item[0])
    return [record for _, record in records], grouped


def _raise_duplicates(side: str, duplicates: list[dict[str, object]]) -> None:
    details: list[str] = []
    for record in duplicates[:100]:
        key = record["key"]
        assert isinstance(key, dict)
        rendered = ", ".join(f"{name}={_plain(value)}" for name, value in key.items())
        rows = record["data_rows"]
        details.append(f"side={side} key={rendered} data_rows={rows}")
    if len(duplicates) > 100:
        details.append(f"{len(duplicates) - 100} further duplicate keys not shown")
    raise DatadiffError("DD004", f"duplicate key on the {side}", details)


def _plain(encoded: object) -> str:
    if isinstance(encoded, list) and encoded:
        if encoded[0] == "null" or len(encoded) == 1:
            return "null"
        return str(encoded[1])
    return str(encoded)
