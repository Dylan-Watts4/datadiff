"""Unit coverage for errors, schema rules, text fixtures and verify."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest
from datadiff.api import diff, render, verify
from datadiff.errors import DatadiffError
from fixtures.gen import _opts as opts
from fixtures.gen import (
    write_big_ints,
    write_bom_crlf_quoted,
    write_cross_format,
    write_duplicates,
    write_empty,
    write_excel_dates,
    write_float_edges,
    write_header_only,
    write_no_bom,
    write_null_keys,
)


def test_bom_crlf_and_plain_round_trip(tmp_path: Path) -> None:
    bom = write_bom_crlf_quoted(tmp_path)
    plain = write_no_bom(tmp_path)
    same = diff(bom, bom, opts())
    assert same[0].canonical["summary"]["identical"] is True  # type: ignore[index]
    changed = diff(bom, plain, opts())
    summary = changed[0].canonical["summary"]
    assert isinstance(summary, dict)
    assert summary["identical"] is False


def test_quoted_newline_is_preserved(tmp_path: Path) -> None:
    bom = write_bom_crlf_quoted(tmp_path)
    other = tmp_path / "flat.csv"
    other.write_text("id,note\n1,line1 line2\n2,plain\n", encoding="utf-8")
    result, _header = diff(bom, other, opts())
    changed = [
        row
        for row in result.canonical["changes"]  # type: ignore[index]
        if row["kind"] == "changed" and row["column"] == "note"
    ]
    assert changed
    note = changed[0]["old"]
    assert note[0] == "str"
    assert "\n" in note[1]


def test_duplicate_and_null_keys(tmp_path: Path) -> None:
    dup = write_duplicates(tmp_path)
    with pytest.raises(DatadiffError) as caught:
        diff(dup, dup, opts())
    assert caught.value.code == "DD004"
    assert "data_rows" in caught.value.details[0]
    kept, _header = diff(dup, dup, opts(allow_dup_keys="first"))
    dropped = kept.canonical["summary"]["duplicate_rows_dropped"]  # type: ignore[index]
    assert dropped == {"left": 1, "right": 1}
    nulls = write_null_keys(tmp_path)
    with pytest.raises(DatadiffError) as null_caught:
        diff(nulls, nulls, opts())
    assert null_caught.value.code == "DD005"
    allowed, _header = diff(nulls, nulls, opts(null_key_as_value=True))
    assert allowed.canonical["summary"]["identical"] is True  # type: ignore[index]


def test_empty_and_header_only(tmp_path: Path) -> None:
    empty = write_empty(tmp_path)
    with pytest.raises(DatadiffError) as caught:
        diff(empty, empty, opts())
    assert caught.value.code == "DD001"
    header = write_header_only(tmp_path)
    result, _header = diff(header, header, opts())
    assert result.canonical["summary"]["identical"] is True  # type: ignore[index]
    data = tmp_path / "data.csv"
    data.write_text("id,v\n1,2\n", encoding="utf-8")
    added, _header = diff(header, data, opts())
    summary = added.canonical["summary"]
    assert isinstance(summary, dict)
    assert summary["added"] == 1
    assert summary["schema_changes"] == 0


def test_excel_dates_and_serials(tmp_path: Path) -> None:
    path = write_excel_dates(tmp_path)
    result, _header = diff(path, path, opts())
    columns = result.canonical["schema"]["columns"]  # type: ignore[index]
    kinds = {column["name"]: column["left_type"] for column in columns}
    assert kinds["when"] == "datetime"
    assert kinds["serial"] == "f64"
    assert result.canonical["summary"]["identical"] is True  # type: ignore[index]


def test_float_edges_and_big_ints(tmp_path: Path) -> None:
    left, right = write_float_edges(tmp_path)
    result, _header = diff(left, right, opts())
    changed = [
        row
        for row in result.canonical["changes"]  # type: ignore[index]
        if row["kind"] == "changed"
    ]
    assert isinstance(changed, list)
    changed_ids = {row["key"]["id"][1] for row in changed}
    # -0/+0 and NaN match. Opposite inf and the one-ulp f64/f32 pairs do not.
    assert changed_ids == {"4", "5", "6"}
    stats = result.canonical["column_stats"]
    assert isinstance(stats, dict)
    assert stats["f32"]["max_ulp"] == "1"
    big_left, big_right = write_big_ints(tmp_path)
    big, _header = diff(big_left, big_right, opts())
    cells = next(
        row
        for row in big.canonical["changes"]  # type: ignore[index]
        if row["column"] == "v"
    )
    assert cells["old"] == ["i64", "9007199254740993"] or cells["new"][0] == "i64"
    assert any(
        value[1] in {"9007199254740993", "-9223372036854775808", "-9223372036854775807"}
        for value in (cells["old"], cells["new"])
    )


def test_same_strings_across_csv_xlsx_parquet(tmp_path: Path) -> None:
    csv_path, xlsx_path, parquet_path = write_cross_format(tmp_path)
    for left, right in (
        (csv_path, xlsx_path),
        (csv_path, parquet_path),
        (xlsx_path, parquet_path),
    ):
        result, _header = diff(left, right, opts())
        assert result.canonical["summary"]["identical"] is True  # type: ignore[index]


def test_int_float_cast_and_string_mismatch(tmp_path: Path) -> None:
    left = tmp_path / "i.parquet"
    right = tmp_path / "f.parquet"
    pl.DataFrame({"id": [1], "v": pl.Series([4], dtype=pl.Int64)}).write_parquet(left)
    pl.DataFrame({"id": [1], "v": pl.Series([4.5], dtype=pl.Float64)}).write_parquet(right)
    result, _header = diff(left, right, opts())
    summary = result.canonical["summary"]
    assert isinstance(summary, dict)
    assert summary["schema_changes"] == 1
    assert summary["changed"] == 1
    huge = tmp_path / "huge.parquet"
    pl.DataFrame({"id": [1], "v": pl.Series([2**60], dtype=pl.Int64)}).write_parquet(huge)
    with pytest.raises(DatadiffError) as caught:
        diff(huge, right, opts())
    assert caught.value.code == "DD006"
    text = tmp_path / "text.csv"
    text.write_text("id,v\n1,hello\n", encoding="utf-8")
    number = tmp_path / "num.csv"
    number.write_text("id,v\n1,5\n", encoding="utf-8")
    mismatched, _header = diff(text, number, opts())
    column = mismatched.canonical["schema"]["columns"][1]  # type: ignore[index]
    assert column["status"] == "type_changed"
    assert column["compare_type"] is None
    assert [row for row in mismatched.canonical["changes"] if row["kind"] == "changed"] == []  # type: ignore[index]


def test_map_ignore_coerce_and_trim(tmp_path: Path) -> None:
    left = tmp_path / "l.csv"
    right = tmp_path / "r.csv"
    left.write_text("id,name,skip\n1, Ada ,x\n", encoding="utf-8")
    right.write_text("id,person,skip\n1,ada,y\n", encoding="utf-8")
    result, _header = diff(
        left,
        right,
        opts(maps=["name=person"], ignore=["skip"], trim=True, ignore_case=["name"]),
    )
    assert result.canonical["summary"]["identical"] is True  # type: ignore[index]
    coerced_left = tmp_path / "c1.csv"
    coerced_right = tmp_path / "c2.csv"
    coerced_left.write_text("id,v\n1,10\n", encoding="utf-8")
    coerced_right.write_text("id,v\n1,10.0\n", encoding="utf-8")
    # The second file is inferred as float. Coerce both to int.
    coerced, _header = diff(coerced_left, coerced_right, opts(coercions=["v:int"]))
    assert [row for row in coerced.canonical["changes"] if row["kind"] == "changed"] == []  # type: ignore[index]


def test_missing_key_sheet_and_bad_option(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_text("id,v\n1,2\n", encoding="utf-8")
    other = tmp_path / "b.csv"
    other.write_text("v\n2\n", encoding="utf-8")
    with pytest.raises(DatadiffError) as missing:
        diff(path, other, opts())
    assert missing.value.code == "DD003"
    book = tmp_path / "t.xlsx"
    write_excel_dates(tmp_path)
    # write_excel_dates already created dates.xlsx; ask for a missing sheet.
    with pytest.raises(DatadiffError) as sheet:
        diff(tmp_path / "dates.xlsx", tmp_path / "dates.xlsx", opts(sheet="missing"))
    assert sheet.value.code == "DD007"
    del book
    with pytest.raises(DatadiffError) as bad:
        diff(path, path, opts(encoding="latin1"))
    assert bad.value.code == "DD010"


def test_verify_round_trip_and_mismatch(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,v\n1,1\n", encoding="utf-8")
    right.write_text("id,v\n1,2\n", encoding="utf-8")
    result, header = diff(left, right, opts())
    report = tmp_path / "r.json"
    report.write_text(render(result, header, "json"), encoding="utf-8")
    ok = verify(report, left, right)
    assert ok.exit_code == 0
    right.write_text("id,v\n1,3\n", encoding="utf-8")
    bad = verify(report, left, right)
    assert bad.exit_code == 1
    assert "input right" in bad.message or "hash" in bad.message


def test_json_report_shape(tmp_path: Path) -> None:
    left = tmp_path / "a.csv"
    right = tmp_path / "b.csv"
    left.write_text("id,v\n1,1\n", encoding="utf-8")
    right.write_text("id,v\n1,1\n", encoding="utf-8")
    result, header = diff(left, right, opts())
    payload = json.loads(render(result, header, "json"))
    assert set(payload) == {"canonical", "sha256", "header"}
    assert "paths" in payload["header"]
    assert "partitions" in payload["header"]
    assert payload["sha256"] == result.sha256
    canonical = payload["canonical"]
    assert "generated_at" not in json.dumps(canonical)
    assert canonical["format_version"] == "2"
    assert canonical["engine"] == "table"
    assert "path" not in canonical["inputs"]["left"]
    assert "path" not in canonical["inputs"]["right"]
    assert isinstance(canonical["inputs"]["left"]["size"], int)


def test_column_stats_for_equal_null_and_tolerance(tmp_path: Path) -> None:
    same = tmp_path / "same.parquet"
    pl.DataFrame({"id": [1, 2], "n": [1, 2]}).write_parquet(same)
    identical, _header = diff(same, same, opts())
    assert identical.canonical["column_stats"] == {  # type: ignore[index]
        "n": {"max_abs": "0", "max_rel": "0", "max_ulp": None}
    }
    nan_path = tmp_path / "nan.parquet"
    pl.DataFrame({"id": [1], "x": [float("nan")]}).write_parquet(nan_path)
    nan_only, _header = diff(nan_path, nan_path, opts())
    assert nan_only.canonical["column_stats"] == {  # type: ignore[index]
        "x": {"max_abs": None, "max_rel": None, "max_ulp": None}
    }
    left = tmp_path / "mix-l.parquet"
    right = tmp_path / "mix-r.parquet"
    pl.DataFrame({"id": [1, 2, 3], "n": [1, None, 5]}).write_parquet(left)
    pl.DataFrame({"id": [1, 2, 3], "n": [1, None, None]}).write_parquet(right)
    mixed, _header = diff(left, right, opts())
    assert mixed.canonical["column_stats"]["n"]["max_abs"] == "0"  # type: ignore[index]
    tol_left = tmp_path / "tol-l.parquet"
    tol_right = tmp_path / "tol-r.parquet"
    pl.DataFrame({"id": [1], "v": [1.0]}).write_parquet(tol_left)
    pl.DataFrame({"id": [1], "v": [1.0001]}).write_parquet(tol_right)
    within, _header = diff(tol_left, tol_right, opts(tols=["abs:0.01"]))
    assert within.canonical["summary"]["changed"] == 0  # type: ignore[index]
    assert within.canonical["column_stats"]["v"]["max_abs"] != "0"  # type: ignore[index]


def test_profile_flag_keeps_the_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "a.csv"
    path.write_text("id,n\n1,1\n2,2\n", encoding="utf-8")
    monkeypatch.delenv("DATADIFF_PROFILE", raising=False)
    quiet, _header = diff(path, path, opts())
    monkeypatch.setenv("DATADIFF_PROFILE", "1")
    noisy, _header = diff(path, path, opts())
    assert quiet.sha256 == noisy.sha256


def test_ten_million_row_budget_spills_below_16gb() -> None:
    """The 10M x 20 working set is larger than 25% of 16 GB and smaller than 25% of 64 GB."""
    from datadiff.engine import _choose_partitions, _working_set

    kinds = {"id": "i64"}
    kinds.update({f"n{index:02d}": "i64" for index in range(13)})
    kinds.update({f"s{index:02d}": "str" for index in range(6)})
    working, key_row = _working_set(10_000_000, 10_000_000, kinds, ("id",))
    small = _choose_partitions(10_000_000, 10_000_000, working, key_row, 4 * 1024**3)
    large = _choose_partitions(10_000_000, 10_000_000, working, key_row, 16 * 1024**3)
    assert small >= 2
    assert large == 1


def test_memory_budget_too_small(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_text("id,v\n1,1\n2,2\n", encoding="utf-8")
    with pytest.raises(DatadiffError) as caught:
        diff(path, path, opts(), memory="1")
    assert caught.value.code == "DD008"
