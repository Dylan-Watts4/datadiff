"""Keyed diff: hash join or partitioned spill, then a two-phase compare.

The 64-bit row hash is only a shortcut. A row is emitted only after a real
cell comparison, so a hash collision cannot invent a difference. Tolerance
columns, and float columns under --nan-unequal, are always compared and are
not part of the shortcut. --exact-compare skips the shortcut.

Each partition is sorted by canonical key bytes and the partitions are merged
with a k-way merge. The hash that chooses a partition is Polars' unstable
hash and is not written into the result.
"""

from __future__ import annotations

import gc
import heapq
import math
import os
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import polars as pl

from datadiff._version import ENGINE_VERSION, REPORT_FORMAT_VERSION
from datadiff.align import ColumnPlan, align
from datadiff.envelope import (
    TABLE_ENGINE,
    Report,
    VerifyResult,
    document_sha256,
    input_record,
    make_change,
    order_changes,
    register_verifier,
)
from datadiff.errors import DatadiffError
from datadiff.floatcmp import equal_expr, ulp_distance
from datadiff.hashing import encode_value, format_float, key_bytes
from datadiff.io import LoadedTable, load_table
from datadiff.keys import prepare_keys
from datadiff.kinds import FLOATS, INTEGERS, is_numeric
from datadiff.memory import parse_memory
from datadiff.model import (
    DiffResult,
    Options,
    Tolerance,
    fresh_result,
    options_from_dict,
    options_to_dict,
)
from datadiff.normalise import effective_tolerances, prepare

_ROW = "__row"
# Strings and bytes have no schema width. 32 bytes is a stand-in so --memory
# sees a wide table instead of a 16-byte key. Fixed-width columns use their
# storage size. The estimate is only the spill decision; it is not hashed.
_VARIABLE_WIDTH = 32
_ROW_HASH_WIDTH = 8


class _Profile:
    """Stderr stage timings. Off unless DATADIFF_PROFILE or --profile is set."""

    def __init__(self) -> None:
        flag = os.environ.get("DATADIFF_PROFILE", "").strip().lower()
        self.enabled = flag not in {"", "0", "false", "no"}
        self._last = time.perf_counter()

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        if self.enabled:
            print(f"datadiff profile\t{name}\t{now - self._last:.6f}", file=sys.stderr)
        self._last = now


@dataclass
class _Stat:
    max_abs: float | int | Decimal | None = None
    max_rel: float | None = None
    max_ulp: int | None = None


@dataclass
class _Part:
    added: list[tuple[bytes, dict[str, object]]]
    removed: list[tuple[bytes, dict[str, object]]]
    changed: list[tuple[bytes, dict[str, object]]]
    unchanged: int
    stats: dict[str, _Stat]


def run_diff(
    left_path: str,
    right_path: str,
    options: Options,
    *,
    memory: str = "25%",
    threads: int | None = None,
) -> tuple[DiffResult, dict[str, object]]:
    """Diff two local tables and return the hashed result plus the unhashed header."""
    options.validate()
    if threads is not None and threads < 1:
        raise DatadiffError("DD010", "--threads must be >= 1")
    started = time.perf_counter()
    profile = _Profile()
    left = load_table(left_path, options, "left")
    right = load_table(right_path, options, "right")
    read_done = time.perf_counter()
    profile.mark("read")
    return _diff_loaded(
        left,
        right,
        options,
        memory=memory,
        threads=threads,
        profile=profile,
        started=started,
        read_done=read_done,
        hash_document=True,
    )


