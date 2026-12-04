# datadiff

datadiff compares two local tables on a key and writes a text, JSON, or HTML report. The SHA-256 of the report can be reproduced from the same files and the same options. Inputs are CSV, XLSX, and Parquet. The program reads only the files you pass it. It does not open a network connection and it does not send telemetry.

Version 0.1.0. Python 3.12. The table engine is implemented. The tree engine, for files and folders, is not: `datadiff tree` exits 2 with error `DD011`, and `datadiff.api.diff_trees` raises `NotImplementedError`.

Licence: Apache-2.0. Copyright 2026 Dylan Watts. See `LICENSE`.

## Install

From a checkout of this repository:

```bash
uv python install 3.12
uv sync --locked
uv run datadiff doctor
```

`uv sync --locked` installs the versions pinned in `uv.lock`, including the development tools used by `make lint` and `make test`. There is no PyPI release of this package. Run it from the checkout with `uv run`.

## Quickstart

From the repository root:

```bash
printf 'id,name,qty\n1,ada,1\n2,grace,2\n3,linus,3\n' > left.csv
printf 'id,name,qty\n2,grace,2\n3,LINUS,9\n4,edsger,1\n' > right.csv
uv run datadiff table left.csv right.csv --key id
uv run datadiff diff left.csv right.csv --key id --format json -o report.json
uv run datadiff verify report.json left.csv right.csv
uv run datadiff doctor left.csv
```

`table` is the table engine. `diff` is an alias: same arguments, same output. `verify` re-reads the two inputs, re-runs the engine named in the report, and compares SHA-256 values. `doctor` prints the version, the runtime limits, the error codes, and a format sniff of any paths you pass.

`datadiff tree` is reserved and is not implemented:

```bash
uv run datadiff tree
```

That command exits 2 and prints `DD011`.

Exit codes for `table` and `diff`: 0 when the tables match, 1 when they differ, 2 on error. A difference is a row that was added, removed, or changed, or a column that exists on only one side or changed type. Exit codes for `verify`: 0 when the hash matches, 1 when it does not, 2 on error.

Delete `left.csv`, `right.csv`, and `report.json` when you are done. They are sample inputs, not part of the package.

## Python API

The public API is `datadiff.api`.

```bash
uv run python - <<'PY'
from pathlib import Path

from datadiff.api import diff_tables, render, verify
from datadiff.model import Options

options = Options(keys=("id",))
result, header = diff_tables("left.csv", "right.csv", options)
print(render(result, header, "text"))
Path("report.json").write_text(render(result, header, "json"), encoding="utf-8")
outcome = verify("report.json", "left.csv", "right.csv")
print(outcome.ok, outcome.exit_code)
PY
```

`diff_tables` returns the hashed result and an unhashed header. `diff` is an alias of `diff_tables`. `render` accepts `"text"`, `"json"`, or `"html"`. `verify` returns a `VerifyResult` with `ok`, `message`, and `exit_code`. `doctor()` returns the same text as the `doctor` command. `Report.load` reads a JSON report. `diff_trees` is the tree-engine stub and raises `NotImplementedError`.

`Options` is the set of switches that are hashed. `build_options` in `datadiff.model` parses the same strings the CLI accepts. Resource flags such as `--memory`, `--threads`, and `--max-show` are arguments of `diff_tables` or `render`. They are not part of `Options` and they are not hashed.

## What the hash covers

A JSON report is `{"canonical": ..., "sha256": ..., "header": ...}`. `sha256` is the SHA-256 of the RFC 8785 encoding of `canonical`. The header (paths, time, hostname, threads, `--memory`, partition count, timings) is not hashed. `--max-show` and the render format are not hashed. Input paths are header-only.

`canonical` is the format 2 envelope: `format_version`, `engine` (`"table"` for a table report; `"tree"` is reserved and not implemented), `inputs` (`sha256`, `size`, `format`, and `sheet` for a workbook), `options`, `summary`, and `changes`. Each change has a stable `id`: the first 32 hex characters of SHA-256 over the RFC 8785 encoding of engine, canonical key bytes, column, and the old and new encoded values. Added and removed rows are one change each (`column` is null). A changed cell is its own change. The same id is produced across runs, operating systems, thread counts, and partition counts. Ids are unique inside one report. The schema is `schema/report-v2.json`.

`summary.added`, `summary.removed`, and `summary.changed` count rows. A row with two changed cells counts as one changed row and two change objects. Changes are ordered by canonical key bytes, then kind (removed, changed, added), then column name.

The same logical rows written in a different order, or saved as CSV instead of Parquet, produce the same `changes` (including ids) and a different report hash, because the file bytes changed. Re-running the same files with a different `--threads` or `--memory` keeps the hash.

Cell values are stored as `[type, text]`. Floats are IEEE hex, so NaN, infinities, and `-0` survive. Renderers show decimal.

