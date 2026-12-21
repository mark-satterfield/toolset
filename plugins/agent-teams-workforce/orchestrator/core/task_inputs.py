"""Fingerprint what, outside its worktree, can change the outcome of a Task's build.

A prerequisite diagnosis is identified by the Task's content, its blockers and its specification
files (:func:`task_inputs`), so the same failure on unchanged inputs is never diagnosed again.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import beads_contract

from .io import JsonValue, json_object

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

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


def _task_facts(graph: beadgraph.Graph, task_record: dict[str, JsonValue] | None) -> dict[str, object] | None:
    """Read what a Task asks for and what it waits on, and nothing its ranking or its build changes.

    Returns:
        Its title, description, criteria and build contract, and whether each Task that blocks it
        is closed; None for one the tracker does not hold. ``buildPrerequisites`` is evidence of the
        blockers, so it is left out.

    """
    if task_record is None:
        return None
    contract: dict[str, JsonValue] = {
        name: value
        for name, value in json_object(beads_contract.read_contract(task_record)).items()
        if name != "buildPrerequisites"
    }
    return {
        "content": [
            task_record.get("title"),
            task_record.get("description"),
            task_record.get("acceptance_criteria"),
            contract,
        ],
        "blockers": _closed(graph, sorted(graph.beads[str(task_record["id"])].blockers)),
    }


def _specification_files(task_record: dict[str, JsonValue], project: Path) -> set[Path]:
    """Name a Task's specification files.

    Args:
        task_record: The Task's tracker record.
        project: The folder its specification paths are relative to.

    Returns:
        The files of its ``spec_path`` and ``spec_paths`` and the source of its test strategy.

    """
    contract: BuildContract = beads_contract.read_contract(task_record)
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
    task_record: dict[str, JsonValue] = _record_of(graph, task) or {}
    return _hashed(
        [
            _task_facts(graph, task_record or None),
            {str(path): _content(path) for path in _specification_files(task_record, project)},
        ],
    )