def _diff_loaded(
    left: LoadedTable,
    right: LoadedTable,
    options: Options,
    *,
    memory: str,
    threads: int | None,
    profile: _Profile | None = None,
    started: float | None = None,
    read_done: float | None = None,
    hash_document: bool = True,
) -> tuple[DiffResult, dict[str, object]]:
    """Diff two tables that are already loaded.

    ``hash_document=False`` skips the report SHA-256. The benchmark's
    compare-only window uses that so the timed section is the diff itself.
    The public ``diff`` path always hashes.
    """
    if profile is None:
        profile = _Profile()
    if started is None:
        started = time.perf_counter()
    if read_done is None:
        read_done = started
    left, right = prepare(left, right, options)
    left_rows = left.frame.height
    right_rows = right.frame.height
    left_frame, right_frame, kinds, plans = align(
        left.frame, right.frame, left.kinds, right.kinds, options.keys
    )
    left_frame = _add_decimal_keys(left_frame, kinds)
    right_frame = _add_decimal_keys(right_frame, kinds)
    profile.mark("prepare")
    tolerances = {
        plan.name: effective_tolerances(kinds[plan.name], plan.name, options)
        for plan in plans
        if plan.compare_kind and plan.role == "value"
    }
    value_columns = [
        plan.name for plan in plans if plan.role == "value" and plan.compare_kind is not None
    ]
    left_keys = prepare_keys(left_frame, options.keys, kinds, options, "left")
    right_keys = prepare_keys(right_frame, options.keys, kinds, options, "right")
    profile.mark("keys")
    budget = parse_memory(memory)
    working, key_row = _working_set(
        left_keys.frame.height, right_keys.frame.height, kinds, options.keys
    )
    partitions = _choose_partitions(
        left_keys.frame.height, right_keys.frame.height, working, key_row, budget
    )
    left_ready = left_keys.frame.drop(_ROW, strict=False)
    right_ready = right_keys.frame.drop(_ROW, strict=False)
    if partitions == 1:
        part = _compare_frames(
            left_ready,
            right_ready,
            keys=options.keys,
            value_columns=value_columns,
            kinds=kinds,
            tolerances=tolerances,
            options=options,
            join_columns=left_keys.join_columns,
            profile=profile,
        )
        merged = part
    else:
        merged = _spill(
            left_ready,
            right_ready,
            partitions=partitions,
            keys=options.keys,
            value_columns=value_columns,
            kinds=kinds,
            tolerances=tolerances,
            options=options,
            join_columns=left_keys.join_columns,
            profile=profile,
        )
    compared = time.perf_counter()
    profile.mark("compare")
    canonical = _canonical(
        left=left,
        right=right,
        options=options,
        plans=plans,
        part=merged,
        left_rows=left_rows,
        right_rows=right_rows,
        dropped_left=left_keys.dropped,
        dropped_right=right_keys.dropped,
        duplicates_left=left_keys.duplicates,
        duplicates_right=right_keys.duplicates,
        kinds=kinds,
    )
    profile.mark("canonical")
    if hash_document:
        digest = document_sha256(canonical)
    else:
        digest = "0" * 64
    profile.mark("report_hash")
    pool = int(pl.thread_pool_size())
    result = fresh_result(canonical, digest, engine=TABLE_ENGINE)
    header: dict[str, object] = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paths": {"left": left.path, "right": right.path},
        "hostname": socket.gethostname(),
        "threads": {"requested": threads, "pool": pool},
        "memory": {"requested": memory, "bytes": budget},
        "partitions": partitions,
        "timings_s": {
            "read": round(read_done - started, 6),
            "compare": round(compared - read_done, 6),
            "total": round(time.perf_counter() - started, 6),
        },
        "engine_version": ENGINE_VERSION,
    }
    return result, header


def verify_table(report: Report, left: str, right: str) -> VerifyResult:
    """Re-run a table envelope and compare the stored hash and inputs."""
    canonical = report.canonical
    stored = report.sha256
    messages: list[str] = []
    embedded = document_sha256(canonical)
    if embedded != stored:
        messages.append(
            f"sha256 does not match the canonical document (report {stored}, canonical {embedded})"
        )
    options = options_from_dict(canonical.get("options"))
    result, _header = run_diff(left, right, options)
    inputs = canonical.get("inputs")
    new_inputs = result.canonical.get("inputs")
    if isinstance(inputs, dict) and isinstance(new_inputs, dict):
        for side in ("left", "right"):
            old_side = inputs.get(side)
            new_side = new_inputs.get(side)
            if isinstance(old_side, dict) and isinstance(new_side, dict):
                for field in ("sha256", "size", "format", "sheet"):
                    if old_side.get(field) != new_side.get(field):
                        messages.append(
                            f"input {side} {field} differs "
                            f"(report {old_side.get(field)}, file {new_side.get(field)})"
                        )
    if canonical.get("options") != result.canonical.get("options"):
        messages.append("options differ from the stored normalised options")
    if canonical.get("engine") != result.canonical.get("engine"):
        messages.append("engine differs from the recomputed envelope")
    if stored != result.sha256:
        messages.append(f"hash differs (report {stored}, recomputed {result.sha256})")
    if messages:
        return VerifyResult(False, "verify mismatch: " + "; ".join(messages), 1)
    return VerifyResult(True, f"verify ok {stored}", 0)


def register_table_verifier() -> None:
    """Register the table engine with the shared envelope verifier."""
    register_verifier(TABLE_ENGINE, verify_table)


