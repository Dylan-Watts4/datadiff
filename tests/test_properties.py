"""Property tests against a naive oracle.

Sections 5 and 7 of the spec disagree about shuffled rows and CSV versus
Parquet. The hashed document includes the raw-file SHA-256 and the format, so
those two changes must change the report hash. What stays fixed is the diff
itself: added, removed and changed rows. ``--memory`` and ``--threads`` do not
enter the hash, and those runs keep the full SHA-256.
"""

from __future__ import annotations

import random
from pathlib import Path

import polars as pl
import pytest
from datadiff.api import diff
from fixtures.gen import _opts as opts
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.oracle import diff_rows

_TEXT = st.text(st.characters(min_codepoint=97, max_codepoint=122), min_size=0, max_size=4)
_ROW = st.tuples(st.integers(-50, 50), _TEXT, st.integers(-20, 20))


def _write(path: Path, rows: list[tuple[int, str, int]], *, kind: str, shuffle: int | None) -> None:
    body = list(rows)
    if shuffle is not None:
        random.Random(shuffle).shuffle(body)
    frame = pl.DataFrame(
        {
            "id": [row[0] for row in body],
            "name": [row[1] for row in body],
            "n": [row[2] for row in body],
        }
    )
    if kind == "csv":
        frame.write_csv(path)
    else:
        frame.write_parquet(path)


def _changes(result: object) -> list[dict[str, object]]:
    canonical = result.canonical  # type: ignore[attr-defined]
    changes = canonical["changes"]
    assert isinstance(changes, list)
    return [row for row in changes if isinstance(row, dict)]


def _engine_sets(
    left: Path, right: Path, **kwargs: object
) -> tuple[set[int], set[int], dict[int, tuple[object, object]]]:
    result, _header = diff(left, right, opts(**kwargs))
    added: set[int] = set()
    removed: set[int] = set()
    changed: dict[int, dict[str, object]] = {}
    for row in _changes(result):
        key = row["key"]
        assert isinstance(key, dict)
        ident = int(key["id"][1])
        kind = row["kind"]
        if kind == "added":
            added.add(ident)
        elif kind == "removed":
            removed.add(ident)
        elif kind == "changed":
            column = row["column"]
            assert isinstance(column, str)
            changed.setdefault(ident, {})[column] = {"old": row["old"], "new": row["new"]}
    projected = {
        ident: (columns.get("name"), columns.get("n")) for ident, columns in changed.items()
    }
    return added, removed, projected


