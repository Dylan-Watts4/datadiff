"""Rewrite tests/goldens from the fixed scenarios.

The Makefile target is for a change that also bumps REPORT_FORMAT_VERSION.
The first generation, before any golden exists, is how version "1" is recorded.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from datadiff.api import diff
from fixtures.gen import SCENARIOS

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "goldens"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="datadiff-golden-") as raw:
        directory = Path(raw)
        for name, builder in SCENARIOS.items():
            left, right, options = builder(directory)
            result, _header = diff(left, right, options)
            payload = {"sha256": result.sha256, "canonical": result.canonical}
            path = OUT / f"{name}.json"
            path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            print(f"{name} {result.sha256}")


if __name__ == "__main__":
    main()