def _canonical(
    *,
    left: LoadedTable,
    right: LoadedTable,
    options: Options,
    plans: list[ColumnPlan],
    part: _Part,
    left_rows: int,
    right_rows: int,
    dropped_left: int,
    dropped_right: int,
    duplicates_left: list[dict[str, object]],
    duplicates_right: list[dict[str, object]],
    kinds: dict[str, str],
) -> dict[str, object]:
    schema_changes = sum(1 for plan in plans if plan.status != "unchanged")
    added = len(part.added)
    removed = len(part.removed)
    changed = len(part.changed)
    identical = added == 0 and removed == 0 and changed == 0 and schema_changes == 0
    stats: dict[str, object] = {}
    for plan in plans:
        if (
            plan.role != "value"
            or plan.compare_kind is None
            or not is_numeric(kinds.get(plan.name, ""))
        ):
            continue
        stats[plan.name] = _format_stat(part.stats.get(plan.name, _Stat()), plan.compare_kind)
    return {
        "format_version": REPORT_FORMAT_VERSION,
        "engine": TABLE_ENGINE,
        "engine_version": ENGINE_VERSION,
        "inputs": {
            "left": input_record(
                sha256=left.sha256, size=left.size, fmt=left.format, sheet=left.sheet
            ),
            "right": input_record(
                sha256=right.sha256, size=right.size, fmt=right.format, sheet=right.sheet
            ),
        },
        "options": options_to_dict(options),
        "summary": {
            "left_rows": left_rows,
            "right_rows": right_rows,
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": part.unchanged,
            "schema_changes": schema_changes,
            "identical": identical,
            "duplicate_rows_dropped": {"left": dropped_left, "right": dropped_right},
        },
        "schema": {"columns": [plan.to_json() for plan in plans]},
        "column_stats": stats,
        "duplicates": {"left": duplicates_left, "right": duplicates_right},
        "changes": _envelope_changes(part),
    }


def _envelope_changes(part: _Part) -> list[dict[str, object]]:
    """Cell changes, plus one row-level change for each added or removed key."""
    pending: list[tuple[bytes, dict[str, object]]] = []
    for key, row in part.removed:
        values = _sorted_map(row.get("values"))
        pending.append(
            (
                key,
                make_change(
                    engine=TABLE_ENGINE,
                    key=key,
                    key_encoded=_key_map(row),
                    kind="removed",
                    column=None,
                    old=values,
                    new=None,
                ),
            )
        )
    for key, row in part.changed:
        cells = row.get("cells")
        if not isinstance(cells, dict):
            continue
        for column in sorted(cells):
            cell = cells[column]
            if not isinstance(cell, dict):
                continue
            pending.append(
                (
                    key,
                    make_change(
                        engine=TABLE_ENGINE,
                        key=key,
                        key_encoded=_key_map(row),
                        kind="changed",
                        column=str(column),
                        old=cell.get("old"),
                        new=cell.get("new"),
                    ),
                )
            )
    for key, row in part.added:
        values = _sorted_map(row.get("values"))
        pending.append(
            (
                key,
                make_change(
                    engine=TABLE_ENGINE,
                    key=key,
                    key_encoded=_key_map(row),
                    kind="added",
                    column=None,
                    old=None,
                    new=values,
                ),
            )
        )
    return order_changes(pending)


def _key_map(row: dict[str, object]) -> dict[str, list[str]]:
    key = row.get("key")
    if not isinstance(key, dict):
        return {}
    encoded: dict[str, list[str]] = {}
    for name, value in key.items():
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            encoded[str(name)] = [str(item) for item in value]
    return encoded


def _sorted_map(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(name): value[name] for name in sorted(value)}


def _add_decimal_keys(frame: pl.DataFrame, kinds: dict[str, str]) -> pl.DataFrame:
    expressions: list[pl.Expr] = []
    for name, kind in kinds.items():
        if name not in frame.columns:
            continue
        if kind == "dec" or kind.startswith("dec"):
            expressions.append(_decimal_ceq(name).alias(f"__ceq_{name}"))
    if not expressions:
        return frame
    return frame.with_columns(expressions)


def _decimal_ceq(column: str) -> pl.Expr:
    def convert(value: object) -> str | None:
        if value is None:
            return None
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        return format(number.normalize(), "f")

    return pl.col(column).map_elements(convert, return_dtype=pl.String)


def _kind_width(kind: str) -> int:
    """Bytes to budget for one value of ``kind``. Variable types use a fixed stand-in."""
    if kind in {"i8", "u8", "bool"}:
        return 1
    if kind in {"i16", "u16"}:
        return 2
    if kind in {"i32", "u32", "f32"}:
        return 4
    if kind in {"i64", "u64", "f64", "date", "time"}:
        return 8
    if kind.startswith("datetime"):
        return 8
    if kind == "dec" or kind.startswith("dec"):
        return 16
    return _VARIABLE_WIDTH


def _working_set(
    n_left: int, n_right: int, kinds: dict[str, str], keys: tuple[str, ...]
) -> tuple[int, int]:
    """Estimated in-memory bytes, and the bytes that must fit for a single key.

    The in-memory path keeps both full frames and a narrow join of the smaller
    side's keys plus the 64-bit row hash. ``--memory`` is compared to that
    working set. A budget smaller than one key row is DD008; the caller still
    has to be able to place a single key.
    """
    row = 0
    for name, kind in kinds.items():
        if name.startswith("__"):
            continue
        row += _kind_width(kind)
    if row < 1:
        row = 1
    key_row = _ROW_HASH_WIDTH
    for key in keys:
        key_row += _kind_width(kinds[key])
    n_small = min(n_left, n_right)
    return (n_left + n_right) * row + n_small * key_row, key_row


