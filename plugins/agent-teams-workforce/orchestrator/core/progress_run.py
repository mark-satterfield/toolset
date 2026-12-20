"""A flow's step plan, rebuilt from the bead's ``run_progress`` and the completion records of its done steps.

The item process keeps the rule "run the first step that is not done" (design 5.3), with the done set
read from the bead instead of a step journal file:

1. Read the bead's ``run_progress``. When it belongs to another flow, or every outermost step of the
   rebuilt plan is done (the owner re-opened a finished bead), start from no done step.
2. Build the flow's root plan, each step keyed by :mod:`atw.beads.completion`, and apply the
   completion record of each done step in order: its artifacts, the steps it planned under itself
   and the steps it planned after itself. A planned step whose key is already among its siblings is
   not added again. A flow that plans its next step only once every step is done extends the plan
   the same way when a done key names no step yet, and once more after the last done key, so a
   plan is finished only when that flow plans no further step. Application stops at the first done key
   that names no step of the plan or has no record; that key and those after it are dropped, so
   those steps run again.
3. Write the plan to the attempt's plan file, ``$ATW_WORK_ROOT/<epic>/steps/<bead>/plan.json``. The
   runner, the step code and the sessions of lead agents (``atw-step-journal``) read and change the
   plan there while the attempt runs. The file is the attempt's working copy, not a record of state:
   the next attempt writes it again from ``run_progress``.
4. After each step, :meth:`ProgressRun.save` records the plan file's done steps.

A step built from a key has the id ``uuid5(STEP_ID_NAMESPACE, key)``, the same on every attempt; a
step code adds while a flow runs keeps the id it was given and is keyed by its place in the plan.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from atw.beads.completion import (
    STEPS_DIR,
    Completion,
    CompletionFormatError,
    completion_path,
    read_completion,
    write_completion,
)
from atw.beads.progress import BeadUpdates, Progress, read_progress, write_progress

from . import step_journal
from .progress_plan import Identity, Plan, root_plan

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from atw.beads.model import Bead
    from atw.ports import Beads

    # isort: split
    from step_journal_contract import Journal, StepId, StepPlan

PLAN_FILE: Final = "plan.json"
"""The attempt's plan file, beside the bead's completion records."""

type Extend = Callable[[Journal], bool]
"""Add, in place, the step a flow plans once every step of its plan is done; False when it plans none."""


@dataclass(frozen=True)
class FlowPlan:
    """A flow's name, its outermost steps, and how it plans its next step once every step is done."""

    flow: str
    plans: Sequence[StepPlan]
    extend: Extend | None = None


def plan_path(identity: Identity) -> Path:
    """Name the attempt's plan file of a bead.

    Args:
        identity: The bead.

    Returns:
        ``<work root>/<epic>/steps/<bead>/plan.json``.

    """
    return identity.work_root / identity.epic / STEPS_DIR / identity.bead / PLAN_FILE


def _record_of(path: Path) -> Completion | None:
    try:
        return read_completion(path)
    except FileNotFoundError, CompletionFormatError:
        return None


def _applied(plan: Plan, completion: Completion, extend: Extend | None) -> bool:
    while not plan.apply(completion):
        if extend is None or not extend(plan.journal):
            return False
    return True


def rebuild(identity: Identity, flow: FlowPlan, progress: Progress) -> tuple[Plan, Progress]:
    """Rebuild a flow's plan from its root plan and the records of the done steps.

    Args:
        identity: The bead.
        flow: The flow's plan.
        progress: The bead's progress in this flow.

    Returns:
        The plan, and the progress of the records applied (the done keys before the first one that
        names no step or has no record).

    """
    plan: Plan = root_plan(flow.flow, identity, flow.plans)
    applied: list[str] = []
    for key in progress.done:
        completion: Completion | None = _record_of(
            completion_path(identity.work_root, identity.epic, identity.bead, key),
        )
        if completion is None or completion.key != key or not _applied(plan, completion, flow.extend):
            break
        applied.append(key)
    while flow.extend is not None and flow.extend(plan.journal):
        pass
    return plan, Progress(flow.flow, tuple(applied))


@dataclass
class ProgressRun:
    """A bead's plan in one flow, its attempt's plan file, and its recorded progress."""

    beads: BeadUpdates
    identity: Identity
    plan: Plan
    progress: Progress
    path: Path
    _saving: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    def start(cls, beads: BeadUpdates, bead: Bead, identity: Identity, flow: FlowPlan) -> ProgressRun:
        """Rebuild the bead's plan and write it to the plan file.

        A finished plan, or progress of another flow, starts over.

        Args:
            beads: The beads port, which records the done steps.
            bead: The bead as read at the start of the attempt.
            identity: Where its records are.
            flow: The plan of the flow this item process runs.

        Returns:
            The run, its plan at the first step not done.

        """
        plan, progress = rebuild(identity, flow, read_progress(bead, flow.flow))
        if plan.finished():
            plan, progress = root_plan(flow.flow, identity, flow.plans), Progress(flow.flow)
        path: Path = plan_path(identity)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        step_journal.create_journal(path, plan.journal)
        return cls(beads, identity, plan, progress, path)

    @classmethod
    async def open(cls, beads: Beads, identity: Identity, flow: FlowPlan) -> ProgressRun:
        """Read the bead and start its run (:meth:`start`).

        Args:
            beads: The beads port.
            identity: The bead and where its records are.
            flow: The plan of the flow this item process runs.

        Returns:
            The run, its plan at the first step not done.

        """
        return cls.start(beads, await beads.show(identity.bead), identity, flow)

    async def save(self) -> Progress:
        """Record the plan file's done steps: new completion records, dropped ones, then ``run_progress``.

        Returns:
            The progress as recorded.

        """
        async with self._saving:
            self.plan.journal = step_journal.read_journal(self.path)
            done: list[tuple[StepId, str]] = self.plan.done_keys()
            keys: tuple[str, ...] = tuple(key for _, key in done)
            if keys == self.progress.done:
                return self.progress
            for key in set(self.progress.done) - set(keys):
                self._record_path(key).unlink(missing_ok=True)
            for step_id, key in done:
                if key not in self.progress.done:
                    write_completion(self._record_path(key), self.plan.completion(step_id))
            self.progress = Progress(self.progress.flow, keys)
            await write_progress(self.beads, self.identity.bead, self.progress)
            return self.progress

    def _record_path(self, key: str) -> Path:
        return completion_path(self.identity.work_root, self.identity.epic, self.identity.bead, key)
