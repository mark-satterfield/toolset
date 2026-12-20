"""A flow's step plan, rebuilt from the bead's ``run_progress`` and the completion records of its done steps.

The item process keeps the rule "run the first step that is not done" (design 5.3), with the done set
read from the bead instead of a step journal file:

1. Read the bead's ``run_progress``. When it belongs to another flow, or every outermost step of the
   rebuilt plan is done (the owner re-opened a finished bead), start from no done step.
2. Build the flow's root plan, each step keyed by :mod:`atw.beads.completion`, and apply the
   completion record of each done step in order: its artifacts, the steps it planned under itself
   and the steps it planned after itself. A planned step whose key is already among its siblings is
   not added again. Application stops at the first done key that names no step of the plan or has
   no record; that key and those after it are dropped, so those steps run again.
3. Run the first step not done. When it completes, its completion record is written once and its key
   is appended to ``run_progress`` with one ``bd update``.

The plan is held in memory as a :class:`Journal`, so step code reads it as it reads a journal. A step
built from a key has the id ``uuid5(STEP_ID_NAMESPACE, key)``, the same on every attempt; a step
code adds while a flow runs keeps the id it was given and is keyed by its place in the plan.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from atw.beads.completion import (
    Completion,
    CompletionFormatError,
    completion_path,
    read_completion,
    write_completion,
)
from atw.beads.progress import BeadUpdates, Progress, read_progress, write_progress

from .progress_plan import Identity, Plan, root_plan

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from atw.beads.model import Bead

    # isort: split
    from step_journal_contract import StepId, StepPlan


def _record_of(path: Path) -> Completion | None:
    try:
        return read_completion(path)
    except FileNotFoundError, CompletionFormatError:
        return None


def rebuild(flow: str, identity: Identity, plans: Sequence[StepPlan], progress: Progress) -> tuple[Plan, Progress]:
    """Rebuild a flow's plan from its root plan and the records of the done steps.

    Args:
        flow: The flow name.
        identity: The bead.
        plans: The flow's outermost steps.
        progress: The bead's progress in this flow.

    Returns:
        The plan, and the progress of the records applied (the done keys before the first one that
        names no step or has no record).

    """
    plan: Plan = root_plan(flow, identity, plans)
    applied: list[str] = []
    for key in progress.done:
        completion: Completion | None = _record_of(
            completion_path(identity.work_root, identity.epic, identity.bead, key),
        )
        if completion is None or completion.key != key or not plan.apply(completion):
            break
        applied.append(key)
    return plan, Progress(flow, tuple(applied))


@dataclass
class ProgressRun:
    """A bead's plan in one flow and its recorded progress."""

    beads: BeadUpdates
    identity: Identity
    plan: Plan
    progress: Progress

    @classmethod
    def start(
        cls,
        beads: BeadUpdates,
        bead: Bead,
        identity: Identity,
        flow: str,
        plans: Sequence[StepPlan],
    ) -> ProgressRun:
        """Rebuild the bead's plan; a finished plan, or progress of another flow, starts over.

        Args:
            beads: The beads port, which records each completed step.
            bead: The bead as read at the start of the attempt.
            identity: Where its records are.
            flow: The flow this item process runs.
            plans: The flow's outermost steps.

        Returns:
            The run, its plan at the first step not done.

        """
        plan, progress = rebuild(flow, identity, plans, read_progress(bead, flow))
        if plan.finished():
            plan, progress = root_plan(flow, identity, plans), Progress(flow)
        return cls(beads, identity, plan, progress)

    async def record(self, step_id: StepId) -> Progress:
        """Record a done step: its completion record once, then its key in ``run_progress``.

        Args:
            step_id: The step, already marked done in the plan.

        Returns:
            The progress written.

        """
        completion: Completion = self.plan.completion(step_id)
        path: Path = completion_path(
            self.identity.work_root,
            self.identity.epic,
            self.identity.bead,
            completion.key,
        )
        write_completion(path, completion)
        self.progress = self.progress.with_step(completion.key)
        await write_progress(self.beads, self.identity.bead, self.progress)
        return self.progress
