"""Runtime commit lookup. Local git only; never the network."""

from __future__ import annotations

import subprocess
from pathlib import Path

from datadiff._version import BUILD_DATE, ENGINE_VERSION


def git_commit() -> str:
    root = Path(__file__).resolve().parents[1]
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    text = completed.stdout.strip()
    return text or "unknown"


def version_line() -> str:
    return f"datadiff {ENGINE_VERSION} (commit {git_commit()}, built {BUILD_DATE})"
