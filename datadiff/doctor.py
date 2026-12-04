"""`datadiff doctor`: versions, a format sniff, and the v0 limits."""

from __future__ import annotations

import os
import platform
import sys
from importlib.metadata import version
from pathlib import Path

from datadiff._version import BUILD_DATE, ENGINE_VERSION, REPORT_FORMAT_VERSION
from datadiff.errors import ERROR_CODES
from datadiff.io import XLSX_MAX_ROWS, detect_format
from datadiff.memory import physical_ram_bytes
from datadiff.plugins import GROUPS, plugin_names
from datadiff.version_info import git_commit


def doctor_report(paths: list[str]) -> str:
    lines = [
        f"datadiff {ENGINE_VERSION}",
        f"commit: {git_commit()}",
        f"build_date: {BUILD_DATE}",
        f"report_format_version: {REPORT_FORMAT_VERSION}",
        "engines: table (implemented); tree (reserved, DD011)",
        f"os: {platform.platform()}",
        f"python: {sys.version.split()[0]}",
        f"polars: {version('polars')}",
        f"fastexcel: {version('fastexcel')}",
        f"rfc8785: {version('rfc8785')}",
        f"click: {version('click')}",
        "limits:",
        f"  xlsx_max_rows: {XLSX_MAX_ROWS}",
        "  encodings: utf-8 (a leading BOM is accepted)",
        "  formats: csv, xlsx, parquet",
        "  default_memory: 25% of physical RAM",
        f"  physical_ram_bytes: {_ram()}",
        f"  cpu_count: {os.cpu_count()}",
        "errors:",
    ]
    for code, message in ERROR_CODES:
        lines.append(f"  {code}  {message}")
    lines.append("plugins:")
    for group in GROUPS:
        names = plugin_names(group)
        rendered = ", ".join(names) if names else "(none)"
        lines.append(f"  {group}: {rendered}")
    if paths:
        lines.append("files:")
        for raw in paths:
            lines.extend(_sniff(raw))
    lines.append("")
    return "\n".join(lines)


def _ram() -> str:
    try:
        return str(physical_ram_bytes())
    except Exception as exc:
        return f"unavailable ({exc})"


def _sniff(raw: str) -> list[str]:
    path = Path(raw)
    if not path.exists() or not path.is_file():
        return [f"  {raw}: unreadable"]
    try:
        fmt = detect_format(path)
    except Exception as exc:
        return [f"  {raw}: {exc}"]
    size = path.stat().st_size
    line = f"  {raw}: format={fmt} bytes={size}"
    extra: list[str] = []
    if fmt == "xlsx":
        try:
            import fastexcel

            names = [str(name) for name in fastexcel.read_excel(path).sheet_names]
            first = names[0] if names else "(none)"
            extra.append(f"    sheets: {', '.join(names)}; first={first}")
        except Exception as exc:
            extra.append(f"    sheets: {exc}")
    return [line, *extra]
