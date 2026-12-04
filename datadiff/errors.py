"""Stable datadiff error codes.

Each failure that a person can hit from the CLI prints one of these codes on
stderr. The numeric assignment does not change within a report-format major
version.

DD001  unreadable file (missing, permissions, undecodable bytes, empty of a
       shape we cannot parse, or a report file that is not JSON)
DD002  unsupported format (not a local CSV, XLSX or Parquet table, or a column
       type this version cannot compare)
DD003  key column missing on one of the inputs
DD004  duplicate key; stderr also lists the duplicated keys and data-row numbers
DD005  null key (unless --null-key-as-value)
DD006  coercion failed, or an int/float pair is not a lossless cast
DD007  XLSX sheet missing
DD008  memory budget too small for one key row, or a spill read/write failed
DD009  verify rejected the report: the engine major version does not match
       this install, or the report format is not 2. Format 1 is rejected
       with this code; it is not re-run.
DD010  bad option or invalid stored options, including an unknown engine name
DD011  engine or command is not implemented. `datadiff tree`, and verify of
       an envelope whose engine is "tree", use this code. The tree engine is
       reserved for a later run and is not in this package.
"""

from __future__ import annotations

ERROR_CODES: tuple[tuple[str, str], ...] = (
    ("DD001", "unreadable file"),
    ("DD002", "unsupported format"),
    ("DD003", "key column missing"),
    ("DD004", "duplicate key"),
    ("DD005", "null key"),
    ("DD006", "coercion failed"),
    ("DD007", "XLSX sheet missing"),
    ("DD008", "memory budget or spill failure"),
    ("DD009", "engine version or report format mismatch in verify"),
    ("DD010", "bad option"),
    ("DD011", "engine or command is not implemented"),
)


class DatadiffError(Exception):
    """A datadiff failure with a stable DDnnn code."""

    def __init__(self, code: str, message: str, details: list[str] | None = None) -> None:
        self.code = code
        self.message = message
        self.details = list(details or [])
        super().__init__(self.format())

    def format(self) -> str:
        lines = [f"{self.code}: {self.message}", *self.details]
        return "\n".join(lines)
