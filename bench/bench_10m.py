"""Fair 10M x 20 comparison.

The fixture is written once. Each timed run is a fresh process, so the peak
RSS is that tool's own ``ru_maxrss`` and not the generator or the other tool.

Two windows, median of three timed runs after one warmup:

- e2e: start from the Parquet paths. datadiff includes the read, the file
  SHA-256 and the report SHA-256. datacompy includes the read and PolarsCompare.
- compare: frames are already in memory. datadiff times the diff through the
  canonical document and skips the file read, the file SHA-256 and the report
  SHA-256. datacompy times PolarsCompare only.

``--profile`` (or ``DATADIFF_PROFILE=1``) prints datadiff's per-stage timings
on stderr. Those lines are not part of the hashed report.

datacompy is not a project dependency. Install it only where you run this:

    uv run --with datacompy python -m bench.bench_10m
"""

from __future__ import annotations

import argparse
import gc
import os
import resource
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from datadiff.memory import physical_ram_bytes


def _rss_mb() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if os.uname().sysname == "Linux":
        return rss / 1024
    return rss / (1024 * 1024)


def _options() -> object:
    from datadiff.model import build_options

    return build_options(
        keys=["id"],
        key_normalise=None,
        ignore=[],
        maps=[],
        tols=[],
        tol_cols=[],
        coercions=[],
        text_exact=False,
        trim=False,
        collapse_ws=False,
        ignore_case=None,
        null_tokens=None,
        empty_is_string=False,
        nan_unequal=False,
        signed_zero=False,
        delimiter=",",
        quote='"',
        no_header=False,
        encoding="utf-8",
        sheet=None,
        left_sheet=None,
        right_sheet=None,
        allow_dup_keys=None,
        null_key_as_value=False,
        exact_compare=False,
    )


def _once(mode: str, left: str, right: str, rows: int) -> int:
    expected = rows // 100
    if mode == "datadiff-e2e":
        from datadiff.api import diff

        started = _clock()
        result, header = diff(left, right, _options())  # type: ignore[arg-type]
        return _finish(started, _changed(result), expected, _partitions(header))
    if mode == "datadiff-compare":
        return _datadiff_compare(left, right, expected)
    if mode == "datacompy-e2e":
        return _datacompy(left, right, expected, preload=False)
    if mode == "datacompy-compare":
        return _datacompy(left, right, expected, preload=True)
    print(f"unknown mode {mode}", file=sys.stderr)
    return 2


def _clock() -> float:
    import time

    return time.perf_counter()


def _partitions(header: object) -> int | None:
    if not isinstance(header, dict):
        return None
    value = header.get("partitions")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _changed(result: object) -> int:
    canonical = result.canonical  # type: ignore[attr-defined]
    summary = canonical["summary"]
    changed = summary["changed"]
    if isinstance(changed, bool) or not isinstance(changed, int):
        return -1
    return changed


def _finish(started: float, changed: int, expected: int, partitions: int | None = None) -> int:
    elapsed = _clock() - started
    if changed != expected:
        print(f"unexpected changed count {changed}, expected {expected}", file=sys.stderr)
        return 2
    if partitions is None:
        print(f"{elapsed:.6f} {_rss_mb():.1f}")
    else:
        print(f"{elapsed:.6f} {_rss_mb():.1f} {partitions}")
    return 0


def _datadiff_compare(left: str, right: str, expected: int) -> int:
    import polars as pl
    from datadiff.engine import _diff_loaded
    from datadiff.hashing import file_sha256
    from datadiff.io import LoadedTable
    from datadiff.kinds import initial_kinds

    left_frame = pl.read_parquet(left)
    right_frame = pl.read_parquet(right)
    left_sha = file_sha256(left)
    right_sha = file_sha256(right)
    started = _clock()
    loaded_left = LoadedTable(
        left_frame.with_row_index("__row", offset=1),
        initial_kinds(left_frame),
        left_sha,
        "parquet",
        None,
        left,
        Path(left).stat().st_size,
    )
    loaded_right = LoadedTable(
        right_frame.with_row_index("__row", offset=1),
        initial_kinds(right_frame),
        right_sha,
        "parquet",
        None,
        right,
        Path(right).stat().st_size,
    )
    result, header = _diff_loaded(
        loaded_left,
        loaded_right,
        _options(),  # type: ignore[arg-type]
        memory="25%",
        threads=None,
        hash_document=False,
    )
    return _finish(started, _changed(result), expected, _partitions(header))