@given(rows=st.lists(_ROW, min_size=0, max_size=6, unique_by=lambda row: row[0]))
@settings(max_examples=500, deadline=None)
def test_identical_input_is_empty(rows: list[tuple[int, str, int]], tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    _write(left, rows, kind="csv", shuffle=None)
    _write(right, rows, kind="csv", shuffle=None)
    result, _header = diff(left, right, opts())
    summary = result.canonical["summary"]
    assert isinstance(summary, dict)
    assert summary["identical"] is True
    assert summary["added"] == 0 and summary["removed"] == 0 and summary["changed"] == 0
    added, removed, changed = _engine_sets(left, right)
    oracle_added, oracle_removed, oracle_changed = diff_rows(rows, rows)
    assert added == oracle_added
    assert removed == oracle_removed
    assert changed.keys() == oracle_changed.keys()


@given(
    left_rows=st.lists(_ROW, min_size=0, max_size=6, unique_by=lambda row: row[0]),
    right_rows=st.lists(_ROW, min_size=0, max_size=6, unique_by=lambda row: row[0]),
)
@settings(max_examples=500, deadline=None)
def test_mirror_and_oracle(
    left_rows: list[tuple[int, str, int]],
    right_rows: list[tuple[int, str, int]],
    tmp_path: Path,
) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    _write(left, left_rows, kind="csv", shuffle=None)
    _write(right, right_rows, kind="csv", shuffle=None)
    forward, _header = diff(left, right, opts())
    backward, _header = diff(right, left, opts())
    assert _sort_body(_mirrored(_changes(forward))) == _sort_body(_without_ids(_changes(backward)))
    added, removed, changed = _engine_sets(left, right)
    oracle_added, oracle_removed, oracle_changed = diff_rows(left_rows, right_rows)
    assert added == oracle_added
    assert removed == oracle_removed
    assert set(changed) == set(oracle_changed)


@given(rows=st.lists(_ROW, min_size=1, max_size=6, unique_by=lambda row: row[0]))
@settings(max_examples=500, deadline=None)
def test_result_stable_under_order_memory_threads_and_format(
    rows: list[tuple[int, str, int]],
    tmp_path: Path,
) -> None:
    base_left = tmp_path / "left.csv"
    base_right = tmp_path / "right.csv"
    # A second logical table: flip the last integer so the diff is not always empty.
    other = [(row[0], row[1], row[2] + 1) for row in rows]
    _write(base_left, rows, kind="csv", shuffle=None)
    _write(base_right, other, kind="csv", shuffle=None)
    first, _header = diff(base_left, base_right, opts(), memory="25%", threads=1)
    second, _header = diff(base_left, base_right, opts(), memory="40", threads=2)
    assert first.sha256 == second.sha256
    shuffled_left = tmp_path / "left-shuffled.csv"
    shuffled_right = tmp_path / "right-shuffled.csv"
    _write(shuffled_left, rows, kind="csv", shuffle=1)
    _write(shuffled_right, other, kind="csv", shuffle=2)
    shuffled, _header = diff(shuffled_left, shuffled_right, opts())
    assert shuffled.canonical["changes"] == first.canonical["changes"]
    # Section 5 hashes the raw file bytes. A one-row table does not change when shuffled.
    bytes_changed = (
        shuffled_left.read_bytes() != base_left.read_bytes()
        or shuffled_right.read_bytes() != base_right.read_bytes()
    )
    assert (shuffled.sha256 != first.sha256) is bytes_changed
    pq_left = tmp_path / "left.parquet"
    pq_right = tmp_path / "right.parquet"
    _write(pq_left, rows, kind="parquet", shuffle=3)
    _write(pq_right, other, kind="parquet", shuffle=4)
    parquet, _header = diff(pq_left, pq_right, opts())
    assert parquet.canonical["changes"] == first.canonical["changes"]
    assert parquet.canonical["inputs"]["left"]["format"] == "parquet"  # type: ignore[index]
    assert parquet.sha256 != first.sha256


def _without_ids(changes: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{key: value for key, value in row.items() if key != "id"} for row in changes]


def _mirrored(changes: list[dict[str, object]]) -> list[dict[str, object]]:
    kind_swap = {"added": "removed", "removed": "added", "changed": "changed"}
    return [
        {
            "column": row["column"],
            "key": row["key"],
            "kind": kind_swap[str(row["kind"])],
            "new": row["old"],
            "old": row["new"],
        }
        for row in changes
    ]


def _sort_body(changes: list[dict[str, object]]) -> list[dict[str, object]]:
    return sorted(
        changes,
        key=lambda row: (repr(row["key"]), str(row["kind"]), str(row["column"])),
    )


def test_threads_subprocess_keeps_the_hash(tmp_path: Path) -> None:
    import os
    import subprocess

    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,n\n1,1\n2,2\n", encoding="utf-8")
    right.write_text("id,n\n1,1\n2,3\n", encoding="utf-8")
    hashes: list[str] = []
    for threads in ("1", "2"):
        env = os.environ.copy()
        env["POLARS_MAX_THREADS"] = threads
        report = tmp_path / f"r{threads}.json"
        completed = subprocess.run(
            [
                "datadiff",
                "diff",
                str(left),
                str(right),
                "--key",
                "id",
                "--format",
                "json",
                "-o",
                str(report),
                "--threads",
                threads,
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
        )
        assert completed.returncode == 1, completed.stderr
        import json

        payload = json.loads(report.read_text(encoding="utf-8"))
        hashes.append(payload["sha256"])
        if threads == "1":
            first_changes = payload["canonical"]["changes"]
        else:
            assert payload["canonical"]["changes"] == first_changes
            assert len({row["id"] for row in first_changes}) == len(first_changes)
    assert hashes[0] == hashes[1]


@given(rows=st.lists(_ROW, min_size=2, max_size=6, unique_by=lambda row: row[0]))
@settings(max_examples=500, deadline=None)
def test_hash_matches_when_partitioning_is_forced(
    rows: list[tuple[int, str, int]],
    tmp_path: Path,
) -> None:
    """A budget that spills must hash the same document as the in-memory join.

    ``32`` bytes holds one key of this schema and does not hold two full rows,
    so the spill path runs whenever the table has at least two keys.
    """
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    other = [(row[0], row[1], row[2] + 1) for row in rows]
    _write(left, rows, kind="csv", shuffle=None)
    _write(right, other, kind="csv", shuffle=None)
    in_memory, in_header = diff(left, right, opts(), memory="25%")
    spilled, spill_header = diff(left, right, opts(), memory="32")
    assert in_memory.sha256 == spilled.sha256
    assert in_memory.canonical["changes"] == spilled.canonical["changes"]
    spilled_ids = [row["id"] for row in spilled.canonical["changes"]]  # type: ignore[index]
    assert len(spilled_ids) == len(set(spilled_ids))
    assert in_header["partitions"] == 1
    assert int(str(spill_header["partitions"])) >= 2


def test_three_runs_share_one_hash(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_text("id,n\n1,1\n2,2\n3,3\n", encoding="utf-8")
    other = tmp_path / "b.csv"
    other.write_text("id,n\n3,9\n1,1\n2,2\n", encoding="utf-8")
    hashes = [diff(path, other, opts()).__getitem__(0).sha256 for _ in range(3)]
    assert hashes[0] == hashes[1] == hashes[2]


@pytest.mark.parametrize("fmt", ["text", "html", "json"])
def test_render_contains_sha(tmp_path: Path, fmt: str) -> None:
    from datadiff.api import render

    path = tmp_path / "a.csv"
    path.write_text("id\n1\n", encoding="utf-8")
    result, header = diff(path, path, opts())
    body = render(result, header, fmt)
    assert result.sha256 in body
