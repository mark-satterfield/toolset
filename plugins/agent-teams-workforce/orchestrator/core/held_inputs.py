"""Fingerprint what, outside its worktree, can change the outcome of a Task's build.

A held Task waits for its own content, its blockers, other Tasks it waits for and its
specification files to change (:func:`held_state`). A prerequisite diagnosis is identified by the
same inputs (:func:`task_inputs`), so the same failure on unchanged inputs is never diagnosed again.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

import beads_contract

from .io import JsonValue, json_object

if TYPE_CHECKING:
    from collections.abc import Sequence

    import beadgraph
    from bead_metadata import BuildContract


def _hashed(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def _content(path: Path) -> str | None:
    """Hash a file's content.

    Returns:
        The SHA-256 of its bytes; None when there is no such file.

    """
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _closed(graph: beadgraph.Graph, tasks: Sequence[str]) -> dict[str, bool | None]:
    """Read whether each Task is closed.

    Returns:
        Each Task, and None for one the tracker does not hold.

    """
    return {task: graph.beads[task].closed if task in graph.beads else None for task in tasks}


def _record_of(graph: beadgraph.Graph, task: str) -> dict[str, JsonValue] | None:
    return next((record for record in graph.records if record.get("id") == task), None)


def _task_facts(graph: beadgraph.Graph, held: dict[str, JsonValue] | None) -> dict[str, object] | None:
    """Read what a Task asks for and what it waits on, and nothing its ranking or its build changes.

    Returns:
        Its title, description, criteria and build contract, and whether each Task that blocks it
        is closed; None for one the tracker does not hold. ``buildPrerequisites`` is evidence of the
        blockers, so it is left out.

    """
    if held is None:
        return None
    contract: dict[str, JsonValue] = {
        name: value
        for name, value in json_object(beads_contract.read_contract(held)).items()
        if name != "buildPrerequisites"
    }
    return {
        "content": [held.get("title"), held.get("description"), held.get("acceptance_criteria"), contract],
        "blockers": _closed(graph, sorted(graph.beads[str(held["id"])].blockers)),
    }


def specification_files(held: dict[str, JsonValue], project: Path) -> set[Path]:
    """Name a Task's specification files.

    Args:
        held: The Task's tracker record.
        project: The folder its specification paths are relative to.

    Returns:
        The files of its ``spec_path`` and ``spec_paths`` and the source of its test strategy.

    """
    contract: BuildContract = beads_contract.read_contract(held)
    strategy: JsonValue = (contract.get("testStrategy") or {}).get("source")
    sources: list[str] = [strategy] if isinstance(strategy, str) else []
    stated: list[str] = [*contract.get("specPaths", []), contract.get("specPath", ""), *sources]
    return {project / path.partition("#")[0] for path in stated if path}


def task_inputs(graph: beadgraph.Graph, task: str, project: Path) -> str:
    """Fingerprint what, outside its worktree, can change the outcome of a Task's suite.

    Args:
        graph: The tracker, with descriptions.
        task: The Task.
        project: The folder its specification paths are relative to.

    Returns:
        The SHA-256 hex digest of the Task's content and blockers and its specification files' content.

    """
    held: dict[str, JsonValue] = _record_of(graph, task) or {}
    return _hashed(
        [
            _task_facts(graph, held or None),
            {str(path): _content(path) for path in specification_files(held, project)},
        ],
    )


def held_state(graph: beadgraph.Graph, task: str, tasks: Sequence[str], files: Sequence[str]) -> str:
    """Fingerprint what a held Task waits to change, its own work left out.

    Args:
        graph: The tracker, with descriptions; the Task, its blockers and ``tasks`` are enough.
        task: The held Task.
        tasks: Other Tasks it waits for.
        files: Its specification files; a missing file counts by its absence.

    Returns:
        The SHA-256 hex digest. ``OSError`` propagates when a file cannot be read.

    """
    return _hashed(
        [
            _task_facts(graph, _record_of(graph, task)),
            _closed(graph, tasks),
            {path: _content(Path(path)) for path in files},
        ],
    )