def _datacompy(left: str, right: str, expected: int, *, preload: bool) -> int:
    try:
        import datacompy
        import polars as pl
    except ImportError:
        print("datacompy is not installed", file=sys.stderr)
        return 3
    if preload:
        frame_left = pl.read_parquet(left)
        frame_right = pl.read_parquet(right)
        started = _clock()
    else:
        started = _clock()
        frame_left = pl.read_parquet(left)
        frame_right = pl.read_parquet(right)
    compared = datacompy.PolarsCompare(
        frame_left,
        frame_right,
        join_columns=["id"],
        abs_tol=0,
        rel_tol=0,
        cast_column_names_lower=False,
    )
    # df1_unq_rows is the rows only on the left, not the changed-cell count.
    # The bench's changed count is datadiff's; here we only check the compare ran.
    del compared, expected
    elapsed = _clock() - started
    print(f"{elapsed:.6f} {_rss_mb():.1f}")
    return 0


def _run_once(
    mode: str, left: Path, right: Path, rows: int, *, profile: bool
) -> tuple[float, float, int | None] | None:
    env = os.environ.copy()
    if profile and mode.startswith("datadiff"):
        env["DATADIFF_PROFILE"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "bench.bench_10m",
            "--rows",
            str(rows),
            "--once",
            mode,
            str(left),
            str(right),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    if completed.returncode == 3:
        return None
    if profile and completed.stderr:
        sys.stderr.write(completed.stderr)
    if completed.returncode != 0:
        sys.stderr.write(completed.stderr)
        sys.stderr.write(completed.stdout)
        raise SystemExit(completed.returncode or 1)
    fields = completed.stdout.split()
    partitions = int(fields[2]) if len(fields) > 2 else None
    return float(fields[0]), float(fields[1]), partitions


def _median(samples: list[float]) -> float:
    return statistics.median(samples)


def _report(tool: str, window: str, samples: list[tuple[float, float, int | None]]) -> None:
    times = [sample[0] for sample in samples]
    peaks = [sample[1] for sample in samples]
    partitions = [sample[2] for sample in samples if sample[2] is not None]
    partition_text = f" partitions={partitions}" if partitions else ""
    print(
        f"{tool} window={window} median_s={_median(times):.3f} "
        f"samples_s={[round(item, 3) for item in times]} "
        f"median_peak_rss_mb={_median(peaks):.1f} max_peak_rss_mb={max(peaks):.1f}"
        f"{partition_text}",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fair datadiff vs datacompy bench.")
    parser.add_argument("--rows", type=int, default=10_000_000)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--once", nargs=3, metavar=("MODE", "LEFT", "RIGHT"))
    args = parser.parse_args(argv)
    if args.once is not None:
        mode, left, right = args.once
        return _once(mode, left, right, args.rows)
    if args.rows < 1 or args.runs < 1:
        print("--rows and --runs must be >= 1", file=sys.stderr)
        return 2
    from fixtures.gen import bench_frames

    with tempfile.TemporaryDirectory(prefix="datadiff-bench10-") as raw:
        directory = Path(raw)
        print(f"generating {args.rows} x 20", flush=True)
        left, right = bench_frames(args.rows)
        left_path = directory / "left.parquet"
        right_path = directory / "right.parquet"
        left.write_parquet(left_path)
        right.write_parquet(right_path)
        del left, right
        gc.collect()
        ram = physical_ram_bytes()
        print(
            f"rows={args.rows} cols=20 changed_pct=1 runs={args.runs} "
            f"system={os.uname().sysname} machine={os.uname().machine} "
            f"ram_bytes={ram} cores={os.cpu_count()}",
            flush=True,
        )
        modes = (
            ("datadiff", "e2e", "datadiff-e2e"),
            ("datadiff", "compare", "datadiff-compare"),
            ("datacompy", "e2e", "datacompy-e2e"),
            ("datacompy", "compare", "datacompy-compare"),
        )
        results: dict[tuple[str, str], list[tuple[float, float, int | None]]] = {}
        for tool, window, mode in modes:
            probe = _run_once(mode, left_path, right_path, args.rows, profile=False)
            if probe is None:
                print(f"{tool} skipped (not installed)", flush=True)
                continue
            # The probe is the warmup. The median is the runs after it.
            taken: list[tuple[float, float, int | None]] = []
            for _ in range(args.runs):
                sample = _run_once(mode, left_path, right_path, args.rows, profile=args.profile)
                if sample is None:
                    print(f"{tool} skipped (not installed)", flush=True)
                    taken = []
                    break
                taken.append(sample)
            if not taken:
                continue
            results[(tool, window)] = taken
            _report(tool, window, taken)
        for window in ("e2e", "compare"):
            ours = results.get(("datadiff", window))
            theirs = results.get(("datacompy", window))
            if ours is None or theirs is None:
                print(f"ratio window={window} skipped", flush=True)
                continue
            their_median = _median([sample[0] for sample in theirs])
            our_median = _median([sample[0] for sample in ours])
            ratio = our_median / their_median if their_median else float("inf")
            print(
                f"ratio window={window} datadiff_over_datacompy={ratio:.3f} "
                f"datadiff_s={our_median:.3f} datacompy_s={their_median:.3f}",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
