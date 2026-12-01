"""Add one correction's Tasks to a Story's Tasks file as it is now.

Several corrections can add Tasks to one Story, and one that stopped can go on after another has
changed the file. Each adds only its own rows, and leaves every other row as it is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from bead_metadata import KEY_ELAB_KEY
from typeguard import check_type

from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.models import StepError
from orchestrator.flows.correction_resolve import ADDED_PART
from orchestrator.flows.correction_state import APPLY
from orchestrator.flows.correction_writes import WRITES, WRITTEN, digest

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.corrections import Facts
    from orchestrator.flows.correction_writes import Copies, Write

type Row = dict[str, JsonValue]
type Rows = dict[str, list[Row]]

IDENTITY: Final[dict[str, tuple[str, ...]]] = {"tasks": ("key", "reuses"), "edges": ("from", "to"), "scores": ("key",)}
"""What tells one row of each list of a Tasks file from another."""
BEFORE: Final = "rows-before"
AFTER: Final = "rows-after"


def taken_keys(facts: Facts, story: str) -> dict[str, str]:
    """Find the Tasks that corrections added to a Story, also those not in its Tasks file yet.

    Args:
        facts: The tracker.
        story: The Story; empty for one that does not exist yet.

    Returns:
        Each Task's elaboration key, with its key in the Tasks file.

    """
    added: list[str] = [
        bead.metadata.get(KEY_ELAB_KEY, "") for bead in facts.graph.beads.values() if story and bead.parent == story
    ]
    return {name: name.partition(ADDED_PART)[2].partition(":")[2] for name in added if ADDED_PART in name}


def file_keys(tasks_file: Path) -> set[str]:
    """Read the keys a Tasks file holds.

    Args:
        tasks_file: The Story's Tasks file.

    Returns:
        The key of each Task.

    """
    return {str(row["key"]) for row in _rows(strict_json(tasks_file))["tasks"]}


def _rows(document: Row) -> Rows:
    return {name: check_type(document[name], list[Row]) for name in IDENTITY}


def _identity(name: str, row: Row) -> tuple[str, ...]:
    return tuple(str(row.get(part)) for part in IDENTITY[name])


def _absent(held: Rows, prepared: Rows, keys: set[str]) -> Rows:
    """Find the rows of the new Tasks that a Tasks file lacks.

    Returns:
        The rows to add to each list.

    """
    present: dict[str, set[tuple[str, ...]]] = {
        name: {_identity(name, row) for row in rows} for name, rows in held.items()
    }
    return {
        name: [
            row for row in rows if keys.intersection(_identity(name, row)) and _identity(name, row) not in present[name]
        ]
        for name, rows in prepared.items()
    }


def add_rows(folder: Path, target: Path, prepared: Path, keys: list[str], copies: Copies) -> None:
    """Add the new Tasks, their edges and their scores to the Tasks file, unless that is done.

    What the file says before and after is saved first, so a stopped write can go on.

    Args:
        folder: The folder of the attempt's Tasks.
        target: The Story's Tasks file.
        prepared: The Tasks file as the work was prepared.
        keys: The new Tasks' keys.
        copies: The copies.

    Raises:
        StepError: The file does not keep a row.

    """
    if (folder / WRITTEN).is_file():
        return
    wanted: Rows = _rows(strict_json(prepared))
    document: Row = strict_json(target)
    held: Rows = _rows(document)
    lacking: Rows = _absent(held, wanted, set(keys))
    if any(lacking.values()):
        before: str = target.read_bytes().decode("utf-8")
        (folder / BEFORE).write_bytes(before.encode("utf-8"))
        write_json(folder / AFTER, {**document, **{name: [*held[name], *rows] for name, rows in lacking.items()}})
        after: str = (folder / AFTER).read_bytes().decode("utf-8")
        write: Write = {
            "target": str(target),
            "before": digest(before),
            "after": str(digest(after)),
            "backup": str(folder / BEFORE),
            "content": str(folder / AFTER),
        }
        write_json(folder / WRITES, json_object({"writes": [write]}))
        copies.write(str(target), after)
    if any(_absent(_rows(strict_json(target)), wanted, set(keys)).values()):
        raise StepError(APPLY, OTHER_CAUSE, (f"{target} does not have the rows of {', '.join(keys)}",))
    write_json(folder / WRITTEN, {"written": True})
