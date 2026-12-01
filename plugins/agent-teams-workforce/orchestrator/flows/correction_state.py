"""What every step of a correction shares: its registry, its names, its record and its facts.

A record's journal, its backups and its outputs are in one folder of their own
(``correction-journals/<record id>/``), so nothing a correction writes is in an Epic's folder
before ``correction.apply``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
import buildowner
from driver_surface_types import ARCH_PATH_ENV
from matrixstore import matrix_path, read_matrix
from matrixtasks import tasks_of

from orchestrator.core import corrections
from orchestrator.core.correction_owner import WORK_FOLDER
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import value_artifact
from orchestrator.core.tools import env_path
from orchestrator.flows.elaboration_files import control_repository, project_root

if TYPE_CHECKING:
    from pathlib import Path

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
