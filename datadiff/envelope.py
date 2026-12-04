"""Engine-agnostic report envelope, change ids, and RFC 8785 hashing.

A report file is ``{"canonical": <envelope>, "sha256": ..., "header": ...}``.
``sha256`` is the SHA-256 of the RFC 8785 (JCS) encoding of ``canonical``.
The header holds paths, timestamps, hostname, threads, ``--memory``, the
partition count and timings. None of those are hashed. Input ``path`` is
header-only; the envelope records ``sha256``, ``size`` and ``format``.

``format_version`` ``"1"`` is rejected by verify (DD009). This module reads
and writes ``"2"`` only. The table engine fills the envelope; a future tree
engine reuses ``change_id``, ``order_changes`` and ``verify_report``, which
dispatches on ``canonical["engine"]``.

Change ids
----------
Each change id is the first ``CHANGE_ID_HEX_LENGTH`` (32) hexadecimal
characters of SHA-256 over the JCS encoding of::

    {"column": <str or null>, "engine": <str>, "key": <lowercase hex of
     canonical key bytes>, "new": <encoded value or null>, "old": <encoded
     value or null>}

``column`` is JSON null for a row-level added or removed change. For those,
``old`` or ``new`` is an object of compared value columns (not key columns)
to ``[type, text]`` pairs. A changed cell sets ``column`` to the compared
column name and ``old`` / ``new`` to that cell's pair. The same bytes are
produced on every OS, thread count and partition count. 32 hex digits is
128 bits. Ids are required to be unique inside one report.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import rfc8785

from datadiff._version import ENGINE_VERSION, REPORT_FORMAT_VERSION
from datadiff.errors import DatadiffError

TABLE_ENGINE = "table"
TREE_ENGINE = "tree"
ENGINES = frozenset({TABLE_ENGINE, TREE_ENGINE})
CHANGE_ID_HEX_LENGTH = 32
_SAFE_INT = 2**53 - 1
_KIND_RANK = {"removed": 0, "changed": 1, "added": 2}

Verifier = Callable[["Report", str, str], "VerifyResult"]
_VERIFIERS: dict[str, Verifier] = {}


@dataclass(frozen=True)
class VerifyResult:
    """Result of checking a JSON report against two inputs."""

    ok: bool
    message: str
    exit_code: int


@dataclass(frozen=True)
class Report:
    """A loaded report file. ``canonical`` is the hashed envelope."""

    canonical: dict[str, object]
    sha256: str
    header: dict[str, object]
    path: str | None = None

    @classmethod
    def load(cls, path: str | Path) -> Report:
        """Read a datadiff JSON report. Format checks happen in ``verify``."""
        source = Path(path)
        try:
            payload = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise DatadiffError("DD001", f"unreadable report: {source} ({exc})") from exc
        if not isinstance(payload, dict) or "canonical" not in payload or "sha256" not in payload:
            raise DatadiffError(
                "DD001", f"unreadable report: {source} is not a datadiff JSON report"
            )
        canonical = payload["canonical"]
        stored = payload["sha256"]
        if not isinstance(canonical, dict) or not isinstance(stored, str):
            raise DatadiffError(
                "DD001", f"unreadable report: {source} is not a datadiff JSON report"
            )
        header = payload.get("header", {})
        if not isinstance(header, dict):
            raise DatadiffError("DD001", f"unreadable report: {source} header is not an object")
        return cls(
            canonical={str(key): value for key, value in canonical.items()},
            sha256=stored,
            header={str(key): value for key, value in header.items()},
            path=str(source),
        )

    def verify(self, left: str | Path, right: str | Path) -> VerifyResult:
        """Re-check this report against two inputs, dispatching on ``engine``."""
        return verify_report(self, left, right)


def register_verifier(engine: str, verifier: Verifier) -> None:
    """Register the function that re-runs one engine's report."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine}")
    _VERIFIERS[engine] = verifier


def input_record(
    *,
    sha256: str,
    size: int,
    fmt: str,
    sheet: str | None = None,
) -> dict[str, object]:
    """Hashed description of one input. The filesystem path is not included."""
    return {"format": fmt, "sha256": sha256, "sheet": sheet, "size": size}