`verify` rejects a format 1 report with `DD009`. It does not re-run the old document. A format 2 report whose `engine` is `"tree"` is `DD011`, because that engine is not implemented.

## Behaviour

Normalisation order: rename columns with `--map`, drop `--ignore`, coerce, then string NFC / trim / collapse / case-fold, then apply CSV null tokens to strings. Parquet and XLSX keep their own nulls.

A duplicate key is `DD004`. `--allow-dup-keys first` keeps the first data row and records the count. A null key is `DD005` unless `--null-key-as-value`.

`--tol` modes are `abs`, `rel`, and `ulp`. A cell matches if any given mode passes. `ulp` is counted at the column's own width. NaN equals NaN unless `--nan-unequal`. `-0` equals `+0` unless `--signed-zero`. With `--signed-zero`, a `-0`/`+0` change can show a max abs, rel, and ulp of 0, because IEEE subtraction and the ordered-ulp map both treat them as equal.

An integer column and a float column are compared as float64 when every absolute integer is at most 2^53. A larger integer is `DD006`. A string and a number are not cast unless you pass `--coerce`. Decimal values compare numerically, and the report keeps each side's scale. Different scales are a schema change.

XLSX, via fastexcel: a date-formatted cell becomes a datetime, including a date-only cell at midnight. A general-format serial stays a float. A sheet is limited to 1,048,576 rows. A larger input has to be CSV or Parquet.

`--memory` chooses an in-memory join or a partitioned spill. The first read of a file is still in memory. This version does not stream the CSV parse.

`--profile`, or `DATADIFF_PROFILE=1`, prints stage timings to stderr. Those timings are not hashed.

## CLI

```text
datadiff table LEFT RIGHT --key COL[,COL...] [options]
datadiff diff LEFT RIGHT --key COL[,COL...] [options]
datadiff verify REPORT.json LEFT RIGHT
datadiff doctor [PATH...]
datadiff tree [PATH...]    # not implemented; exits 2 with DD011
```

Common options: `--key`, `--key-normalise`, `--ignore`, `--map LEFTCOL=RIGHTCOL`, `--tol MODE:VAL`, `--tol-col COL=MODE:VAL`, `--coerce COL:TYPE`, `--text-exact`, `--trim`, `--collapse-ws`, `--ignore-case`, `--null-token`, `--empty-is-string`, `--nan-unequal`, `--signed-zero`, `--delimiter`, `--quote`, `--no-header`, `--encoding`, `--sheet`, `--left-sheet`, `--right-sheet`, `--format text|json|html`, `-o FILE`, `--max-show`, `--memory`, `--threads`, `--allow-dup-keys first`, `--null-key-as-value`, `--exact-compare`, `--profile`.

`datadiff --help` and `datadiff table --help` list them.

## Error codes

| Code | Meaning |
| --- | --- |
| DD001 | Unreadable file |
| DD002 | Unsupported format |
| DD003 | Key column missing |
| DD004 | Duplicate key |
| DD005 | Null key |
| DD006 | Coercion failed |
| DD007 | XLSX sheet missing |
| DD008 | Memory budget or spill failure |
| DD009 | Verify rejected the report: engine major version mismatch, or format is not 2 (format 1 is rejected) |
| DD010 | Bad option |
| DD011 | Engine or command is not implemented (`datadiff tree`, or a report whose engine is `tree`) |

## Extension points

`datadiff.plugins` loads these entry-point groups: `datadiff.readers`, `datadiff.renderers`, `datadiff.rules`, `datadiff.on_result` (called with a copy of the frozen result before rendering), and `datadiff.commands` (a Click command added under the entry-point name). Built-in CSV, XLSX, and Parquet readers, and the text, JSON, and HTML renderers, are imported directly. They are not registered as entry points. `datadiff doctor` lists the names installed in each group. This package ships with no plugins registered.

## Tests

```bash
make lint
make test
```

`make lint` runs `ruff check`, `ruff format --check`, and `mypy --strict datadiff/`. `make test` runs the unit tests, the golden reports, and the Hypothesis properties (500 examples each).

`make golden-update` rewrites `tests/goldens`. Use it only in a change that also bumps `REPORT_FORMAT_VERSION`.

```bash
make licences
make bench
```

`make licences` fails the build if a dependency is GPL, AGPL, or SSPL, and rewrites `THIRD_PARTY_NOTICES`. `make bench` is a local smoke of one million rows by 20 columns. It is not part of `make test`.

## Layout

| Path | Role |
| --- | --- |
| `datadiff/api.py` | Public API |
| `datadiff/cli.py` | CLI |
| `datadiff/engine.py` | Table comparison |
| `datadiff/envelope.py` | Report hash, change ids, verify |
| `schema/report-v2.json` | Format 2 report schema |
| `tests/` | Unit, golden, and property tests |
| `CHANGELOG.md` | Behaviour and API history |
