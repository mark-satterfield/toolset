"""Tell the driver which correction records have something to run, and release them at its start.

The driver runs this file as a command:

- ``correction_items.py select <runs>`` reads the driver's tracker records, a JSON array, from
  standard input. It prints ``{"rows": [...], "problems": {...}}``: one row for each record with
  something to run, oldest first, and why each record that could not be read or judged was left out.
  A record whose repository the ``polyrepo`` configuration puts out of scope is no row: it holds no
  slot, and it stays on disk unchanged.
  It removes each defunct record: every Task it waits for is gone from the tracker, and no Epic can
  own it. Such a record is neither a row nor a problem.
- ``correction_items.py release <runs>`` allows each failed record one more attempt and prints
  ``{"released": [...]}``.
- ``correction_items.py overspent <runs>`` reads ``{"paths": [...], "detail": "..."}`` from standard
  input: the records of a dispatch the driver stopped for spending without progress. It fails the
  attempt that was running, with that detail, and prints ``{"failed": <its record's path>}``, or null
  when no attempt was running.

``<runs>`` is the folder that holds the step journals' folder. ``select`` writes nothing there but
the removal of defunct records.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import tempfile
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    importlib.import_module("orchestrator")  # The package adds the shared contract paths.

import beadgraph
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.correction_owner import Owners, started_epic
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.tools import Tools
from orchestrator.flows.correction_state import facts_of, left_inputs
from orchestrator.flows.repository_creation import out_of_scope

if TYPE_CHECKING:
    from collections.abc import Sequence

    from step_journal_contract import Step

STAGE: Final = "correction:select"
SELECT: Final = "select"
RELEASE: Final = "release"
OVERSPENT: Final = "overspent"
RECORD_ERRORS: Final = (OSError, KeyError, ValueError, TypeError, TypeCheckError, beadgraph.GraphError)
"""What one record's facts can raise; it costs only that record."""


class Row(TypedDict):
    """One record that has something to run."""

    path: str
    kind: str
    output: str
    waiting: list[str]
    waitingEpics: list[str]
    epic: str | None
    started: bool


class Selected(TypedDict):
    """What ``select`` prints."""

    rows: list[Row]
    problems: dict[str, str]


class Overspent(TypedDict):
    """What ``overspent`` reads."""

    paths: list[str]
    detail: str


def _owner(owners: Owners, record: corrections.Correction, started: str | None) -> str | None:
    """Name the Epic a record's correction runs under.

    Returns:
        The Epic it started under while that Epic is open, else its owner; None when it has none.

    """
    held: beadgraph.Bead | None = owners.facts.graph.beads.get(started or "")
    return owners.owner(record) if held is None or held.closed else held.id


def _row(owners: Owners, runs: Path, record: corrections.Correction, excluded: frozenset[str]) -> Row | None:
    """Describe a record for the driver.

    Args:
        owners: The tracker's owners.
        runs: The runs folder.
        record: The record.
        excluded: The repositories out of scope.

    Returns:
        Its row; None when it has nothing to run or its repository is out of scope.

    """
    need: dict[str, JsonValue] = json_object(record["need"])
    repository: JsonValue = json_object(record["key"]).get("repository") or need.get("repository")
    if repository in excluded:
        return None
    facts: corrections.Facts = owners.facts
    if corrections.action(record, facts) is None:
        return None
    started: str | None = started_epic(runs, record["id"])
    tasks: list[str] = [row["task"] for row in record["waiting"]]
    epics: set[str] = {found.id for task in tasks if (found := facts.graph.epic_of(task)) is not None}
    return {
        "path": str(corrections.path_of(runs, record)),
        "kind": record["kind"],
        "output": str(need.get("output") or need.get("file") or json.dumps(record["key"])),
        "waiting": tasks,
        "waitingEpics": sorted(epics),
        "epic": _owner(owners, record, started),
        "started": started is not None,
    }


def _judged(owners: Owners, runs: Path, record: corrections.Correction, excluded: frozenset[str]) -> Row | str | None:
    try:
        return _row(owners, runs, record, excluded)
    except RECORD_ERRORS as error:
        return f"{type(error).__name__}: {error}"


def _defunct(owners: Owners, record: corrections.Correction) -> bool:
    """Tell whether every Task a record waits for is gone from the tracker and no Epic can own it.

    Returns:
        True when nothing can run the record and nothing waits for it.

    """
    return corrections.tasks_gone(record, owners.facts.graph) and owners.owner(record) is None


