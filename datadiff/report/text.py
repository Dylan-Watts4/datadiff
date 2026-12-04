"""Plain-text report. One row per block, not a grid and not a redline."""

from __future__ import annotations

from collections.abc import Sequence

from datadiff.hashing import display_value
from datadiff.model import DiffResult


def render_text(result: DiffResult, *, max_show: int | None) -> str:
    canonical = result.canonical
    summary = _dict(canonical.get("summary"))
    lines: list[str] = [
        (
            f"datadiff {canonical.get('engine_version')}  "
            f"format {result.report_format_version}  engine {canonical.get('engine')}"
        ),
        f"sha256: {result.sha256}",
        "result: identical" if summary.get("identical") else "result: different",
        (f"left: {summary.get('left_rows')} rows    right: {summary.get('right_rows')} rows"),
        (
            f"added: {summary.get('added')}    removed: {summary.get('removed')}    "
            f"changed: {summary.get('changed')}    unchanged: {summary.get('unchanged')}"
        ),
        f"schema changes: {summary.get('schema_changes')}",
        "",
        "schema",
    ]
    schema = _dict(canonical.get("schema"))
    columns = schema.get("columns")
    if isinstance(columns, list):
        for column in columns:
            if isinstance(column, dict):
                lines.append(_schema_line(column))
    lines.extend(["", "column differences"])
    stats = canonical.get("column_stats")
    if isinstance(stats, dict) and stats:
        for name in sorted(stats):
            stat = stats[name]
            if isinstance(stat, dict):
                lines.append(
                    f"  {name}  max_abs={stat.get('max_abs')}  "
                    f"max_rel={stat.get('max_rel')}  max_ulp={stat.get('max_ulp')}"
                )
    else:
        lines.append("  (none)")
    changes = canonical.get("changes")
    items = changes if isinstance(changes, list) else []
    for label in ("added", "removed", "changed"):
        blocks = _blocks(items, label)
        lines.extend(["", label])
        shown, hidden = _clip(blocks, max_show)
        if not shown:
            lines.append("  (none)")
        for item in shown:
            if isinstance(item, dict):
                lines.extend(_row_lines(label, item))
        if hidden:
            lines.append(
                f"  … {len(shown)} of {len(blocks)} {label} rows shown "
                "(--max-show applies to the terminal only; the sha256 covers every change)"
            )
    lines.append("")
    return "\n".join(lines)


def _schema_line(column: dict[str, object]) -> str:
    status = column.get("status")
    mark = {"unchanged": "=", "added": "+", "removed": "-", "type_changed": "~"}.get(
        str(status), "?"
    )
    name = column.get("name")
    role = column.get("role")
    left = column.get("left_type")
    right = column.get("right_type")
    compare = column.get("compare_type")
    if status == "type_changed":
        return f"  {mark} {name}  {role}  {left} -> {right}  compare as {compare}"
    if status == "added":
        return f"  {mark} {name}  {role}  {right}"
    if status == "removed":
        return f"  {mark} {name}  {role}  {left}"
    return f"  {mark} {name}  {role}  {left}"


def _blocks(items: list[object], label: str) -> list[dict[str, object]]:
    """Group changed cells that share a key. Added and removed stay one block each."""
    blocks: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("kind") != label:
            continue
        if label != "changed":
            blocks.append(item)
            continue
        cells = blocks[-1].get("cells") if blocks else None
        if blocks and blocks[-1].get("key") == item.get("key") and isinstance(cells, list):
            cells.append(item)
            continue
        blocks.append({"key": item.get("key"), "cells": [item]})
    return blocks


def _row_lines(label: str, row: dict[str, object]) -> list[str]:
    lines = [f"  {_key_text(row.get('key'))}"]
    if label == "changed":
        cells = row.get("cells")
        if isinstance(cells, list):
            for cell in cells:
                if isinstance(cell, dict):
                    old = _show(cell.get("old"))
                    new = _show(cell.get("new"))
                    lines.append(f"    {cell.get('column')}: {old} -> {new}")
        return lines
    values = row.get("new") if label == "added" else row.get("old")
    if isinstance(values, dict):
        for name in values:
            lines.append(f"    {name}: {_show(values[name])}")
    return lines


def _key_text(key: object) -> str:
    if not isinstance(key, dict) or not key:
        return "key=(none)"
    parts = [f"{name}={_show(value)}" for name, value in key.items()]
    return "key " + " ".join(parts)


def _show(value: object) -> str:
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return display_value([str(item) for item in value])
    return str(value)


def _clip(items: Sequence[object], max_show: int | None) -> tuple[Sequence[object], int]:
    if max_show is None or len(items) <= max_show:
        return items, 0
    return items[:max_show], len(items) - max_show


def _dict(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    return {}
