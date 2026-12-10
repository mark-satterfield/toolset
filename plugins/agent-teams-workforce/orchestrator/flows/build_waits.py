"""Hold a Task until other Tasks close, through the state of those Tasks, with no build slot and no failure.

A step that finds the Task needs an open Task holds it (:func:`wait_for`). The build hands back
``stopped-until-changed`` with hold inputs that name those Tasks, and the next dispatch runs the
step again. No Story or branch plays a part, and the build writes no dependency. A selection that
names no specialist after it was asked for at least one holds the Task until the agent roster
changes, with a ``roster-finding`` (:func:`roster_held`). A Task whose repository's deploy reads SSM
parameters another repository publishes and AWS dev lacks waits for their producers
(:func:`parameters_held`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NoReturn

import beadgraph
from driver_surface_types import PROJECT_ROOT_ENV

from orchestrator.core import corrections
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import env_path
from orchestrator.flows import build_hooks
from orchestrator.flows.build_state import PLUGIN, workspace_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from orchestrator.core.handback_contract import HoldInputs, ParameterHold
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import StepRun

ROSTER: Final = PLUGIN / "agents"
"""The agent roster whose definitions a selection chooses from."""


def hold_inputs(
    graph: beadgraph.Graph,
    task: str,
    tree: Path,
    records: Iterable[Path] = (),
    tasks: Iterable[str] = (),
) -> HoldInputs:
    """Name what, besides its worktree, ends a Task's hold.

    Args:
        graph: The tracker with descriptions, read before the decision to hold the Task.
        task: The held Task.
        tree: Its worktree. A file in it is left out: only the Task's own work there counts.
        records: The correction records it waits for.
        tasks: Other Tasks it waits for that need not block it.

    Returns:
        The hold inputs, with the Task's specification files.

    """
    held: dict[str, JsonValue] = next((record for record in graph.records if record.get("id") == task), {})
    specified: set[Path] = corrections.specification_files(held, env_path(PROJECT_ROOT_ENV))
    files: list[str] = sorted(str(path) for path in specified if not path.is_relative_to(tree))
    named: list[str] = sorted({str(path) for path in records})
    waited: list[str] = sorted(set(tasks))
    return {
        "task": task,
        "tasks": waited,
        "files": files,
        "records": named,
        "fingerprint": corrections.held_state(graph, task, waited, files, named),
    }


def wait_for(run: StepRun, graph: beadgraph.Graph, reasons: Mapping[str, str]) -> NoReturn:
    """Hold the Task until each named Task is closed.

    Args:
        run: The step that cannot go on.
        graph: The tracker graph the reasons were found in, with descriptions.
        reasons: Each open Task, and why this one needs it.

    Raises:
        TaskHeldError: Always.

    """
    headline: str = f"{run.bead} waits for " + "; ".join(f"{task}: {reasons[task]}" for task in sorted(reasons))
    records = corrections.blocking_records(run.journal_path.parent.parent, str(run.bead))
    tree: Path = workspace_of(run).tree
    raise build_hooks.TaskHeldError(
        headline,
        StepError(run.step["script"], OTHER_CAUSE, (headline,)),
        {"worktree": str(tree), "refs": []},
        hold_inputs(graph, str(run.bead), tree, records, reasons),
    )


def roster_held(run: StepRun, selector: str, detail: str) -> NoReturn:
    """Hold the Task whose selector named no specialist after it was asked for at least one.

    No specialist in the roster covers the work, so the roster's owner must act: a ``roster-finding``
    names the selector and the work, and the Task is held until an agent definition, the Task's inputs
    or its worktree changes.

    Args:
        run: The step that found the empty selection.
        selector: The agent that selected no specialist.
        detail: The work it was asked to cover.

    Raises:
        TaskHeldError: Always.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(
        run.step["script"],
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    tree: Path = workspace_of(run).tree
    records = corrections.blocking_records(run.journal_path.parent.parent, str(run.bead))
    held: HoldInputs = hold_inputs(graph, str(run.bead), tree, records)
    files: list[str] = sorted({*held["files"], *(str(path) for path in ROSTER.glob("*.md"))})
    inputs: HoldInputs = {
        "task": held["task"],
        "tasks": held["tasks"],
        "files": files,
        "records": held["records"],
        "fingerprint": corrections.held_state(graph, held["task"], held["tasks"], files, held["records"]),
    }
    headline: str = (
        f"{run.bead} is stopped until the agent roster changes: {selector} selected no specialist after it was "
        f"asked to select at least one, so no agent in {ROSTER} covers {detail}"
    )
    record_for_run(run, str(run.bead), kind="roster-finding", detail=headline, evidence=(str(ROSTER),))
    raise build_hooks.TaskHeldError(
        headline,
        StepError(run.step["script"], OTHER_CAUSE, (headline,)),
        {"worktree": str(tree), "refs": []},
        inputs,
    )


def parameters_held(run: StepRun, headline: str, parameters: ParameterHold) -> NoReturn:
    """Hold the Task until the SSM parameters its repository's deploy reads stand somewhere else.

    The hold also names what ends every other hold with inputs; the driver ends it when the state of
    the parameters changes: AWS dev holds one of them, or a producer's deploy or own wait ends, its
    develop branch moves or a Story of it deploys.

    Args:
        run: The step whose checks found the wait.
        headline: What the Task waits for, naming where each producer stands.
        parameters: The parameters, their producers and their state.

    Raises:
        TaskHeldError: Always.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(
        run.step["script"],
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    tree: Path = workspace_of(run).tree
    records = corrections.blocking_records(run.journal_path.parent.parent, str(run.bead))
    held: HoldInputs = hold_inputs(graph, str(run.bead), tree, records)
    held["parameters"] = parameters
    stated: str = f"{run.bead} {headline}"
    raise build_hooks.TaskHeldError(
        stated,
        StepError(run.step["script"], OTHER_CAUSE, (stated,)),
        {"worktree": str(tree), "refs": []},
        held,
    )