def change_id(
    engine: str,
    key: bytes,
    column: str | None,
    old: object,
    new: object,
) -> str:
    """Stable id for one change. See the module docstring for the encoding.

    The preimage is JCS. It is serialised directly, and it matches
    ``rfc8785.dumps`` for this shape (null, strings, arrays, objects). Object
    keys are ordered by UTF-16BE, as RFC 8785 requires. The top-level keys are
    emitted in that order: column, engine, key, new, old.
    """
    if engine not in ENGINES:
        raise DatadiffError("DD010", f"unknown engine {engine!r}")
    blob = _fast_id_blob(engine, key, column, old, new)
    if blob is None:
        # ``key.hex()`` is lowercase ASCII, so it needs no JSON escaping.
        blob = (
            b'{"column":'
            + _jcs(column)
            + b',"engine":'
            + _jcs(engine)
            + b',"key":"'
            + key.hex().encode("ascii")
            + b'","new":'
            + _jcs(new)
            + b',"old":'
            + _jcs(old)
            + b"}"
        )
    return hashlib.sha256(blob).digest()[: CHANGE_ID_HEX_LENGTH // 2].hex()


def make_change(
    *,
    engine: str,
    key: bytes,
    key_encoded: dict[str, list[str]],
    kind: str,
    column: str | None,
    old: object,
    new: object,
) -> dict[str, object]:
    """One envelope change. ``old`` and ``new`` are encoded values or null."""
    if kind not in _KIND_RANK:
        raise DatadiffError("DD010", f"unknown change kind {kind!r}")
    return {
        "column": column,
        "id": change_id(engine, key, column, old, new),
        "key": key_encoded,
        "kind": kind,
        "new": new,
        "old": old,
    }


def order_changes(items: list[tuple[bytes, dict[str, object]]]) -> list[dict[str, object]]:
    """Order changes by canonical key bytes, then kind, then column name.

    The key bytes are the sort key only. They are not copied into the change.
    """

    def sort_key(item: tuple[bytes, dict[str, object]]) -> tuple[bytes, int, str]:
        key, change = item
        kind = change.get("kind")
        rank = _KIND_RANK[kind] if isinstance(kind, str) and kind in _KIND_RANK else 9
        column = change.get("column")
        column_text = column if isinstance(column, str) else ""
        return (key, rank, column_text)

    return [change for _key, change in sorted(items, key=sort_key)]


def canonical_bytes(document: Mapping[str, object]) -> bytes:
    """RFC 8785 bytes. Rejects floats and integers outside the safe JSON range."""
    _check_json(document, "$")
    encoded = rfc8785.dumps(cast(Any, document))
    if isinstance(encoded, str):
        return encoded.encode("utf-8")
    return bytes(encoded)


def document_sha256(document: Mapping[str, object]) -> str:
    """SHA-256 hex digest of ``JCS(document)``."""
    return hashlib.sha256(canonical_bytes(document)).hexdigest()


def verify_report(report: Report, left: str | Path, right: str | Path) -> VerifyResult:
    """Verify any envelope by ``engine``. Format 1 is rejected."""
    canonical = report.canonical
    version = _declared_format(canonical)
    if version == "1":
        raise DatadiffError(
            "DD009",
            "report format 1 is not supported; this install verifies format_version 2 only",
        )
    if version != REPORT_FORMAT_VERSION:
        shown = "missing" if version is None else version
        raise DatadiffError(
            "DD009",
            f"report format {shown} is not {REPORT_FORMAT_VERSION}",
        )
    engine_version = canonical.get("engine_version")
    if not isinstance(engine_version, str):
        raise DatadiffError("DD009", "report has no engine_version")
    if engine_version.split(".", 1)[0] != ENGINE_VERSION.split(".", 1)[0]:
        raise DatadiffError(
            "DD009",
            f"engine version mismatch: report {engine_version}, this install {ENGINE_VERSION}",
        )
    engine = canonical.get("engine")
    if engine == TREE_ENGINE:
        raise DatadiffError(
            "DD011",
            "tree engine is not implemented; verify cannot run a tree report",
        )
    _ensure_verifiers()
    if not isinstance(engine, str) or engine not in _VERIFIERS:
        raise DatadiffError("DD010", f"unknown engine {engine!r}")
    return _VERIFIERS[engine](report, str(left), str(right))


def _ensure_verifiers() -> None:
    if TABLE_ENGINE not in _VERIFIERS:
        import datadiff.engine as _engine

        _engine.register_table_verifier()


def _declared_format(canonical: Mapping[str, object]) -> str | None:
    version = canonical.get("format_version")
    if isinstance(version, str):
        return version
    legacy = canonical.get("report_format_version")
    if isinstance(legacy, str):
        return legacy
    return None


def _fast_id_blob(
    engine: str,
    key: bytes,
    column: str | None,
    old: object,
    new: object,
) -> bytes | None:
    """JCS bytes for a cell change whose strings need no escaping.

    This is the same document as the general encoder. It exists so a large
    table diff does not pay for a general JSON walk on every changed cell.
    """
    if not isinstance(column, str) or not _plain(column) or not _plain(engine):
        return None
    old_pair = _plain_pair(old)
    new_pair = _plain_pair(new)
    if old_pair is None or new_pair is None:
        return None
    return (
        b'{"column":"'
        + column.encode("utf-8")
        + b'","engine":"'
        + engine.encode("ascii")
        + b'","key":"'
        + key.hex().encode("ascii")
        + b'","new":'
        + new_pair
        + b',"old":'
        + old_pair
        + b"}"
    )


def _plain_pair(value: object) -> bytes | None:
    if (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], str)
        and _plain(value[0])
        and _plain(value[1])
    ):
        return b'["' + value[0].encode("utf-8") + b'","' + value[1].encode("utf-8") + b'"]'
    return None


