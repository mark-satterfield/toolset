"""The rule that only the build closes a Task that releases a package, checked before any other close.

A consumer Task builds as soon as the release Task it depends on closes, so that Task closes only
when its build hands back the proof of its release, and the driver then closes it.
`beads-contract.py bd` (`atw-bd`) refuses every form that would close one: `close` and `done`,
`todo done`, `update --status`, `duplicate`, `supersede`, `batch`, and `duplicates --auto-merge`,
which does not state what it closes.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import Final

from bead_metadata import KEY_RELEASES_PACKAGE
from story_dependencies import IDS, BdCommand, parse_command
from typeguard import CollectionCheckStrategy, typechecked

#: Every bead that releases a package.
RELEASES_QUERY: Final[str] = (
    f"SELECT id FROM issues WHERE JSON_EXTRACT(metadata, '$.{KEY_RELEASES_PACKAGE}') IS NOT NULL"  # ruff: ignore[hardcoded-sql-expression] - The key is a generated constant.
)
CLOSED: Final = "closed"
#: The `bd` commands that close every bead they name first.
CLOSING: Final[frozenset[str]] = frozenset({"close", "done", "duplicate", "supersede"})


def _named(command: BdCommand) -> set[str]:
    return {word for word in command.operands[1:] if IDS.fullmatch(word)}


def _batch(command: BdCommand) -> set[str]:
    """Read the beads a `batch` closes.

    Returns:
        The bead ids.

    """
    names: list[str] = command.values("-f", "--file") or [""]
    rows: list[list[str]] = [
        shlex.split(line, comments=True) for name in names for line in command.text_of(name).splitlines()
    ]
    return {
        row[1]
        for row in rows
        if len(row) > 1 and (row[0] == "close" or (row[0] == "update" and f"status={CLOSED}" in row[2:]))
    }


def _closes(command: BdCommand) -> set[str]:
    """Read the beads a command would close.

    Returns:
        The bead ids; a `duplicate` or `supersede` also names the bead that stays, which is checked too.

    """
    name: str = command.operands[0]
    if name in CLOSING or command.operands[:2] == ("todo", "done"):
        return _named(command)
    if name == "update" and CLOSED in {status.strip().lower() for status in command.values("-s", "--status")}:
        return _named(command)
    return _batch(command) if name == "batch" else set()


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def close_refusal(args: list[str], stdin: str, releases: Callable[[set[str]], set[str]]) -> str:
    """Decide whether a `bd` command would close a Task that releases a package.

    Args:
        args: Arguments after `bd`.
        stdin: The text on its standard input.
        releases: Returns which of the given beads release a package.

    Returns:
        Why the command is refused, or "" when it may run.

    """
    command: BdCommand = parse_command(args, stdin)
    if not command.operands or "--help" in args or "-h" in args:
        return ""
    if command.operands[0] == "duplicates" and "--auto-merge" in args and "--dry-run" not in args:
        return "`bd duplicates --auto-merge` does not state what it closes; close each duplicate by its id"
    try:
        closed: set[str] = _closes(command)
    except (OSError, ValueError) as exc:
        return f"what it closes cannot be read: {exc}"
    refused: set[str] = releases(closed) if closed else set()
    if not refused:
        return ""
    named: str = ", ".join(sorted(refused))
    return f"a Task that releases a package is closed only by its build, on proof of the release: {named}"