def _removed(owners: Owners, runs: Path, record: corrections.Correction) -> bool | str:
    """Remove a defunct record.

    Returns:
        True when it was removed, False when it is not defunct, or why it could not be judged.

    """
    try:
        if not _defunct(owners, record):
            return False
        return corrections.remove_defunct(corrections.path_of(runs, record), partial(_defunct, owners))
    except RECORD_ERRORS as error:
        return f"{type(error).__name__}: {error}"


def select(runs: Path, records: Sequence[dict[str, JsonValue]], tools: Tools) -> Selected:
    """Choose the records that have something to run, and remove the defunct ones.

    Args:
        runs: The folder that holds the step journals' folder.
        records: Every tracker record, closed ones included, with its description.
        tools: The command boundary.

    Returns:
        A row for each, oldest first, and the problem of each record that gave none. A removed
        record, and a record of a repository out of scope, has neither.

    """
    loaded: corrections.Loaded = corrections.load(runs)
    beads: dict[str, beadgraph.Bead] = {str(held["id"]): beadgraph.bead_of(held) for held in records}
    graph: beadgraph.Graph = beadgraph.Graph(beads=beads, source="the driver", records=list(records))
    owners: Owners = Owners(facts_of(tools, STAGE, graph))
    held: dict[str, corrections.Correction] = {
        str(corrections.path_of(runs, record)): record for record in loaded.records
    }
    removed: dict[str, bool | str] = {path: _removed(owners, runs, record) for path, record in held.items()}
    excluded: frozenset[str] = out_of_scope()
    judged: dict[str, Row | str | None] = {
        path: _judged(owners, runs, record, excluded) for path, record in held.items() if removed[path] is False
    }
    problems: dict[str, str] = {str(path): error for path, error in loaded.unreadable.items()}
    problems.update({path: found for path, found in removed.items() if isinstance(found, str)})
    problems.update({path: found for path, found in judged.items() if isinstance(found, str)})
    return {"rows": [found for found in judged.values() if isinstance(found, dict)], "problems": problems}


def _last_started(record: corrections.Correction) -> str:
    """Tell when a record's unfinished attempt last started a step.

    Returns:
        The time, in the journal's sortable format; empty when no attempt is unfinished or none of
        its steps started.

    """
    journals: list[Path] = [Path(held["journal"]) for held in record["attempts"] if held["finishedAt"] is None]
    journal: Path | None = next((path for path in journals if path.is_file()), None)
    if journal is None:
        return ""
    steps: list[Step] = step_journal.steps_in_order(step_journal.read_journal(journal))
    return max((step.get("started", "") for step in steps), default="")


def overspent(runs: Path, paths: Sequence[str], detail: str, tools: Tools) -> Path | None:
    """Fail the attempt that was running when the driver stopped a dispatch for its spend.

    A dispatch runs its records one after another, so the attempt that was running is the
    unfinished one that started a step last.

    Args:
        runs: The folder that holds the step journals' folder.
        paths: The records the dispatch named. One that cannot be read is left as it is.
        detail: What the attempt spent.
        tools: The command boundary.

    Returns:
        Its record's file; None when no attempt had started a step.

    """
    held: dict[Path, corrections.Correction] = {
        corrections.path_of(runs, record): record for record in corrections.load(runs).records
    }
    started: dict[Path, str] = {path: _last_started(record) for path, record in held.items() if str(path) in paths}
    running: Path | None = max(started, key=lambda path: started[path], default=None)
    if running is None or not started[running]:
        return None
    corrections.finish(running, "failed", detail, left=left_inputs(running, tools, STAGE))
    return running


def _answer(command: str, runs: Path) -> object:
    if command == RELEASE:
        return {"released": [str(path) for path in corrections.release(runs)]}
    if command == OVERSPENT:
        stopped: Overspent = check_type(json.load(sys.stdin), Overspent)
        with tempfile.TemporaryDirectory() as evidence:
            failed: Path | None = overspent(runs, stopped["paths"], stopped["detail"], Tools(Path(evidence)))
        return {"failed": None if failed is None else str(failed)}
    records: list[dict[str, JsonValue]] = check_type(
        json.load(sys.stdin),
        list[dict[str, JsonValue]],
        collection_check_strategy=CollectionCheckStrategy.FIRST_ITEM,
    )
    with tempfile.TemporaryDirectory() as evidence:
        return select(runs, records, Tools(Path(evidence)))


def main() -> int:
    """Run the command.

    Returns:
        0 when it ran, even when some records have problems.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(SELECT, RELEASE, OVERSPENT))
    parser.add_argument("runs", type=Path)
    options: argparse.Namespace = parser.parse_args()
    runs: Path = check_type(options.runs, Path)
    sys.stdout.write(json.dumps(_answer(check_type(options.command, str), runs)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
