"""Hold a Task until other Tasks close, through the state of those Tasks, with no build slot and no failure.

A step that finds the Task needs an open Task raises :class:`TaskWaitsError`. The build hands back
``waiting-for-prerequisites`` naming those Tasks; the driver does not select the Task while one of
them is open, and the next dispatch runs the step again. No Story, branch or worktree plays a part,
and the build writes no dependency.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final, NoReturn

from orchestrator.core.handback_contract import CONTENTION_CAUSE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.models import StepError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    import beadgraph

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.models import RunContext

WAIT_STAGE: Final = "waiting-for-prerequisites"


class TaskWaitsError(StepError):
    """The Task cannot go on until the Tasks its wait names are closed."""

    def __init__(self, stage: str, headline: str, wait: dict[str, JsonValue]) -> None:
        """Attach the headline and the wait the handback carries."""
        super().__init__(stage, OTHER_CAUSE, (headline,))
        self.headline: str = headline
        self.wait: dict[str, JsonValue] = wait


def wait_for(run: StepRun, graph: beadgraph.Graph, reasons: Mapping[str, str]) -> NoReturn:
    """Hold the Task until each named Task is closed.

    Args:
        run: The step that cannot go on.
        graph: The tracker graph the reasons were found in.
        reasons: Each open Task, and why this one needs it.

    Raises:
        StepError: None of them has a Story, which a wait must name. The cause is transient, so it
            is no failure of the Task, which is not selected while its blocker is open.
        TaskWaitsError: In every other case.

    """
    stage: str = run.step["script"]
    waited: dict[str, str] = {task: graph.beads[task].parent or "" for task in sorted(reasons)}
    headline: str = f"{run.bead} waits for " + "; ".join(f"{task}: {reasons[task]}" for task in waited)
    named: dict[str, str] = {task: story for task, story in waited.items() if story}
    if not named:
        raise StepError(stage, CONTENTION_CAUSE, (headline,))
    evidence: Path = run.context.work / "build" / str(run.step["id"]) / "task-wait.json"
    write_json(evidence, {"task": str(run.bead), "waitsFor": dict(reasons)})
    producers: list[JsonValue] = [
        {
            "task": task,
            "story": story,
            "requiredStage": "built",
            "output": reasons[task],
            "evidence": str(evidence),
        }
        for task, story in named.items()
    ]
    wait: dict[str, JsonValue] = {
        "task": str(run.bead),
        "evidencePath": str(evidence),
        "fingerprint": hashlib.sha256(json.dumps(waited).encode()).hexdigest(),
        "producers": producers,
    }
    raise TaskWaitsError(stage, headline, wait)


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
