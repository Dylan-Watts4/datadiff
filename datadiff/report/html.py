"""A single-column HTML report.

Rows are stacked as text, with old and new values under the column name.
There is no side-by-side grid and no redline markup.
"""

from __future__ import annotations

import html

from datadiff.hashing import display_value
from datadiff.model import DiffResult


def render_html(result: DiffResult, *, max_show: int | None) -> str:
    canonical = result.canonical
    summary = canonical.get("summary") if isinstance(canonical.get("summary"), dict) else {}
    assert isinstance(summary, dict)
    title = "identical" if summary.get("identical") else "different"
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>datadiff report</title>",
        "<style>",
        "body { font-family: Georgia, serif; max-width: 46rem; margin: 2rem auto;",
        "color: #1c1915; }",
        "code, pre { font-family: ui-monospace, monospace; }",
        "section { margin-top: 1.5rem; }",
        "dt { margin-top: 0.6rem; }",
        "</style>",
        "</head>",
        "<body>",
        "<header>",
        "<h1>datadiff report</h1>",
        f"<p>result: {html.escape(title)}</p>",
        f"<p>sha256<br><code>{html.escape(result.sha256)}</code></p>",
        "</header>",
        "<section>",
        "<h2>Summary</h2>",
        "<ul>",
        f"<li>left rows: {html.escape(str(summary.get('left_rows')))}</li>",
        f"<li>right rows: {html.escape(str(summary.get('right_rows')))}</li>",
        f"<li>added: {html.escape(str(summary.get('added')))}</li>",
        f"<li>removed: {html.escape(str(summary.get('removed')))}</li>",
        f"<li>changed: {html.escape(str(summary.get('changed')))}</li>",
        f"<li>unchanged: {html.escape(str(summary.get('unchanged')))}</li>",
        f"<li>schema changes: {html.escape(str(summary.get('schema_changes')))}</li>",
        "</ul>",
        "</section>",
        _schema_section(canonical.get("schema")),
        _stats_section(canonical.get("column_stats")),
    ]
    raw_changes = canonical.get("changes")
    changes = raw_changes if isinstance(raw_changes, list) else []
    for label in ("added", "removed", "changed"):
        parts.append(_rows_section(label, _blocks(changes, label), max_show))
    parts.extend(["</body>", "</html>", ""])
    return "\n".join(parts)


def _schema_section(schema: object) -> str:
    lines = ["<section>", "<h2>Schema</h2>", "<ul>"]
    columns = schema.get("columns") if isinstance(schema, dict) else None
    if isinstance(columns, list):
        for column in columns:
            if isinstance(column, dict):
                text = (
                    f"{column.get('status')} {column.get('name')} "
                    f"({column.get('role')}) {column.get('left_type')} / {column.get('right_type')}"
                )
                lines.append(f"<li>{html.escape(text)}</li>")
    lines.extend(["</ul>", "</section>"])
    return "\n".join(lines)


def _stats_section(stats: object) -> str:
    lines = ["<section>", "<h2>Column differences</h2>"]
    if not isinstance(stats, dict) or not stats:
        lines.append("<p>none</p></section>")
        return "\n".join(lines)
    lines.append("<ul>")
    for name in sorted(stats):
        stat = stats[name]
        if isinstance(stat, dict):
            text = (
                f"{name}: max abs {stat.get('max_abs')}, "
                f"max rel {stat.get('max_rel')}, max ulp {stat.get('max_ulp')}"
            )
            lines.append(f"<li>{html.escape(text)}</li>")
    lines.extend(["</ul>", "</section>"])
    return "\n".join(lines)


def _blocks(items: list[object], label: str) -> list[dict[str, object]]:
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


def _rows_section(label: str, rows: list[dict[str, object]], max_show: int | None) -> str:
    items: list[object] = list(rows)
    shown = items if max_show is None else items[:max_show]
    lines = ["<section>", f"<h2>{html.escape(label)}</h2>"]
    if not shown:
        lines.append("<p>none</p></section>")
        return "\n".join(lines)
    for item in shown:
        if not isinstance(item, dict):
            continue
        lines.append("<h3>" + html.escape(_key_text(item.get("key"))) + "</h3>")
        lines.append("<dl>")
        if label == "changed" and isinstance(item.get("cells"), list):
            cells = item["cells"]
            for cell in cells:
                if isinstance(cell, dict):
                    lines.append(f"<dt>{html.escape(str(cell.get('column')))}</dt>")
                    lines.append(f"<dd>old {_escape_value(cell.get('old'))}</dd>")
                    lines.append(f"<dd>new {_escape_value(cell.get('new'))}</dd>")
        else:
            values = item.get("new") if label == "added" else item.get("old")
            if isinstance(values, dict):
                for name, value in values.items():
                    lines.append(f"<dt>{html.escape(str(name))}</dt>")
                    lines.append(f"<dd>{_escape_value(value)}</dd>")
        lines.append("</dl>")
    if max_show is not None and len(items) > max_show:
        lines.append(
            f"<p>{len(shown)} of {len(items)} rows shown. "
            "The terminal limit does not change the sha256.</p>"
        )
    lines.append("</section>")
    return "\n".join(lines)


def _key_text(key: object) -> str:
    if not isinstance(key, dict):
        return "key"
    return " ".join(f"{name}={_plain(value)}" for name, value in key.items())


def _plain(value: object) -> str:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return display_value([str(item) for item in value])
    return str(value)


def _escape_value(value: object) -> str:
    return html.escape(_plain(value))
