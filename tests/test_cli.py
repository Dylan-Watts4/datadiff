"""CLI exit codes, doctor, and verify."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["datadiff", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def test_cli_exit_codes_and_doctor(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    same = tmp_path / "c.csv"
    left.write_text("id,v\n1,1\n", encoding="utf-8")
    right.write_text("id,v\n1,2\n", encoding="utf-8")
    same.write_text("id,v\n1,1\n", encoding="utf-8")
    identical = _run("diff", str(left), str(same), "--key", "id")
    assert identical.returncode == 0
    assert "sha256:" in identical.stdout
    different = _run("diff", str(left), str(right), "--key", "id")
    assert different.returncode == 1
    table = _run("table", str(left), str(right), "--key", "id")
    assert table.returncode == different.returncode
    assert table.stdout == different.stdout
    assert table.stderr == different.stderr
    tree = _run("tree", str(left), str(right))
    assert tree.returncode == 2
    assert "DD011" in tree.stderr
    assert tree.stdout == ""
    report = tmp_path / "r.json"
    written = _run(
        "diff",
        str(left),
        str(right),
        "--key",
        "id",
        "--format",
        "json",
        "-o",
        str(report),
    )
    assert written.returncode == 1
    payload = json.loads(report.read_text(encoding="utf-8"))
    checked = _run("verify", str(report), str(left), str(right))
    assert checked.returncode == 0
    assert payload["sha256"] in checked.stdout
    right.write_text("id,v\n1,9\n", encoding="utf-8")
    mismatch = _run("verify", str(report), str(left), str(right))
    assert mismatch.returncode == 1
    assert "right" in mismatch.stderr or "hash" in mismatch.stderr
    duplicate = tmp_path / "d.csv"
    duplicate.write_text("id,v\n1,1\n1,2\n", encoding="utf-8")
    failed = _run("diff", str(duplicate), str(duplicate), "--key", "id")
    assert failed.returncode == 2
    assert "DD004" in failed.stderr
    doctor = _run("doctor", str(left))
    assert doctor.returncode == 0
    assert "polars: 2.1.0" in doctor.stdout
    assert "DD006" in doctor.stdout
    assert "format=csv" in doctor.stdout
    version = _run("--version")
    assert version.returncode == 0
    assert "datadiff 0.1.0" in version.stdout
    assert "built 2026-11-23" in version.stdout
