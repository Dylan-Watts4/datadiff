"""Report renderers. They read a DiffResult and do not recompute the diff."""

from datadiff.report.html import render_html
from datadiff.report.json import render_json
from datadiff.report.text import render_text

__all__ = ["render_html", "render_json", "render_text"]
