"""Golden reports. Hashes change only through make golden-update."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from datadiff.api import diff, render, verify
from fixtures.gen import SCENARIOS

GOLDENS = Path(__file__).resolve().parent / "goldens"


def test_goldens_match_and_verify() -> None:
    assert GOLDENS.is_dir(), "run make golden-update to create the first goldens"
    with tempfile.TemporaryDirectory(prefix="datadiff-golden-") as raw:
        directory = Path(raw)
        for name, builder in SCENARIOS.items():
            stored = json.loads((GOLDENS / f"{name}.json").read_text(encoding="utf-8"))
            left, right, options = builder(directory)
            result, header = diff(left, right, options)
            assert result.sha256 == stored["sha256"]
            assert result.canonical == stored["canonical"]
            report = directory / f"{name}.json"
            report.write_text(render(result, header, "json"), encoding="utf-8")
            checked = verify(report, left, right)
            assert checked.exit_code == 0, checked.message