def _choose_partitions(n_left: int, n_right: int, working: int, key_row: int, budget: int) -> int:
    n_small = min(n_left, n_right)
    if n_small == 0:
        return 1
    if budget < key_row:
        raise DatadiffError(
            "DD008",
            f"memory budget of {budget} bytes is below {key_row} bytes for one key row",
        )
    if working <= budget:
        return 1
    partitions = math.ceil(working / budget)
    return min(max(partitions, 2), n_small)


def _spill(
    left: pl.DataFrame,
    right: pl.DataFrame,
    *,
    partitions: int,
    keys: tuple[str, ...],
    value_columns: list[str],
    kinds: dict[str, str],
    tolerances: dict[str, tuple[Tolerance, ...]],
    options: Options,
    join_columns: list[str],
    profile: _Profile | None = None,
) -> _Part:
    left_empty = left.clear()
    right_empty = right.clear()
    try:
        with tempfile.TemporaryDirectory(prefix="datadiff-") as tmp:
            root = Path(tmp)
            _write_parts(left, root / "left", join_columns, partitions)
            _write_parts(right, root / "right", join_columns, partitions)
            del left, right
            gc.collect()
            parts: list[_Part] = []
            for index in range(partitions):
                left_part = _read_part(root / "left", index, left_empty)
                right_part = _read_part(root / "right", index, right_empty)
                parts.append(
                    _compare_frames(
                        left_part,
                        right_part,
                        keys=keys,
                        value_columns=value_columns,
                        kinds=kinds,
                        tolerances=tolerances,
                        options=options,
                        join_columns=join_columns,
                        profile=profile,
                    )
                )
    except DatadiffError:
        raise
    except OSError as exc:
        raise DatadiffError("DD008", f"spill failed: {exc}") from exc
    return _merge_parts(parts)


def _write_parts(
    frame: pl.DataFrame, directory: Path, join_columns: list[str], partitions: int
) -> None:
    modulus = pl.lit(partitions, dtype=pl.UInt64)
    parted = frame.with_columns(
        (pl.struct(join_columns).hash() % modulus).cast(pl.Int32).alias("__p")
    )
    try:
        parted.write_parquet(directory, partition_by="__p")
    except OSError as exc:
        raise DatadiffError("DD008", f"spill failed: {exc}") from exc


def _read_part(directory: Path, index: int, empty: pl.DataFrame) -> pl.DataFrame:
    folder = directory / f"__p={index}"
    files = sorted(folder.glob("*.parquet")) if folder.is_dir() else []
    if not files:
        return empty
    frame = pl.read_parquet(files)
    if "__p" in frame.columns:
        frame = frame.drop("__p")
    return frame


def _compare_frames(
    left: pl.DataFrame,
    right: pl.DataFrame,
    *,
    keys: tuple[str, ...],
    value_columns: list[str],
    kinds: dict[str, str],
    tolerances: dict[str, tuple[Tolerance, ...]],
    options: Options,
    join_columns: list[str],
    profile: _Profile | None = None,
) -> _Part:
    from datadiff.model import Tolerance

    tol_map: dict[str, tuple[Tolerance, ...]] = {
        name: tuple(item for item in values if isinstance(item, Tolerance))
        for name, values in tolerances.items()
    }
    hash_columns = [
        name
        for name in value_columns
        if not tol_map.get(name) and not (options.nan_unequal and kinds[name] in FLOATS)
    ]
    use_hash = bool(hash_columns) and not options.exact_compare
    if not use_hash:
        return _compare_wide(
            left,
            right,
            keys=keys,
            value_columns=value_columns,
            kinds=kinds,
            tol_map=tol_map,
            options=options,
            join_columns=join_columns,
            profile=profile,
        )
    return _compare_narrow(
        left,
        right,
        keys=keys,
        value_columns=value_columns,
        kinds=kinds,
        hash_columns=hash_columns,
        tol_map=tol_map,
        options=options,
        join_columns=join_columns,
        profile=profile,
    )


def _compare_wide(
    left: pl.DataFrame,
    right: pl.DataFrame,
    *,
    keys: tuple[str, ...],
    value_columns: list[str],
    kinds: dict[str, str],
    tol_map: dict[str, tuple[Tolerance, ...]],
    options: Options,
    join_columns: list[str],
    profile: _Profile | None,
) -> _Part:
    """Full-width join. Used when every compared cell has to be visited."""
    joined = _outer_join(left, right, join_columns)
    if profile is not None:
        profile.mark("join")
    removed_df = joined.filter(pl.col("__side_r").is_null())
    added_df = joined.filter(pl.col("__side_l").is_null())
    both = joined.filter(pl.col("__side_l").fill_null(False) & pl.col("__side_r").fill_null(False))
    changed_rows = _changed_rows(
        both,
        value_columns=value_columns,
        kinds=kinds,
        tol_map=tol_map,
        options=options,
        keys=keys,
        use_hash=False,
    )
    if profile is not None:
        profile.mark("cells")
    added = _side_rows(added_df, keys, value_columns, kinds, options, side="right")
    removed = _side_rows(removed_df, keys, value_columns, kinds, options, side="left")
    stats = _stats(both, value_columns, kinds)
    if profile is not None:
        profile.mark("stats")
    return _Part(
        added=_sorted(added),
        removed=_sorted(removed),
        changed=_sorted(changed_rows),
        unchanged=both.height - len(changed_rows),
        stats=stats,
    )


