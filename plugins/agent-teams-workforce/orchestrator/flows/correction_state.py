"""What every step of a correction shares: its registry, its names, its record and its facts.

A record's journal, its backups and its outputs are in one folder of their own
(``correction-journals/<record id>/``), so nothing a correction writes is in an Epic's folder
before ``correction.apply``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
import buildowner
from driver_surface_types import ARCH_PATH_ENV
from matrixstore import matrix_path, read_matrix
from matrixtasks import tasks_of

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import WORK_FOLDER
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import value_artifact
from orchestrator.core.tools import env_path
from orchestrator.flows.elaboration_files import control_repository, project_root

if TYPE_CHECKING:
    from step_journal_contract import ValueArtifact

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.tools import Tools

REGISTRY: Final[Registry] = Registry()
"""The code of a correction's steps; a check of its journal uses this registry."""

RESOLVE: Final = "correction.resolve"
DESIGN: Final = "correction.design"
SPECIFICATION: Final = "correction.specification"
TASKS: Final = "correction.tasks"
APPLY: Final = "correction.apply"

PROBLEM: Final = "correction problem"
"""The label of the file that holds a record's problem and its relevant inputs."""
DECISION: Final = "design decision"
"""The file artifact that holds the design a correction decided."""
WRITES_FILE: Final = "writes.json"
CYCLES: Final = "dependency cycles"
"""The label of the file that holds each dependency an attempt left out, with the loop it would close."""
CYCLES_FILE: Final = "cycles.json"

ATTEMPT: Final = "correction attempt"
"""The value artifact of ``correction.resolve`` and ``correction.apply``: when their attempt started."""
PLAN: Final = "correction plan"
"""The value artifact that holds the plan; its last one in walk order is the current one."""


def runs_folder(run: StepRun) -> Path:
    """Name the folder that holds the records' and the step journals' folders.

    Returns:
        Its path.

    """
    return run.journal_path.parents[2]


def record_file(run: StepRun) -> Path:
    """Name the record a step corrects.

    Returns:
        The record's file.

    """
    return runs_folder(run) / corrections.FOLDER / f"{run.journal_path.parent.name}.json"


def work_folder(run: StepRun) -> Path:
    """Name the folder for what the correction's steps write before it is applied.

    Returns:
        Its path.

    """
    return run.journal_path.parent / WORK_FOLDER


def attempt_artifact(run: StepRun) -> ValueArtifact:
    """Record which attempt a step ran in.

    Returns:
        The artifact ``correction.resolve`` and ``correction.apply`` complete with, so a later
        attempt runs them again and a resumed one does not.

    """
    return value_artifact(ATTEMPT, corrections.read(record_file(run))["attempts"][-1]["startedAt"])


def problem_file(run: StepRun, record: corrections.Correction) -> Path:
    """Write what a correction's agents work from: the problem, and the inputs its attempt started with.

    The record itself changes with every attempt and every time the problem is found again. This
    file changes only with the problem and its relevant inputs, so a new attempt on unchanged
    inputs takes the output a session already wrote.

    Args:
        run: The running step.
        record: Its record.

    Returns:
        The file.

    """
    need: dict[str, JsonValue] = {
        name: value for name, value in json_object(record["need"]).items() if name != "evidence"
    }
    attempt: corrections.Attempt = record["attempts"][-1]
    stated: dict[str, JsonValue] = json_object({
        "kind": record["kind"],
        "key": record["key"],
        "need": need,
        "waiting": attempt["tasks"],
        "inputs": attempt["inputs"],
    })
    path: Path = work_folder(run) / "problem.json"
    write_json(path, stated)
    return path


def starts_writing(run: StepRun) -> None:
    """Record that the attempt now writes outside its own folder.

    A step calls this before its first such write, so a failure from then on keeps what the
    attempt itself changed from counting as new inputs (:func:`left_inputs`).

    Args:
        run: The running step.

    """
    attempt: corrections.Attempt = corrections.read(record_file(run))["attempts"][-1]
    write_json(run.journal_path.parent / WRITES_FILE, {ATTEMPT: attempt["startedAt"]})


def left_inputs(path: Path, tools: Tools, stage: str) -> corrections.Facts | None:
    """Read the facts that a failed attempt leaves behind, when it wrote something.

    Args:
        path: The record's file.
        tools: The command boundary.
        stage: The stage a failure is reported at.

    Returns:
        The ``left`` of ``corrections.finish``; None when the record's last attempt wrote nothing
        outside its own folder.

    """
    attempt: corrections.Attempt = corrections.read(path)["attempts"][-1]
    marker: Path = Path(attempt["journal"]).parent / WRITES_FILE
    wrote: bool = marker.is_file() and strict_json(marker)[ATTEMPT] == attempt["startedAt"]
    return read_facts(tools, stage) if wrote else None


def read_facts(tools: Tools, stage: str) -> corrections.Facts:
    """Read the tracker and the matrix now.

    Args:
        tools: The command boundary.
        stage: The stage a failure is reported at.

    Returns:
        What owners and relevant inputs are read from.

    """
    graph: beadgraph.Graph = tools.portfolio_read(stage, beadgraph.load, control_repository(), with_description=True)
    return facts_of(tools, stage, graph)


def facts_of(tools: Tools, stage: str, graph: beadgraph.Graph) -> corrections.Facts:
    """Read the matrix now, beside a tracker read already made.

    The driver's selection and the flow both build their facts here, so the same record has the
    same relevant inputs in both.

    Args:
        tools: The command boundary.
        stage: The stage a failure is reported at.
        graph: The tracker, with descriptions.

    Returns:
        What owners and relevant inputs are read from.

    """
    return corrections.Facts(
        graph=graph,
        builders=buildowner.builders(tasks_of(graph)),
        matrix=tools.portfolio_read(stage, read_matrix, matrix_path(None, os.environ)),
        project=project_root(),
        architecture=env_path(ARCH_PATH_ENV),
    )
