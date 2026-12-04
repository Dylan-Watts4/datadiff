"""Optional entry points.

Groups:
  datadiff.readers
  datadiff.renderers
  datadiff.rules
  datadiff.on_result    callable(result) run with a copy of the frozen result
                        before rendering
  datadiff.commands     a click.Command, added under the entry-point name

Built-in CSV, XLSX, Parquet and the three renderers are imported directly;
they are not registered as entry points, so a plugin cannot replace them.
"""

from __future__ import annotations

import copy
from importlib.metadata import EntryPoints, entry_points

from datadiff.errors import DatadiffError

READER_GROUP = "datadiff.readers"
RENDERER_GROUP = "datadiff.renderers"
RULE_GROUP = "datadiff.rules"
ON_RESULT_GROUP = "datadiff.on_result"
COMMAND_GROUP = "datadiff.commands"
GROUPS = (READER_GROUP, RENDERER_GROUP, RULE_GROUP, ON_RESULT_GROUP, COMMAND_GROUP)


def group_entry_points(group: str) -> EntryPoints:
    if group not in GROUPS:
        raise ValueError(f"unknown plugin group {group}")
    return entry_points(group=group)


def plugin_names(group: str) -> list[str]:
    return [item.name for item in group_entry_points(group)]


def load_plugins(group: str) -> list[tuple[str, object]]:
    loaded: list[tuple[str, object]] = []
    for item in group_entry_points(group):
        loaded.append((item.name, item.load()))
    return loaded


def notify_on_result(result: object) -> None:
    """Call ``datadiff.on_result`` hooks with a copy of the frozen result.

    The copy is made after the report hash exists. A hook cannot change the
    bytes that will be rendered or the hash.
    """
    snapshot = copy.deepcopy(result)
    for name, func in load_plugins(ON_RESULT_GROUP):
        if not callable(func):
            raise DatadiffError("DD010", f"on_result plugin {name} is not callable")
        try:
            func(snapshot)
        except DatadiffError:
            raise
        except Exception as exc:
            raise DatadiffError("DD010", f"on_result plugin {name} failed: {exc}") from exc
