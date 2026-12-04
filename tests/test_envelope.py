"""Report envelope, stable change ids, and the reserved tree engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from datadiff.api import Report, diff, diff_tables, diff_trees, render, verify
from datadiff.envelope import CHANGE_ID_HEX_LENGTH, canonical_bytes, change_id, document_sha256
from datadiff.errors import DatadiffError
from datadiff.hashing import key_bytes
from fixtures.gen import _opts as opts
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.test_properties import _ROW, _write

_SCHEMA = Path(__file__).resolve().parents[1] / "schema" / "report-v2.json"


def test_change_id_is_truncated_jcs_sha256() -> None:
    samples: list[tuple[str, bytes, str | None, object, object]] = [
        ("table", b"\x12\x00\x00\x00\x011", "n", ["i64", "1"], ["i64", "2"]),
        ("table", b"\x00\xff", None, None, {"b": ["str", 'a"b'], "a": ["str", "x\n"]}),
        ("table", b"k", "c", ["i64", "1"], ["str", "héllo\t"]),
        ("tree", b"", "", ["str", ""], None),
        ("table", b"\x01", "n", ["str", "\\\b\f\r\x01"], ["str", ""]),
        (
            "table",
            b"row",
            None,
            {"\U0001f600": ["str", "emoji"], "\ue000": ["str", "private"]},
            None,
        ),
    ]
    for engine, key, column, old, new in samples:
        payload = {
            "column": column,
            "engine": engine,
            "key": key.hex(),
            "new": new,
            "old": old,
        }
        digest = document_sha256(payload)
        assert change_id(engine, key, column, old, new) == digest[:CHANGE_ID_HEX_LENGTH]
        assert canonical_bytes(payload).startswith(b"{")
    assert len(digest) == 64


def test_table_change_id_matches_the_row(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,n\n1,1\n", encoding="utf-8")
    right.write_text("id,n\n1,2\n", encoding="utf-8")
    result, _header = diff_tables(left, right, opts())
    changes = result.canonical["changes"]
    assert isinstance(changes, list) and len(changes) == 1
    change = changes[0]
    assert isinstance(change, dict)
    ident = change_id(
        "table",
        key_bytes([(1, "i64")], signed_zero=False),
        "n",
        ["i64", "1"],
        ["i64", "2"],
    )
    assert change["id"] == ident
    assert change["column"] == "n"
    assert result.canonical["format_version"] == "2"
    assert result.canonical["engine"] == "table"
    assert "path" not in result.canonical["inputs"]["left"]  # type: ignore[index]


def test_diff_trees_is_a_placeholder() -> None:
    with pytest.raises(NotImplementedError, match="tree engine"):
        diff_trees(Path("a"), Path("b"))


def test_verify_rejects_format_1(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,n\n1,1\n", encoding="utf-8")
    right.write_text("id,n\n1,2\n", encoding="utf-8")
    report = tmp_path / "v1.json"
    report.write_text(
        json.dumps(
            {
                "canonical": {
                    "report_format_version": "1",
                    "engine_version": "0.1.0",
                    "options": {},
                },
                "sha256": "ab",
                "header": {"paths": {"left": str(left)}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(DatadiffError) as caught:
        verify(report, left, right)
    assert caught.value.code == "DD009"
    assert "format 1" in caught.value.message
    loaded = Report.load(report)
    with pytest.raises(DatadiffError) as via_report:
        loaded.verify(left, right)
    assert via_report.value.code == "DD009"


def test_report_load_and_verify(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,n\n1,1\n", encoding="utf-8")
    right.write_text("id,n\n1,2\n", encoding="utf-8")
    result, header = diff(left, right, opts())
    path = tmp_path / "r.json"
    path.write_text(render(result, header, "json"), encoding="utf-8")
    loaded = Report.load(path)
    assert loaded.sha256 == result.sha256
    assert loaded.verify(left, right).exit_code == 0
    tree = dict(loaded.canonical)
    tree["engine"] = "tree"
    tree_path = tmp_path / "tree.json"
    # The stored hash will not match, but dispatch rejects the engine first.
    tree_path.write_text(
        json.dumps({"canonical": tree, "sha256": loaded.sha256, "header": {}}),
        encoding="utf-8",
    )
    with pytest.raises(DatadiffError) as caught:
        verify(tree_path, left, right)
    assert caught.value.code == "DD011"


def test_schema_required_fields_match_a_report(tmp_path: Path) -> None:
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    required = schema["$defs"]["envelope"]["required"]
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,n\n1,1\n", encoding="utf-8")
    right.write_text("id,n\n1,9\n", encoding="utf-8")
    result, _header = diff_tables(left, right, opts())
    for field in required:
        assert field in result.canonical
    change_required = schema["$defs"]["change"]["required"]
    changes = result.canonical["changes"]
    assert isinstance(changes, list) and changes
    for field in change_required:
        assert field in changes[0]
    assert schema["$defs"]["change"]["properties"]["id"]["pattern"] == "^[0-9a-f]{32}$"
    assert "path" not in schema["$defs"]["input"]["properties"]


def test_on_result_hook_sees_a_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def hook(result: object) -> None:
        assert result.sha256
        seen.append(result.sha256)  # type: ignore[attr-defined]
        result.canonical["summary"] = {"tampered": True}  # type: ignore[attr-defined]

    monkeypatch.setattr(
        "datadiff.plugins.load_plugins",
        lambda group: [("hook", hook)] if group == "datadiff.on_result" else [],
    )
    path = tmp_path / "a.csv"
    path.write_text("id,n\n1,1\n", encoding="utf-8")
    result, header = diff(path, path, opts())
    body = render(result, header, "json")
    assert seen == [result.sha256]
    assert "tampered" not in body
    assert result.canonical["summary"] != {"tampered": True}  # type: ignore[index]


def test_command_plugin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import click
    from datadiff.cli import main

    @click.command("extra")
    def extra() -> None:
        click.echo("extra-ok")

    monkeypatch.setattr(
        "datadiff.plugins.load_plugins",
        lambda group: [("extra", extra)] if group == "datadiff.commands" else [],
    )
    main(["extra"])
    assert "extra-ok" in capsys.readouterr().out


@given(rows=st.lists(_ROW, min_size=2, max_size=6, unique_by=lambda row: row[0]))
@settings(max_examples=500, deadline=None)
def test_change_ids_stable_under_shuffle_threads_and_partitions(
    rows: list[tuple[int, str, int]],
    tmp_path: Path,
) -> None:
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    other = [(row[0], row[1], row[2] + 1) for row in rows]
    _write(left, rows, kind="csv", shuffle=None)
    _write(right, other, kind="csv", shuffle=None)
    base, _header = diff(left, right, opts(), memory="25%", threads=1)
    threaded, _header = diff(left, right, opts(), memory="25%", threads=2)
    spilled, spill_header = diff(left, right, opts(), memory="32", threads=1)
    shuffled_left = tmp_path / "left-shuffled.csv"
    shuffled_right = tmp_path / "right-shuffled.csv"
    _write(shuffled_left, rows, kind="csv", shuffle=7)
    _write(shuffled_right, other, kind="csv", shuffle=11)
    shuffled, _header = diff(shuffled_left, shuffled_right, opts(), threads=1)
    assert int(str(spill_header["partitions"])) >= 2
    base_changes = base.canonical["changes"]
    assert isinstance(base_changes, list)
    ids = [row["id"] for row in base_changes if isinstance(row, dict)]
    assert len(ids) == len(set(ids))
    assert all(isinstance(item, str) and len(item) == CHANGE_ID_HEX_LENGTH for item in ids)
    assert base_changes == threaded.canonical["changes"]
    assert base_changes == spilled.canonical["changes"]
    assert base_changes == shuffled.canonical["changes"]
    assert base.sha256 == threaded.sha256 == spilled.sha256
