"""1M x 20 smoke benchmark.

Median of five timed runs after one warmup. Each timed run is a fresh process
so the peak RSS is the diff, not the generator. The design target on a laptop
is 10 seconds. A median above 20 seconds misses that target by more than twice.
"""

from __future__ import annotations

import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from datadiff.model import Options, build_options
from fixtures.gen import bench_frames


def _options() -> Options:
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


def _once(left: str, right: str) -> int:
    from datadiff.api import diff

    started = time.perf_counter()
    result, _header = diff(left, right, _options())
    elapsed = time.perf_counter() - started
    changed = result.canonical["summary"]["changed"]  # type: ignore[index]
    if changed != 10_000:
        print(f"unexpected changed count {changed}", file=sys.stderr)
        return 2
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = rss / 1024 if os.uname().sysname == "Linux" else rss / (1024 * 1024)
    print(f"{elapsed:.6f} {rss_mb:.1f}")
    return 0


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--once":
        return _once(sys.argv[2], sys.argv[3])
    with tempfile.TemporaryDirectory(prefix="datadiff-bench-") as raw:
        directory = Path(raw)
        left, right = bench_frames(1_000_000)
        left_path = directory / "left.parquet"
        right_path = directory / "right.parquet"
        left.write_parquet(left_path)
        right.write_parquet(right_path)
        del left, right
        samples: list[float] = []
        peaks: list[float] = []
        for _ in range(6):
            completed = subprocess.run(
                [sys.executable, "-m", "bench.bench_1m", "--once", str(left_path), str(right_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if completed.returncode != 0:
                sys.stderr.write(completed.stderr)
                return completed.returncode or 1
            elapsed_text, rss_text = completed.stdout.split()
            samples.append(float(elapsed_text))
            peaks.append(float(rss_text))
        timed = samples[1:]
        median = statistics.median(timed)
        status = "PASS" if median < 10 else "FAIL"
        print(
            "cloud_vm=1 "
            f"rows=1000000 cols=20 changed_pct=1 "
            f"median_s={median:.3f} samples_s={[round(sample, 3) for sample in timed]} "
            f"peak_rss_mb={max(peaks):.1f} target_s=10 status={status}"
        )
        if median > 20:
            print("STOP: 1M median is more than 2x the 10s target", file=sys.stderr)
            return 2
        return 0 if median < 10 else 1


if __name__ == "__main__":
    raise SystemExit(main())