def _compare_narrow(
    left: pl.DataFrame,
    right: pl.DataFrame,
    *,
    keys: tuple[str, ...],
    value_columns: list[str],
    kinds: dict[str, str],
    hash_columns: list[str],
    tol_map: dict[str, tuple[Tolerance, ...]],
    options: Options,
    join_columns: list[str],
    profile: _Profile | None,
) -> _Part:
    """Join keys and the row hash, then read full rows only for the differences.

    Tolerance columns (and float columns under --nan-unequal) are not in the
    hash, so they ride along on the narrow join and are compared on every
    matched row. Exact numeric stats are taken from the hash-differing rows;
    a matched row that hashed equal contributes 0.
    """
    always = [
        name
        for name in value_columns
        if tol_map.get(name) or (options.nan_unequal and kinds[name] in FLOATS)
    ]
    exact_numeric = [
        name for name in hash_columns if is_numeric(kinds[name]) and name not in always
    ]
    probe = [
        name
        for name in exact_numeric
        if _needs_floor_probe(left, name, kinds[name])
        or _needs_floor_probe(right, name, kinds[name])
    ]
    left = _with_hash(left, hash_columns, kinds, signed_zero=options.signed_zero)
    right = _with_hash(right, hash_columns, kinds, signed_zero=options.signed_zero)
    if profile is not None:
        profile.mark("row_hash")
    narrow_cols = _unique(
        [
            *join_columns,
            "__h",
            *always,
            *probe,
            *[f"__ceq_{name}" for name in always if f"__ceq_{name}" in left.columns],
        ]
    )
    joined = _outer_join(left.select(narrow_cols), right.select(narrow_cols), join_columns)
    if profile is not None:
        profile.mark("join")
    removed_keys = joined.filter(pl.col("__side_r").is_null()).select(join_columns)
    added_keys = joined.filter(pl.col("__side_l").is_null()).select(join_columns)
    both = joined.filter(pl.col("__side_l").fill_null(False) & pl.col("__side_r").fill_null(False))
    hash_differs = pl.col("__h") != pl.col("__h__r")
    pieces = [hash_differs]
    for name in always:
        pieces.append(~_eq(name, kinds[name], tol_map.get(name, ()), options))
    changed_keys = both.filter(pl.any_horizontal(pieces)).select(join_columns)
    hash_keys = both.filter(hash_differs).select(join_columns)
    n_equal = both.height - hash_keys.height
    floors = _exact_floors(both, exact_numeric, probe, kinds, n_equal)
    removed = _side_rows(
        _take(left, removed_keys, join_columns),
        keys,
        value_columns,
        kinds,
        options,
        side="left",
        suffix="",
    )
    added = _side_rows(
        _take(right, added_keys, join_columns),
        keys,
        value_columns,
        kinds,
        options,
        side="right",
        suffix="",
    )
    changed_frame = _pair(left, right, changed_keys, join_columns)
    if profile is not None:
        profile.mark("gather")
    changed_rows = _changed_rows(
        changed_frame,
        value_columns=value_columns,
        kinds=kinds,
        tol_map=tol_map,
        options=options,
        keys=keys,
        use_hash=False,
    )
    if profile is not None:
        profile.mark("cells")
    if always:
        full_stats = _stats(both, [name for name in always if is_numeric(kinds[name])], kinds)
    else:
        full_stats = {}
    exact_frame = changed_frame if not always else _pair(left, right, hash_keys, join_columns)
    exact_stats = _stats(exact_frame, exact_numeric, kinds, floors=floors)
    if profile is not None:
        profile.mark("stats")
    stats = {**full_stats, **exact_stats}
    return _Part(
        added=_sorted(added),
        removed=_sorted(removed),
        changed=_sorted(changed_rows),
        unchanged=both.height - len(changed_rows),
        stats=stats,
    )


def _outer_join(left: pl.DataFrame, right: pl.DataFrame, join_columns: list[str]) -> pl.DataFrame:
    rename = {
        name: f"{name}__r"
        for name in right.columns
        if not name.startswith("__jn_") and not name.startswith("__jk_")
    }
    right = right.rename(rename)
    left = left.with_columns(pl.lit(True).alias("__side_l"))
    right = right.with_columns(pl.lit(True).alias("__side_r"))
    return left.join(right, on=join_columns, how="full", coalesce=True, nulls_equal=True)


