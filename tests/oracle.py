"""Naive in-memory diff used as the property-test reference.

It only understands integer keys and integer or string values, compared with
ordinary Python equality. That is enough to catch an engine that drops, invents
or mis-orders a change. It does not know about tolerances or partitions.
"""

from __future__ import annotations


def diff_rows(
    left: list[tuple[object, ...]],
    right: list[tuple[object, ...]],
) -> tuple[set[object], set[object], dict[object, tuple[tuple[object, ...], tuple[object, ...]]]]:
    left_map = _index(left)
    right_map = _index(right)
    added = set(right_map) - set(left_map)
    removed = set(left_map) - set(right_map)
    changed: dict[object, tuple[tuple[object, ...], tuple[object, ...]]] = {}
    for key in set(left_map) & set(right_map):
        if left_map[key] != right_map[key]:
            changed[key] = (left_map[key], right_map[key])
    return added, removed, changed


def _index(rows: list[tuple[object, ...]]) -> dict[object, tuple[object, ...]]:
    found: dict[object, tuple[object, ...]] = {}
    for row in rows:
        key = row[0]
        if key in found:
            raise AssertionError(f"oracle saw a duplicate key {key!r}")
        found[key] = row[1:]
    return found
