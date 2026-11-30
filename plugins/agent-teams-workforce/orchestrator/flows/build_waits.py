"""Hold a Task until other Tasks close, through the state of those Tasks, with no build slot and no failure.

A step that finds the Task needs an open Task holds it (:func:`wait_for`). The build hands back
``stopped-until-changed`` with hold inputs that name those Tasks, and the next dispatch runs the
step again. No Story or branch plays a part, and the build writes no dependency.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NoReturn

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
from driver_surface_types import PROJECT_ROOT_ENV

from orchestrator.core import corrections
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.models import StepError
from orchestrator.core.tools import env_path
from orchestrator.flows import build_hooks
from orchestrator.flows.build_state import workspace_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    import beadgraph

    from orchestrator.core.handback_contract import HoldInputs
    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.models import RunContext

WAIT_STAGE: Final = "waiting-for-prerequisites"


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


def handback(context: RunContext, journal: Path, headline: str, wait: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Give the build slot back while a Task waits, with no failure.

    Args:
        context: The dispatch context.
        journal: The Task's journal file.
        headline: What it waits for.
        wait: The structured wait.

    Returns:
        The ``waiting-for-prerequisites`` handback.

    """
    return {
        "ok": False,
        "stage": WAIT_STAGE,
        "beadId": context.bead,
        "headline": headline,
        "detailPath": str(journal),
        "sessions": json_object({"sessions": context.sessions})["sessions"],
        "lifecycleDone": False,
        "waitingForPrerequisites": wait,
    }