def _plain(text: str) -> bool:
    return not any(ord(char) < 0x20 or char in '"\\' for char in text)


def _jcs(value: object) -> bytes:
    """RFC 8785 bytes for the values that appear in a change-id preimage."""
    if value is None:
        return b"null"
    if isinstance(value, str):
        return _jcs_str(value)
    if isinstance(value, list):
        if not value:
            return b"[]"
        return b"[" + b",".join(_jcs(item) for item in value) + b"]"
    if isinstance(value, dict):
        if not value:
            return b"{}"
        parts: list[bytes] = []
        for name in sorted(value, key=_utf16be):
            if not isinstance(name, str):
                raise DatadiffError("DD006", "change id object key is not a string")
            parts.append(_jcs_str(name) + b":" + _jcs(value[name]))
        return b"{" + b",".join(parts) + b"}"
    raise DatadiffError("DD006", f"change id value has type {type(value).__name__}")


def _utf16be(text: object) -> bytes:
    if not isinstance(text, str):
        raise DatadiffError("DD006", "change id object key is not a string")
    return text.encode("utf-16be")


def _jcs_str(text: str) -> bytes:
    if any(ord(char) < 0x20 or char in '"\\' for char in text):
        return _jcs_str_escaped(text)
    return b'"' + text.encode("utf-8") + b'"'


def _jcs_str_escaped(text: str) -> bytes:
    out = bytearray(b'"')
    for char in text:
        code = ord(char)
        if char == '"':
            out += b'\\"'
        elif char == "\\":
            out += b"\\\\"
        elif char == "\b":
            out += b"\\b"
        elif char == "\f":
            out += b"\\f"
        elif char == "\n":
            out += b"\\n"
        elif char == "\r":
            out += b"\\r"
        elif char == "\t":
            out += b"\\t"
        elif code < 0x20:
            out += f"\\u{code:04x}".encode("ascii")
        else:
            out += char.encode("utf-8")
    out += b'"'
    return bytes(out)


def _check_json(value: object, path: str) -> None:
    if value is None or isinstance(value, str):
        return
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        if abs(value) > _SAFE_INT:
            raise DatadiffError(
                "DD006",
                f"canonical value at {path} is an integer outside ±2^53; it must be text",
            )
        return
    if isinstance(value, float):
        raise DatadiffError("DD006", f"canonical value at {path} is a JSON float")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise DatadiffError("DD006", f"canonical key at {path} is not a string")
            _check_json(item, f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_json(item, f"{path}[{index}]")
        return
    raise DatadiffError("DD006", f"canonical value at {path} has type {type(value).__name__}")
