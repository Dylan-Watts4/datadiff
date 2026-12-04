"""Parse ``--memory`` and read the physical RAM size. No network."""

from __future__ import annotations

import math
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path

from datadiff.errors import DatadiffError

_UNITS: dict[str, int] = {
    "b": 1,
    "k": 1024,
    "kb": 1000,
    "kib": 1024,
    "m": 1024**2,
    "mb": 1000**2,
    "mib": 1024**2,
    "g": 1024**3,
    "gb": 1000**3,
    "gib": 1024**3,
}


def physical_ram_bytes() -> int:
    """Physical RAM. Used only to resolve a percentage ``--memory``."""
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, OSError, ValueError):
        pass
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    raise DatadiffError(
        "DD008",
        "cannot determine physical RAM; pass --memory as a size, not a percentage",
    )


def parse_memory(token: str) -> int:
    """Return the budget in bytes.

    ``25%`` is a share of physical RAM. ``K``/``M``/``G`` are powers of 1024.
    ``KB``/``MB``/``GB`` are powers of 1000. A bare number is bytes.
    """
    text = token.strip().lower().replace(" ", "")
    if not text:
        raise DatadiffError("DD010", "--memory is empty")
    if text.endswith("%"):
        try:
            percent = float(text[:-1])
        except ValueError as exc:
            raise DatadiffError("DD010", f"--memory {token!r} is not a percentage") from exc
        if not math.isfinite(percent) or percent <= 0 or percent > 100:
            raise DatadiffError("DD010", f"--memory {token!r} must be between 0 and 100 exclusive")
        return max(1, int(physical_ram_bytes() * (percent / 100.0)))
    for suffix in sorted(_UNITS, key=len, reverse=True):
        if text.endswith(suffix) and len(text) > len(suffix):
            return _scale(text[: -len(suffix)], _UNITS[suffix], token)
    return _scale(text, 1, token)


def _scale(number: str, unit: int, token: str) -> int:
    try:
        value = Decimal(number)
    except InvalidOperation as exc:
        raise DatadiffError("DD010", f"--memory {token!r} is not a size") from exc
    if not value.is_finite() or value <= 0:
        raise DatadiffError("DD010", f"--memory {token!r} must be greater than 0")
    return max(1, int(value * unit))
