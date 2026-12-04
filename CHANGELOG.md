# Changelog

## Unreleased

`REPORT_FORMAT_VERSION` is `"2"`. Format 1 reports are rejected by `verify` with DD009 and are not re-run. The canonical document is now a shared envelope (`schema/report-v2.json`): `format_version`, `engine` (`"table"`, with `"tree"` reserved), `inputs` (`sha256`, `size`, `format`, `sheet`; path is not hashed), `options`, `summary`, and `changes`. Table reports still carry `schema`, `column_stats` and `duplicates`.

Each change has a stable id: the first 32 hex characters of SHA-256 over the RFC 8785 encoding of `{column, engine, key, new, old}`. `key` in that preimage is the lowercase hex of the canonical key bytes. Added and removed rows are one change (`column` is null); each changed cell is its own change. The id does not depend on run, OS, thread count or partition count. `summary` counts rows, not change objects.

`datadiff table` is the table diff. `datadiff diff` is an alias with the same output and no extra text. `datadiff verify` dispatches on `engine`. `datadiff tree` exits 2 with DD011. `datadiff doctor` is unchanged apart from listing the new plugin groups and DD011.

Public API (`datadiff.api`): `diff_tables(...)`, `Report.load(path)`, `Report.verify(left, right)`, and `diff_trees(...)` which raises `NotImplementedError`. `diff` and `verify` still work and do not warn. `diff` calls `diff_tables`.

Plugin groups now also include `datadiff.on_result` (a copy of the frozen result, before rendering) and `datadiff.commands` (a Click command). Readers, renderers and rules are unchanged.

The licence is Apache-2.0 (`LICENSE`). Copyright 2026 Dylan Watts.

Hashing of the envelope and change ids lives in `datadiff.envelope`, which a later tree engine can reuse. The table value codec remains `datadiff.hashing`.

The compare joins keys and the row hash, then reads full columns only for added, removed, and differing rows. Exact-column statistics are one pass over the hash-differing rows. Duplicate keys are grouped only where `is_duplicated` is true. `--memory` estimates the working set from column widths, so a tight budget spills. `datadiff diff --profile` and `DATADIFF_PROFILE=1` print stage timings to stderr. They are not hashed.

`make bench-10m` writes the fixture once and times datadiff and, when it is installed, datacompy in fresh processes. Each tool reports an end-to-end window and a compare-only window.

## 0.1.0 — 2026-11-23

Initial release. Python 3.12, Polars 2.1.0, fastexcel 0.21.0, rfc8785 0.1.4, click 8.5.1.

Public API, `datadiff.api` only:

- `diff(left, right, options, *, memory="25%", threads=None) -> (DiffResult, header)`
- `render(result, header, fmt, *, max_show=None) -> str`
- `verify(report, left, right) -> VerifyResult`
- `doctor(paths=()) -> str`
- `DiffResult`, `Options`, `VerifyResult`

`REPORT_FORMAT_VERSION` is `"1"`. `ENGINE_VERSION` is `0.1.0`.

CLI: `datadiff diff`, `datadiff verify`, `datadiff doctor`.
