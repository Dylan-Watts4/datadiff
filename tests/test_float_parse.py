"""CSV float parsing must match Python's correctly rounded float()."""

from __future__ import annotations

import math
import random
import struct
from pathlib import Path

import polars as pl


def test_polars_csv_floats_match_python(tmp_path: Path) -> None:
    rng = random.Random(20261123)
    samples = [
        "0.0",
        "-0.0",
        "0.1",
        "0.2",
        "0.3",
        "1e-320",
        "5e-324",
        "2.2250738585072014e-308",
        "1.7976931348623157e+308",
        "0.9999999999999999",
        "1.0000000000000002",
        "1234567890123456789",
        "-1.0000000000000002",
        "2.2250738585072014e-309",
    ]
    while len(samples) < 100_000:
        mantissa = rng.randrange(-(10**18), 10**18) or 1
        exponent = rng.randint(-320, 308)
        samples.append(f"{mantissa}e{exponent}")
    path = tmp_path / "floats.csv"
    path.write_text("v\n" + "\n".join(samples) + "\n", encoding="utf-8")
    parsed = pl.read_csv(path, schema_overrides={"v": pl.Float64})["v"].to_list()
    mismatches: list[str] = []
    for text, got in zip(samples, parsed, strict=True):
        expected = float(text)
        if _bits(expected) != _bits(float(got)):
            mismatches.append(text)
            if len(mismatches) == 5:
                break
    assert mismatches == []


def _bits(value: float) -> bytes:
    if math.isnan(value):
        return b"nan"
    return struct.pack(">d", value)
