"""Frozen options and the versioned diff result.

``Options`` is serialised whole into the canonical report. Resource flags
(``--memory``, ``--threads``, ``--max-show``, the render format) are not part
of ``Options`` and are not hashed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from datadiff._version import ENGINE_VERSION, REPORT_FORMAT_VERSION
from datadiff.errors import DatadiffError

_KEY_NORM = frozenset({"trim", "case"})
_TOL_MODES = frozenset({"abs", "rel", "ulp"})
_COERCE = frozenset({"int", "float", "decimal", "str", "date", "datetime"})


@dataclass(frozen=True)
class Tolerance:
    """One tolerance mode. ``value`` is a canonical decimal string."""

    mode: str
    value: str


def canonical_number(mode: str, raw: str) -> str:
    """Normalise a tolerance literal so ``1e-6`` and ``0.000001`` match."""
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise DatadiffError("DD010", f"tolerance value {raw!r} is not a number") from exc
    if not number.is_finite() or number < 0:
        raise DatadiffError("DD010", f"tolerance value {raw!r} must be a finite number >= 0")
    if mode == "ulp":
        if number != number.to_integral_value():
            raise DatadiffError("DD010", f"ulp tolerance {raw!r} must be an integer")
        return str(int(number))
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


@dataclass(frozen=True)
class Options:
    """Every hashed switch. Lists are stored in normalised order."""

    keys: tuple[str, ...]
    key_normalise: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()
    map: tuple[tuple[str, str], ...] = ()
    tolerance: tuple[Tolerance, ...] = ()
    tolerance_columns: tuple[tuple[str, tuple[Tolerance, ...]], ...] = ()
    coerce: tuple[tuple[str, str], ...] = ()
    text_exact: bool = False
    trim: bool = False
    collapse_ws: bool = False
    ignore_case: tuple[str, ...] | None = None
    null_tokens: tuple[str, ...] = ("",)
    empty_is_string: bool = False
    nan_unequal: bool = False
    signed_zero: bool = False
    delimiter: str = ","
    quote: str = '"'
    no_header: bool = False
    encoding: str = "utf-8"
    sheet: str | None = None
    left_sheet: str | None = None
    right_sheet: str | None = None
    allow_dup_keys: str | None = None
    null_key_as_value: bool = False
    exact_compare: bool = False

    def validate(self) -> None:
        if not self.keys:
            raise DatadiffError("DD010", "at least one --key column is required")
        if len(set(self.keys)) != len(self.keys):
            raise DatadiffError("DD010", "a key column is listed more than once")
        for mode in self.key_normalise:
            if mode not in _KEY_NORM:
                raise DatadiffError("DD010", f"unknown key normalisation {mode!r}")
        if self.allow_dup_keys not in (None, "first"):
            raise DatadiffError("DD010", "--allow-dup-keys only accepts 'first'")
        if self.encoding != "utf-8":
            raise DatadiffError("DD010", "only utf-8 is supported in v0")
        if len(self.delimiter) != 1:
            raise DatadiffError("DD010", "--delimiter must be a single character")
        if len(self.quote) != 1:
            raise DatadiffError("DD010", "--quote must be a single character")
        if self.empty_is_string and "" in self.null_tokens:
            raise DatadiffError(
                "DD010",
                "--empty-is-string conflicts with a null token of ''",
            )
        seen_left: set[str] = set()
        for left, right in self.map:
            if not left or not right:
                raise DatadiffError("DD010", "--map needs LEFTCOL=RIGHTCOL")
            if left in seen_left:
                raise DatadiffError("DD010", f"--map repeats left column {left!r}")
            seen_left.add(left)
        seen_coerce: set[str] = set()
        for column, target in self.coerce:
            if target not in _COERCE:
                raise DatadiffError("DD010", f"unknown coerce type {target!r} for {column}")
            if column in seen_coerce:
                raise DatadiffError("DD010", f"--coerce repeats column {column!r}")
            seen_coerce.add(column)
        for tol in self.tolerance:
            if tol.mode not in _TOL_MODES:
                raise DatadiffError("DD010", f"unknown tolerance mode {tol.mode!r}")
        for column, tols in self.tolerance_columns:
            if not tols:
                raise DatadiffError("DD010", f"--tol-col {column} has no mode")
            for tol in tols:
                if tol.mode not in _TOL_MODES:
                    raise DatadiffError("DD010", f"unknown tolerance mode {tol.mode!r}")
        if self.ignore_case is not None and len(set(self.ignore_case)) != len(self.ignore_case):
            raise DatadiffError("DD010", "--ignore-case repeats a column")
        overlap = set(self.keys) & set(self.ignore)
        if overlap:
            name = sorted(overlap)[0]
            raise DatadiffError("DD010", f"key column {name!r} cannot also be --ignore")


def _unescape(text: str) -> str:
    if text == r"\t":
        return "\t"
    if text == r"\n":
        return "\n"
    if text == r"\\":
        return "\\"
    return text


def build_options(
    *,
    keys: list[str],
    key_normalise: str | None,
    ignore: list[str],
    maps: list[str],
    tols: list[str],
    tol_cols: list[str],
    coercions: list[str],
    text_exact: bool,
    trim: bool,
    collapse_ws: bool,
    ignore_case: list[str] | None,
    null_tokens: list[str] | None,
    empty_is_string: bool,
    nan_unequal: bool,
    signed_zero: bool,
    delimiter: str,
    quote: str,
    no_header: bool,
    encoding: str,
    sheet: str | None,
    left_sheet: str | None,
    right_sheet: str | None,
    allow_dup_keys: str | None,
    null_key_as_value: bool,
    exact_compare: bool,
) -> Options:
    """Build a normalised ``Options`` from CLI strings."""
    key_modes: list[str] = []
    if key_normalise:
        key_modes = [part.strip() for part in key_normalise.split(",") if part.strip()]
    parsed_map: list[tuple[str, str]] = []
    for item in maps:
        if "=" not in item:
            raise DatadiffError("DD010", f"--map {item!r} must be LEFTCOL=RIGHTCOL")
        left, right = item.split("=", 1)
        parsed_map.append((left, right))
    parsed_tol = tuple(_parse_tol(item) for item in tols)
    per_column: dict[str, list[Tolerance]] = {}
    for item in tol_cols:
        if "=" not in item:
            raise DatadiffError("DD010", f"--tol-col {item!r} must be COL=MODE:VAL")
        column, spec = item.split("=", 1)
        per_column.setdefault(column, []).append(_parse_tol(spec))
    parsed_coerce: list[tuple[str, str]] = []
    for item in coercions:
        if ":" not in item:
            raise DatadiffError("DD010", f"--coerce {item!r} must be COL:TYPE")
        column, target = item.split(":", 1)
        parsed_coerce.append((column, target))
    enc = encoding.lower().replace("_", "-")
    if enc == "utf8":
        enc = "utf-8"
    if empty_is_string:
        tokens = tuple(null_tokens or ())
    elif null_tokens:
        tokens = tuple(null_tokens)
    else:
        tokens = ("",)
    case: tuple[str, ...] | None
    if ignore_case is None:
        case = None
    elif len(ignore_case) == 0:
        case = ("*",)
    else:
        case = tuple(sorted(set(ignore_case)))
    options = Options(
        keys=tuple(keys),
        key_normalise=tuple(sorted(set(key_modes))),
        ignore=tuple(sorted(set(ignore))),
        map=tuple(sorted(parsed_map)),
        tolerance=tuple(sorted(parsed_tol, key=lambda item: (item.mode, item.value))),
        tolerance_columns=tuple(
            (name, tuple(sorted(values, key=lambda item: (item.mode, item.value))))
            for name, values in sorted(per_column.items())
        ),
        coerce=tuple(sorted(parsed_coerce)),
        text_exact=text_exact,
        trim=trim,
        collapse_ws=collapse_ws,
        ignore_case=case,
        null_tokens=tuple(sorted(set(tokens))),
        empty_is_string=empty_is_string,
        nan_unequal=nan_unequal,
        signed_zero=signed_zero,
        delimiter=_unescape(delimiter),
        quote=_unescape(quote),
        no_header=no_header,
        encoding=enc,
        sheet=sheet,
        left_sheet=left_sheet,
        right_sheet=right_sheet,
        allow_dup_keys=allow_dup_keys,
        null_key_as_value=null_key_as_value,
        exact_compare=exact_compare,
    )
    options.validate()
    return options


def _parse_tol(spec: str) -> Tolerance:
    if ":" not in spec:
        raise DatadiffError("DD010", f"tolerance {spec!r} must be MODE:VAL")
    mode, raw = spec.split(":", 1)
    mode = mode.strip().lower()
    if mode not in _TOL_MODES:
        raise DatadiffError("DD010", f"unknown tolerance mode {mode!r}")
    return Tolerance(mode, canonical_number(mode, raw.strip()))


def options_to_dict(options: Options) -> dict[str, object]:
    """JSON object stored under ``canonical.options``."""
    if options.ignore_case is None:
        ignore_case: object = False
    else:
        ignore_case = {"columns": list(options.ignore_case)}
    return {
        "allow_dup_keys": options.allow_dup_keys,
        "coerce": {name: target for name, target in options.coerce},
        "collapse_ws": options.collapse_ws,
        "delimiter": options.delimiter,
        "empty_is_string": options.empty_is_string,
        "encoding": options.encoding,
        "exact_compare": options.exact_compare,
        "ignore": list(options.ignore),
        "ignore_case": ignore_case,
        "key_normalise": list(options.key_normalise),
        "keys": list(options.keys),
        "left_sheet": options.left_sheet,
        "map": [list(pair) for pair in options.map],
        "nan_unequal": options.nan_unequal,
        "no_header": options.no_header,
        "null_key_as_value": options.null_key_as_value,
        "null_tokens": list(options.null_tokens),
        "quote": options.quote,
        "right_sheet": options.right_sheet,
        "sheet": options.sheet,
        "signed_zero": options.signed_zero,
        "text_exact": options.text_exact,
        "tolerance": [{"mode": tol.mode, "value": tol.value} for tol in options.tolerance],
        "tolerance_columns": {
            name: [{"mode": tol.mode, "value": tol.value} for tol in tols]
            for name, tols in options.tolerance_columns
        },
        "trim": options.trim,
    }


def options_from_dict(data: object) -> Options:
    """Rebuild options from a canonical document. Raises DD010 if it is unusable."""
    if not isinstance(data, dict):
        raise DatadiffError("DD010", "stored options are not an object")
    try:
        keys = [str(item) for item in _list(data, "keys")]
        key_norm = ",".join(str(item) for item in _list(data, "key_normalise"))
        ignore = [str(item) for item in _list(data, "ignore")]
        maps: list[str] = []
        for pair in _list(data, "map"):
            if not isinstance(pair, list) or len(pair) != 2:
                raise TypeError("map")
            maps.append(f"{pair[0]}={pair[1]}")
        tols: list[str] = []
        for item in _list(data, "tolerance"):
            if not isinstance(item, dict):
                raise TypeError("tolerance")
            tols.append(f"{item['mode']}:{item['value']}")
        tol_cols: list[str] = []
        raw_tol_cols = data["tolerance_columns"]
        if not isinstance(raw_tol_cols, dict):
            raise TypeError("tolerance_columns")
        for column, specs in raw_tol_cols.items():
            if not isinstance(specs, list):
                raise TypeError("tolerance column")
            for item in specs:
                tol_cols.append(f"{column}={item['mode']}:{item['value']}")
        coercions = [f"{column}:{target}" for column, target in _dict(data, "coerce").items()]
        ignore_case_raw = data["ignore_case"]
        if ignore_case_raw is False:
            ignore_case: list[str] | None = None
        elif isinstance(ignore_case_raw, dict):
            ignore_case = [str(item) for item in ignore_case_raw["columns"]]
        else:
            raise TypeError("ignore_case")
        null_tokens = [str(item) for item in _list(data, "null_tokens")]
        return build_options(
            keys=keys,
            key_normalise=key_norm or None,
            ignore=ignore,
            maps=maps,
            tols=tols,
            tol_cols=tol_cols,
            coercions=coercions,
            text_exact=bool(data["text_exact"]),
            trim=bool(data["trim"]),
            collapse_ws=bool(data["collapse_ws"]),
            ignore_case=ignore_case,
            null_tokens=null_tokens,
            empty_is_string=bool(data["empty_is_string"]),
            nan_unequal=bool(data["nan_unequal"]),
            signed_zero=bool(data["signed_zero"]),
            delimiter=str(data["delimiter"]),
            quote=str(data["quote"]),
            no_header=bool(data["no_header"]),
            encoding=str(data["encoding"]),
            sheet=_optional_str(data["sheet"]),
            left_sheet=_optional_str(data["left_sheet"]),
            right_sheet=_optional_str(data["right_sheet"]),
            allow_dup_keys=_optional_str(data["allow_dup_keys"]),
            null_key_as_value=bool(data["null_key_as_value"]),
            exact_compare=bool(data["exact_compare"]),
        )
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise DatadiffError("DD010", f"stored options cannot be read ({exc})") from exc


def _list(data: Mapping[str, object], key: str) -> list[object]:
    value = data[key]
    if not isinstance(value, list):
        raise TypeError(key)
    return value


def _dict(data: Mapping[str, object], key: str) -> dict[str, object]:
    value = data[key]
    if not isinstance(value, dict):
        raise TypeError(key)
    return {str(name): target for name, target in value.items()}


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


@dataclass(frozen=True)
class DiffResult:
    """The only object renderers need. ``canonical`` is the hashed envelope."""

    report_format_version: str
    engine_version: str
    canonical: dict[str, object]
    sha256: str
    engine: str = "table"

    def __post_init__(self) -> None:
        if self.report_format_version != REPORT_FORMAT_VERSION:
            raise DatadiffError(
                "DD009",
                f"report format {self.report_format_version} is not {REPORT_FORMAT_VERSION}",
            )
        if self.engine not in {"table", "tree"}:
            raise DatadiffError("DD010", f"unknown engine {self.engine!r}")
        embedded = self.canonical.get("engine")
        if embedded is not None and embedded != self.engine:
            raise DatadiffError("DD009", "canonical engine does not match the result")


def fresh_result(canonical: dict[str, object], digest: str, *, engine: str = "table") -> DiffResult:
    return DiffResult(
        report_format_version=REPORT_FORMAT_VERSION,
        engine_version=ENGINE_VERSION,
        canonical=canonical,
        sha256=digest,
        engine=engine,
    )