def _unique(names: list[str]) -> list[str]:
    seen: set[str] = set()
    chosen: list[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        chosen.append(name)
    return chosen


def _take(frame: pl.DataFrame, keys: pl.DataFrame, join_columns: list[str]) -> pl.DataFrame:
    if keys.height == 0:
        return frame.clear()
    return frame.join(keys, on=join_columns, how="inner", nulls_equal=True)


def _pair(
    left: pl.DataFrame, right: pl.DataFrame, keys: pl.DataFrame, join_columns: list[str]
) -> pl.DataFrame:
    """Full columns for ``keys``, with the right side renamed to ``__r``."""
    if keys.height == 0:
        return left.clear()
    gathered_left = _take(left, keys, join_columns)
    gathered_right = _take(right, keys, join_columns)
    rename = {
        name: f"{name}__r"
        for name in gathered_right.columns
        if not name.startswith("__jn_") and not name.startswith("__jk_")
    }
    return gathered_left.join(
        gathered_right.rename(rename),
        on=join_columns,
        how="inner",
        nulls_equal=True,
    )


def _needs_floor_probe(frame: pl.DataFrame, column: str, kind: str) -> bool:
    """True when a hash-equal row might not contribute a zero to this column.

    Non-null integers and decimals always contribute 0 when the row hash
    matches. Floats also have to be finite: inf and NaN are excluded from the
    published max, so an all-inf column stays null rather than 0.
    """
    if column not in frame.columns:
        return False
    series = frame.get_column(column)
    if series.null_count() > 0:
        return True
    if kind in FLOATS:
        finite = series.is_finite().all()
        return not bool(finite)
    return False


def _exact_floors(
    both: pl.DataFrame,
    columns: list[str],
    probe: list[str],
    kinds: dict[str, str],
    n_equal: int,
) -> dict[str, bool]:
    """Whether hash-equal matched rows contribute a zero to each exact column."""
    floors: dict[str, bool] = {}
    if n_equal <= 0:
        return dict.fromkeys(columns, False)
    probed = set(probe)
    equal_hash = pl.col("__h") == pl.col("__h__r")
    for name in columns:
        if name not in probed:
            floors[name] = True
            continue
        present = _present_pair(name, kinds[name])
        flag = both.select((equal_hash & present).fill_null(False).any()).item()
        floors[name] = bool(flag)
    return floors


def _present_pair(column: str, kind: str) -> pl.Expr:
    left = pl.col(column)
    right = pl.col(f"{column}__r")
    if kind in FLOATS:
        return left.is_finite() & right.is_finite()
    return left.is_not_null() & right.is_not_null()


def _with_hash(
    frame: pl.DataFrame, columns: list[str], kinds: dict[str, str], *, signed_zero: bool
) -> pl.DataFrame:
    # XOR of per-column 64-bit hashes. This is only the shortcut: a row is
    # still compared cell by cell wherever the combined hash differs, and the
    # hash is not written into the report. A struct hash of every column is
    # the same width and much slower to build.
    folded: pl.Expr | None = None
    for index, name in enumerate(columns):
        hashed = _hash_field(name, kinds[name], signed_zero=signed_zero).hash(seed=index + 1)
        folded = hashed if folded is None else folded.xor(hashed)
    if folded is None:
        return frame
    return frame.with_columns(folded.alias("__h"))


def _hash_field(column: str, kind: str, *, signed_zero: bool) -> pl.Expr:
    if kind in FLOATS and signed_zero:
        from datadiff.floatcmp import canonical_bits

        return canonical_bits(column, kind, signed_zero=True)
    if kind == "dec" or kind.startswith("dec"):
        return pl.col(f"__ceq_{column}")
    return pl.col(column)


def _changed_rows(
    both: pl.DataFrame,
    *,
    value_columns: list[str],
    kinds: dict[str, str],
    tol_map: dict[str, tuple[Tolerance, ...]],
    options: Options,
    keys: tuple[str, ...],
    use_hash: bool,
) -> list[tuple[bytes, dict[str, object]]]:
    from datadiff.model import Tolerance

    if both.height == 0 or not value_columns:
        return []
    real_tols = {
        name: tuple(item for item in tol_map.get(name, ()) if isinstance(item, Tolerance))
        for name in value_columns
    }
    if use_hash:
        always = [
            name
            for name in value_columns
            if real_tols[name] or (options.nan_unequal and kinds[name] in FLOATS)
        ]
        pieces = [pl.col("__h") != pl.col("__h__r")]
        for name in always:
            pieces.append(~_eq(name, kinds[name], real_tols[name], options))
        both = both.filter(pl.any_horizontal(pieces))
        if both.height == 0:
            return []
    flags = [
        (~_eq(name, kinds[name], real_tols[name], options)).fill_null(True).alias(f"__d_{name}")
        for name in value_columns
    ]
    marked = both.with_columns(flags)
    changed = marked.filter(pl.any_horizontal([pl.col(f"__d_{name}") for name in value_columns]))
    rows: list[tuple[bytes, dict[str, object]]] = []
    columns = changed.columns
    index = {name: position for position, name in enumerate(columns)}
    key_pos = [index[key] for key in keys]
    flag_pos = [index[f"__d_{name}"] for name in value_columns]
    left_pos = [index[name] for name in value_columns]
    right_pos = [index[f"{name}__r"] for name in value_columns]
    key_kinds = [kinds[key] for key in keys]
    value_kinds = [kinds[name] for name in value_columns]
    signed = options.signed_zero
    for record in changed.iter_rows():
        cells: dict[str, object] = {}
        for name, flag_at, left_at, right_at, kind in zip(
            value_columns, flag_pos, left_pos, right_pos, value_kinds, strict=True
        ):
            if not record[flag_at]:
                continue
            cells[name] = {
                "old": encode_value(record[left_at], kind),
                "new": encode_value(record[right_at], kind),
            }
        if not cells:
            continue
        encoded: dict[str, list[str]] = {}
        raw: list[tuple[object, str]] = []
        for key, pos, kind in zip(keys, key_pos, key_kinds, strict=True):
            value = record[pos]
            encoded[key] = encode_value(value, kind)
            raw.append((value, kind))
        rows.append((key_bytes(raw, signed_zero=signed), {"key": encoded, "cells": cells}))
    return rows


def _eq(name: str, kind: str, tols: tuple[object, ...], options: Options) -> pl.Expr:
    from datadiff.model import Tolerance

    typed = tuple(item for item in tols if isinstance(item, Tolerance))
    return equal_expr(
        name,
        f"{name}__r",
        kind,
        typed,
        signed_zero=options.signed_zero,
        nan_unequal=options.nan_unequal,
    )


def _side_rows(
    frame: pl.DataFrame,
    keys: tuple[str, ...],
    value_columns: list[str],
    kinds: dict[str, str],
    options: Options,
    *,
    side: str,
    suffix: str | None = None,
) -> list[tuple[bytes, dict[str, object]]]:
    if frame.height == 0:
        return []
    if suffix is None:
        suffix = "" if side == "left" else "__r"
    rows: list[tuple[bytes, dict[str, object]]] = []
    index = {name: position for position, name in enumerate(frame.columns)}
    key_pos = [index[f"{key}{suffix}" if suffix else key] for key in keys]
    value_pos = [index[f"{name}{suffix}" if suffix else name] for name in value_columns]
    key_kinds = [kinds[key] for key in keys]
    value_kinds = [kinds[name] for name in value_columns]
    signed = options.signed_zero
    for record in frame.iter_rows():
        encoded: dict[str, list[str]] = {}
        raw: list[tuple[object, str]] = []
        for key, pos, kind in zip(keys, key_pos, key_kinds, strict=True):
            value = record[pos]
            encoded[key] = encode_value(value, kind)
            raw.append((value, kind))
        values = {
            name: encode_value(record[pos], kind)
            for name, pos, kind in zip(value_columns, value_pos, value_kinds, strict=True)
        }
        rows.append((key_bytes(raw, signed_zero=signed), {"key": encoded, "values": values}))
    return rows


def _stats(
    frame: pl.DataFrame,
    columns: list[str],
    kinds: dict[str, str],
    *,
    floors: dict[str, bool] | None = None,
) -> dict[str, _Stat]:
    """One aggregation for every numeric column.

    ``floors`` is set for exact columns when the frame holds only the
    hash-differing rows. A true floor means some hash-equal matched row was
    present, so that column's max is at least 0.
    """
    numeric = [name for name in columns if is_numeric(kinds[name])]
    if not numeric:
        return {}
    if frame.height == 0:
        return {
            name: _zero_stat(kinds[name]) if floors and floors.get(name) else _Stat()
            for name in numeric
        }
    expressions: list[pl.Expr] = []
    for name in numeric:
        expressions.extend(_stat_exprs(name, kinds[name]))
    values = frame.select(expressions).row(0)
    cursor = 0
    stats: dict[str, _Stat] = {}
    for name in numeric:
        kind = kinds[name]
        if kind in FLOATS:
            stat = _Stat(
                _num(values[cursor]),
                _float_or_none(values[cursor + 1]),
                _int_or_none(values[cursor + 2]),
            )
            cursor += 3
        elif kind in INTEGERS or kind == "dec" or kind.startswith("dec"):
            stat = _Stat(_num(values[cursor]), _float_or_none(values[cursor + 1]), None)
            cursor += 2
        else:
            stat = _Stat()
        if floors and floors.get(name):
            stat = _max_stat(stat, _zero_stat(kind))
        stats[name] = stat
    return stats


def _zero_stat(kind: str) -> _Stat:
    if kind in FLOATS:
        return _Stat(0.0, 0.0, 0)
    if kind in INTEGERS or kind == "dec" or kind.startswith("dec"):
        return _Stat(Decimal(0), 0.0, None)
    return _Stat()


def _stat_exprs(column: str, kind: str) -> list[pl.Expr]:
    left = pl.col(column)
    right = pl.col(f"{column}__r")
    if kind in FLOATS:
        finite = left.is_finite() & right.is_finite()
        diff = (left - right).abs()
        denom = pl.max_horizontal(left.abs(), right.abs())
        rel = pl.when(denom == 0).then(0.0).otherwise(diff / denom)
        ulp = ulp_distance(left, right, kind)
        return [
            pl.when(finite).then(diff).max().alias(f"__a_{column}"),
            pl.when(finite).then(rel).max().alias(f"__r_{column}"),
            pl.when(finite).then(ulp).max().alias(f"__u_{column}"),
        ]
    if kind in INTEGERS or kind == "dec" or kind.startswith("dec"):
        if kind == "dec" or kind.startswith("dec"):
            left_d = pl.col(f"__ceq_{column}").cast(pl.Decimal(38, 18), strict=False)
            right_d = pl.col(f"__ceq_{column}__r").cast(pl.Decimal(38, 18), strict=False)
            present = (
                pl.col(f"__ceq_{column}").is_not_null() & pl.col(f"__ceq_{column}__r").is_not_null()
            )
        else:
            left_d = left.cast(pl.Decimal(38, 0))
            right_d = right.cast(pl.Decimal(38, 0))
            present = left.is_not_null() & right.is_not_null()
        diff = (left_d - right_d).abs()
        denom = pl.max_horizontal(left_d.abs(), right_d.abs())
        # Ratio needs a fractional type. Scale-0 decimals round 6/9 to 1.
        rel = (
            pl.when(denom == 0).then(0.0).otherwise(diff.cast(pl.Float64) / denom.cast(pl.Float64))
        )
        return [
            pl.when(present).then(diff).max().alias(f"__a_{column}"),
            pl.when(present).then(rel).max().alias(f"__r_{column}"),
        ]
    return []


def _num(value: object) -> float | int | Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    return Decimal(str(value))


def _float_or_none(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, str, Decimal)):
        return float(value)
    return float(str(value))


