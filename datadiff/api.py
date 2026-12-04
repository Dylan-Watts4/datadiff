"""Public API. Import this module, not the engine or the readers.

``POLARS_MAX_THREADS``, when you need it, must be set before this module is
imported. The CLI does that. ``--threads`` is recorded in the report header
and is not part of the hash.

``diff`` remains a working alias of ``diff_tables``. ``verify`` loads a
report and dispatches on its engine. ``diff_trees`` is a placeholder.
"""

from __future__ import annotations

from pathlib import Path
from typing import NoReturn

from datadiff.doctor import doctor_report
from datadiff.engine import run_diff
from datadiff.envelope import Report, VerifyResult, verify_report
from datadiff.errors import DatadiffError
from datadiff.model import DiffResult, Options
from datadiff.plugins import notify_on_result
from datadiff.report.html import render_html
from datadiff.report.json import render_json
from datadiff.report.text import render_text

__all__ = [
    "DiffResult",
    "Options",
    "Report",
    "VerifyResult",
    "diff",
    "diff_tables",
    "diff_trees",
    "doctor",
    "render",
    "verify",
]


def diff_tables(
    left: str | Path,
    right: str | Path,
    options: Options,
    *,
    memory: str = "25%",
    threads: int | None = None,
) -> tuple[DiffResult, dict[str, object]]:
    """Diff two tables. Returns the hashed envelope and the unhashed header."""
    return run_diff(str(left), str(right), options, memory=memory, threads=threads)


def diff(
    left: str | Path,
    right: str | Path,
    options: Options,
    *,
    memory: str = "25%",
    threads: int | None = None,
) -> tuple[DiffResult, dict[str, object]]:
    """Alias of :func:`diff_tables`. Same arguments, same result, no warning."""
    return diff_tables(left, right, options, memory=memory, threads=threads)


def diff_trees(*_args: object, **_kwargs: object) -> NoReturn:
    """Placeholder for the tree engine. Not implemented in this package.

    A later release may diff files and folders. This package reserves the
    name and does not contain that engine. The CLI command exits with DD011.
    """
    raise NotImplementedError(
        "diff_trees is not implemented. The tree engine is reserved and is not part of datadiff."
    )


def render(
    result: DiffResult,
    header: dict[str, object],
    fmt: str,
    *,
    max_show: int | None = None,
) -> str:
    """Render a result. ``on_result`` hooks see a copy before any text is built.

    ``max_show`` truncates text and HTML only, never JSON.
    """
    notify_on_result(result)
    if fmt == "json":
        return render_json(result, header)
    if fmt == "text":
        return render_text(result, max_show=max_show)
    if fmt == "html":
        return render_html(result, max_show=max_show)
    raise DatadiffError("DD010", f"unknown format {fmt!r}")


def verify(report: str | Path, left: str | Path, right: str | Path) -> VerifyResult:
    """Load a report and verify it. The engine name selects the implementation."""
    loaded = Report.load(report)
    return verify_report(loaded, left, right)


def doctor(paths: list[str] | None = None) -> str:
    """Version, dependency, sniff and limit report."""
    return doctor_report(list(paths or []))
