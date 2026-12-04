"""Table value encoding and canonical key bytes.

Cell values are JSON string pairs so the canonical document contains no JSON
numbers except small counts (row totals, duplicate counts), which stay inside
the safe integer range RFC 8785 accepts (±(2^53-1)). Floats are IEEE hex.
Null is ``["null"]``: type, no text.

The report envelope, change ids and the JCS SHA-256 live in
``datadiff.envelope``. This module is the table codec those helpers hash.
"""

from __future__ import annotations

import hashlib
import math
import struct
from datetime import date, datetime, time
from decimal import Decimal

from datadiff.errors import DatadiffError

# Type tag || u32be length || payload. Tags are part of the on-disk key order.
TYPE_TAGS: dict[str, int] = {
    "null": 0x10,
    "bool": 0x11,
    "i64": 0x12,
    "u64": 0x13,
    "dec": 0x14,
    "str": 0x15,
    "date": 0x16,
    "datetime": 0x17,
    "time": 0x18,
    "f64": 0x19,
    "f32": 0x1A,
    "bytes": 0x1B,
}

_F64_CANON_NAN = "7ff8000000000000"
_F32_CANON_NAN = "7fc00000"
_PAIR_KIND = {
    "i8": "i64",
    "i16": "i64",
    "i32": "i64",
    "i64": "i64",
    "u8": "i64",
    "u16": "i64",
    "u32": "i64",
    "u64": "u64",
    "f32": "f32",
    "f64": "f64",
    "dec": "dec",
    "str": "str",
    "bool": "bool",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "bytes": "bytes",
    "null": "null",
}


def pair_kind(kind: str) -> str:
    """Value-pair type name for a column kind."""
    base = kind.split("[", 1)[0]
    if base.startswith("dec"):
        return "dec"
    if base.startswith("datetime"):
        return "datetime"
    try:
        return _PAIR_KIND[base]
    except KeyError as exc:
        raise DatadiffError("DD002", f"unsupported value type {kind}") from exc


def encode_value(value: object, kind: str) -> list[str]:
    """Encode one cell. Null is ``["null"]`` (no text)."""
    if value is None:
        return ["null"]
    logical = pair_kind(kind)
    text = _text(value, logical)
    return [logical, text]


def _text(value: object, logical: str) -> str:
    if logical == "bool":
        return "true" if bool(value) else "false"
    if logical == "i64":
        return str(int(_as_int(value)))
    if logical == "u64":
        number = _as_int(value)
        if number < 0:
            raise DatadiffError("DD006", f"unsigned value {number} is negative")
        return str(number)
    if logical == "dec":
        if isinstance(value, Decimal):
            return format(value, "f")
        return format(Decimal(str(value)), "f")
    if logical == "str":
        return str(value)
    if logical == "date":
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        return str(value)
    if logical == "datetime":
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day).isoformat()
        return str(value)
    if logical == "time":
        if isinstance(value, time):
            return value.isoformat()
        return str(value)
    if logical == "f64":
        return _f64_hex(_as_float(value))
    if logical == "f32":
        return _f32_hex(_as_float(value))
    if logical == "bytes":
        if isinstance(value, bytes):
            return value.hex()
        raise DatadiffError("DD002", "bytes value is not bytes")
    raise DatadiffError("DD002", f"cannot encode {logical}")


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DatadiffError("DD006", f"expected an integer, got {value!r}")
    return value


def _as_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DatadiffError("DD006", f"expected a float, got {value!r}")
    return float(value)


def _f64_hex(value: float) -> str:
    if math.isnan(value):
        return _F64_CANON_NAN
    bits = struct.unpack(">Q", struct.pack(">d", value))[0]
    return f"{bits:016x}"


def _f32_hex(value: float) -> str:
    if math.isnan(value):
        return _F32_CANON_NAN
    bits = struct.unpack(">I", struct.pack(">f", value))[0]
    return f"{bits:08x}"


def key_column_bytes(value: object, kind: str, *, signed_zero: bool) -> bytes:
    """One column of the canonical sort key.

    Float keys collapse every NaN to the canonical payload. ``-0`` collapses
    to ``+0`` unless ``--signed-zero`` is on, so those keys compare equal.
    """
    adjusted = value
    logical = "null" if value is None else pair_kind(kind)
    if value is not None and logical in ("f64", "f32") and not signed_zero:
        number = _as_float(value)
        if number == 0.0:
            adjusted = 0.0
    if adjusted is None:
        body = b""
        tag = TYPE_TAGS["null"]
    else:
        pair = encode_value(adjusted, logical)
        tag = TYPE_TAGS[pair[0]]
        if pair[0] in ("f64", "f32"):
            body = bytes.fromhex(pair[1])
        else:
            body = pair[1].encode("utf-8")
    return bytes([tag]) + struct.pack(">I", len(body)) + body


def key_bytes(values: list[tuple[object, str]], *, signed_zero: bool) -> bytes:
    return b"".join(
        key_column_bytes(value, kind, signed_zero=signed_zero) for value, kind in values
    )


def format_float(value: float) -> str:
    """Stable decimal text for a float. Not used in the canonical document."""
    return _display_float(value)


def display_value(encoded: list[str]) -> str:
    """Decimal (or plain) text for humans. Not part of the hash."""
    kind = encoded[0]
    if kind == "null" or len(encoded) == 1:
        return "null"
    text = encoded[1]
    if kind == "f64":
        return _display_f64(text)
    if kind == "f32":
        return _display_f32(text)
    if kind == "bool":
        return text
    return text


def _display_f64(hex_text: str) -> str:
    if hex_text == _F64_CANON_NAN:
        return "NaN"
    value = struct.unpack(">d", struct.pack(">Q", int(hex_text, 16)))[0]
    return _display_float(value)


def _display_f32(hex_text: str) -> str:
    if hex_text == _F32_CANON_NAN:
        return "NaN"
    value = struct.unpack(">f", struct.pack(">I", int(hex_text, 16)))[0]
    return _display_float(float(value))


def _display_float(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    if value == 0.0 and math.copysign(1.0, value) < 0:
        return "-0"
    return format(value, ".17g")


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