def _int_or_none(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    return int(str(value))


def _format_stat(stat: _Stat, kind: str) -> dict[str, object]:
    return {
        "max_abs": None if stat.max_abs is None else _format_abs(stat.max_abs),
        "max_rel": None if stat.max_rel is None else format_float(stat.max_rel),
        "max_ulp": None if stat.max_ulp is None or kind not in FLOATS else str(stat.max_ulp),
    }


def _format_abs(value: float | int | Decimal) -> str:
    if isinstance(value, Decimal):
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return format_float(float(value))


def _sorted(rows: list[tuple[bytes, dict[str, object]]]) -> list[tuple[bytes, dict[str, object]]]:
    return sorted(rows, key=lambda item: item[0])


def _merge_parts(parts: list[_Part]) -> _Part:
    stats: dict[str, _Stat] = {}
    for part in parts:
        for name, stat in part.stats.items():
            stats[name] = _max_stat(stats.get(name), stat)
    return _Part(
        added=_kway([part.added for part in parts]),
        removed=_kway([part.removed for part in parts]),
        changed=_kway([part.changed for part in parts]),
        unchanged=sum(part.unchanged for part in parts),
        stats=stats,
    )


def _max_stat(left: _Stat | None, right: _Stat) -> _Stat:
    if left is None:
        return right
    return _Stat(
        max_abs=_max_num(left.max_abs, right.max_abs),
        max_rel=_max_float(left.max_rel, right.max_rel),
        max_ulp=_max_int(left.max_ulp, right.max_ulp),
    )


def _max_num(
    left: float | int | Decimal | None, right: float | int | Decimal | None
) -> float | int | Decimal | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if Decimal(str(left)) >= Decimal(str(right)) else right


def _max_float(left: float | None, right: float | None) -> float | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if left >= right else right


def _max_int(left: int | None, right: int | None) -> int | None:
    if left is None:
        return right
    if right is None:
        return left
    return left if left >= right else right


def _kway(
    groups: list[list[tuple[bytes, dict[str, object]]]],
) -> list[tuple[bytes, dict[str, object]]]:
    heap: list[tuple[bytes, int, int]] = []
    for index, group in enumerate(groups):
        if group:
            heap.append((group[0][0], index, 0))
    heapq.heapify(heap)
    merged: list[tuple[bytes, dict[str, object]]] = []
    while heap:
        _key, index, offset = heapq.heappop(heap)
        merged.append(groups[index][offset])
        nxt = offset + 1
        if nxt < len(groups[index]):
            heapq.heappush(heap, (groups[index][nxt][0], index, nxt))
    return merged


register_table_verifier()
