"""JSON report file: canonical document, its SHA-256, and the unhashed header."""

from __future__ import annotations

import json

from datadiff.model import DiffResult


def render_json(result: DiffResult, header: dict[str, object]) -> str:
    payload = {
        "canonical": result.canonical,
        "sha256": result.sha256,
        "header": header,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
