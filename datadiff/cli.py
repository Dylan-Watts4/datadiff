"""Thin CLI. Polars is imported only after ``--threads`` is applied."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click

from datadiff.errors import DatadiffError
from datadiff.version_info import version_line


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    args = _rewrite_ignore_case(args)
    _preset_threads(args)
    try:
        _attach_command_plugins()
        cli.main(args=args, prog_name="datadiff", standalone_mode=False)
    except DatadiffError as exc:
        print(exc.format(), file=sys.stderr)
        sys.exit(2)
    except click.exceptions.Exit as exc:
        raise SystemExit(exc.exit_code) from None
    except click.UsageError as exc:
        print(f"DD010: {exc.format_message()}", file=sys.stderr)
        sys.exit(2)
    except click.ClickException as exc:
        print(f"DD010: {exc.format_message()}", file=sys.stderr)
        sys.exit(2)


_plugin_commands: set[str] = set()


def _attach_command_plugins() -> None:
    """Add ``datadiff.commands`` entry points. A name clash with a built-in is DD010."""
    from datadiff.plugins import COMMAND_GROUP, load_plugins

    for name in _plugin_commands:
        cli.commands.pop(name, None)
    _plugin_commands.clear()
    for name, obj in load_plugins(COMMAND_GROUP):
        if name in cli.commands:
            raise DatadiffError("DD010", f"command plugin {name!r} clashes with a built-in command")
        if not isinstance(obj, click.Command):
            raise DatadiffError("DD010", f"command plugin {name!r} is not a Click command")
        cli.add_command(obj, name)
        _plugin_commands.add(name)


def _preset_threads(args: list[str]) -> None:
    value: str | None = None
    if "--threads" in args:
        index = args.index("--threads")
        if index + 1 < len(args):
            value = args[index + 1]
    for arg in args:
        if arg.startswith("--threads="):
            value = arg.split("=", 1)[1]
    if value is None:
        return
    if not value.isdigit() or int(value) < 1:
        return
    os.environ["POLARS_MAX_THREADS"] = value


def _rewrite_ignore_case(args: list[str]) -> list[str]:
    """Turn ``--ignore-case [COL ...]`` into repeated ``--ignore-case=COL`` options."""
    rewritten: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--ignore-case":
            columns: list[str] = []
            index += 1
            while index < len(args) and not args[index].startswith("-"):
                columns.append(args[index])
                index += 1
            if not columns:
                rewritten.append("--ignore-case=*")
            else:
                rewritten.extend(f"--ignore-case={column}" for column in columns)
            continue
        rewritten.append(arg)
        index += 1
    return rewritten


@click.group()
@click.version_option(version_line(), "--version", message="%(version)s")
def cli() -> None:
    """Keyed diff of two local tables, with a reproducible SHA-256."""


@cli.command("table")
@click.argument("left", type=click.Path(exists=False, dir_okay=False))
@click.argument("right", type=click.Path(exists=False, dir_okay=False))
@click.option("--key", required=True, help="Key columns, comma-separated. Order matters.")
@click.option("--key-normalise", default=None, help="Opt-in key rules: trim, case.")
@click.option("--ignore", multiple=True, help="Column to leave out of the comparison.")
@click.option("--map", "maps", multiple=True, help="LEFTCOL=RIGHTCOL rename on the right file.")
@click.option("--tol", "tols", multiple=True, help="Global tolerance MODE:VAL (abs, rel, ulp).")
@click.option("--tol-col", "tol_cols", multiple=True, help="Per-column tolerance COL=MODE:VAL.")
@click.option(
    "--coerce",
    "coercions",
    multiple=True,
    help="COL:TYPE (int, float, decimal, str, date, datetime).",
)
@click.option(
    "--text-exact", is_flag=True, help="Compare CSV fields as text, without type inference."
)
@click.option("--trim", is_flag=True, help="Strip whitespace from string columns.")
@click.option("--collapse-ws", is_flag=True, help="Collapse whitespace runs inside strings.")
@click.option(
    "--ignore-case", "ignore_case", multiple=True, help="Case-fold string columns. * means all."
)
@click.option(
    "--null-token",
    "null_tokens",
    multiple=True,
    help="CSV token that means null. Default is empty.",
)
@click.option(
    "--empty-is-string", is_flag=True, help="CSV empty fields are the string '' rather than null."
)
@click.option("--nan-unequal", is_flag=True, help="NaN does not equal NaN.")
@click.option("--signed-zero", is_flag=True, help="-0 and +0 are different.")
@click.option("--delimiter", default=",", show_default=True)
@click.option("--quote", default='"', show_default=True)
@click.option("--no-header", is_flag=True, help="Name columns column_1, column_2, ...")
@click.option("--encoding", default="utf-8", show_default=True)
@click.option("--sheet", default=None, help="Sheet name or 0-based index for both workbooks.")
@click.option("--left-sheet", default=None)
@click.option("--right-sheet", default=None)
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "json", "html"]),
    default="text",
    show_default=True,
)
@click.option(
    "-o",
    "output",
    type=click.Path(dir_okay=False),
    default=None,
    help="Write the report to a file.",
)
@click.option(
    "--max-show", type=int, default=None, help="Terminal row limit. Not hashed. Ignored for files."
)
@click.option(
    "--memory",
    default="25%",
    show_default=True,
    help="Join budget, for example 25%, 2GB or 512MiB.",
)
@click.option(
    "--threads", type=int, default=None, help="Polars thread pool. Set before the engine starts."
)
@click.option("--allow-dup-keys", type=click.Choice(["first"]), default=None)
@click.option(
    "--null-key-as-value", is_flag=True, help="Treat a null key as a value instead of DD005."
)
@click.option("--exact-compare", is_flag=True, help="Skip the 64-bit row-hash shortcut.")
@click.option(
    "--profile",
    is_flag=True,
    help="Print per-stage timings to stderr. Not hashed. Same as DATADIFF_PROFILE=1.",
)
def table_cmd(
    left: str,
    right: str,
    key: str,
    key_normalise: str | None,
    ignore: tuple[str, ...],
    maps: tuple[str, ...],
    tols: tuple[str, ...],
    tol_cols: tuple[str, ...],
    coercions: tuple[str, ...],
    text_exact: bool,
    trim: bool,
    collapse_ws: bool,
    ignore_case: tuple[str, ...],
    null_tokens: tuple[str, ...],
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
    fmt: str,
    output: str | None,
    max_show: int | None,
    memory: str,
    threads: int | None,
    allow_dup_keys: str | None,
    null_key_as_value: bool,
    exact_compare: bool,
    profile: bool,
) -> None:
    """Diff LEFT against RIGHT by key. ``diff`` is an alias of this command."""
    if profile:
        os.environ["DATADIFF_PROFILE"] = "1"
    from datadiff.api import diff, render
    from datadiff.model import build_options

    keys = [part for part in key.split(",") if part]
    case = list(ignore_case) if ignore_case else None
    # ``--ignore-case=*`` is the rewritten form of a bare flag.
    options = build_options(
        keys=keys,
        key_normalise=key_normalise,
        ignore=list(ignore),
        maps=list(maps),
        tols=list(tols),
        tol_cols=list(tol_cols),
        coercions=list(coercions),
        text_exact=text_exact,
        trim=trim,
        collapse_ws=collapse_ws,
        ignore_case=case,
        null_tokens=list(null_tokens) if null_tokens else None,
        empty_is_string=empty_is_string,
        nan_unequal=nan_unequal,
        signed_zero=signed_zero,
        delimiter=delimiter,
        quote=quote,
        no_header=no_header,
        encoding=encoding,
        sheet=sheet,
        left_sheet=left_sheet,
        right_sheet=right_sheet,
        allow_dup_keys=allow_dup_keys,
        null_key_as_value=null_key_as_value,
        exact_compare=exact_compare,
    )
    result, header = diff(left, right, options, memory=memory, threads=threads)
    text = render(result, header, fmt, max_show=_max_show(max_show, output, fmt))
    if output:
        Path(output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    summary = result.canonical["summary"]
    identical = isinstance(summary, dict) and bool(summary.get("identical"))
    raise SystemExit(0 if identical else 1)


cli.add_command(table_cmd, name="diff")


@cli.command("verify")
@click.argument("report", type=click.Path(exists=False, dir_okay=False))
@click.argument("left", type=click.Path(exists=False, dir_okay=False))
@click.argument("right", type=click.Path(exists=False, dir_okay=False))
def verify_cmd(report: str, left: str, right: str) -> None:
    """Re-run a JSON report and compare its SHA-256."""
    from datadiff.api import verify

    outcome = verify(report, left, right)
    stream = sys.stdout if outcome.ok else sys.stderr
    print(outcome.message, file=stream)
    raise SystemExit(outcome.exit_code)


@cli.command("doctor")
@click.argument("paths", nargs=-1)
def doctor_cmd(paths: tuple[str, ...]) -> None:
    """Show versions, limits, and a format sniff of any paths."""
    from datadiff.api import doctor

    sys.stdout.write(doctor(list(paths)))


@cli.command(
    "tree",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
)
@click.argument("paths", nargs=-1, type=click.UNPROCESSED)
def tree_cmd(paths: tuple[str, ...]) -> None:
    """Reserved. The tree engine is not implemented in this package."""
    del paths
    raise DatadiffError(
        "DD011",
        "datadiff tree is not implemented; the tree engine is reserved and is not in this package",
    )


def _max_show(explicit: int | None, output: str | None, fmt: str) -> int | None:
    if fmt == "json" or output:
        return None
    if explicit is not None:
        if explicit < 0:
            raise DatadiffError("DD010", "--max-show must be >= 0")
        if sys.stdout.isatty():
            return explicit
        return None
    if sys.stdout.isatty():
        return 50
    return None
