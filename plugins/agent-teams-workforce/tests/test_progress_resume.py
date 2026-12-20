"""Test 6: the runner starts at the first step not in ``run_progress`` and records each completed step."""

from __future__ import annotations

import asyncio
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from atw.beads.completion import completion_path
from atw.beads.model import KEY_RUN_PROGRESS, Bead, BeadChange
from atw.beads.progress import Progress, parse_progress
from orchestrator.core import step_journal
from orchestrator.core.progress_plan import Identity
from orchestrator.core.progress_run import FlowPlan, ProgressRun

# isort: split
from step_journal_contract import STATUS_DONE, Journal, Step, StepId, StepPlan

if TYPE_CHECKING:
    from pathlib import Path


FLOW: Final = "task-to-deploy"
BEAD: Final = "ssbd-t1.1.1"
EPIC: Final = "ssbd-t1"
ROOT_PLANS: Final[list[StepPlan]] = [
    {"description": "Prepare", "purpose": "prepare", "script": "build:prepare"},
    {"description": "Write", "purpose": "write", "agent": "agent-teams-workforce:writer"},
    {"description": "Check", "purpose": "check", "script": "build:check"},
]
ADDED: Final[Step] = {
    "id": StepId("0a0a0a0a-0000-4000-8000-000000000001"),
    "description": "Fix",
    "purpose": "fix what prepare found",
    "script": "build:fix",
    "status": "planned",
    "artifacts": [],
    "steps": [],
}


class FakeBeads:
    """Hold each bead's metadata in memory and answer the one call progress makes."""

    def __init__(self) -> None:
        """Start with no metadata."""
        self.metadata: dict[str, dict[str, str]] = {}
        self.updates: list[tuple[str, BeadChange]] = []

    def bead(self) -> Bead:
        """Return the bead as ``bd show`` would, with its metadata.

        Returns:
            The bead.

        """
        return Bead(
            id=BEAD,
            title="Build",
            type="task",
            status="in_progress",
            metadata=MappingProxyType(dict(self.metadata.get(BEAD, {}))),
        )

    async def update(self, bead_id: str, change: BeadChange, *, if_assignee: str | None = None) -> bool:
        """Apply the metadata of a change.

        Returns:
            True: the change is always written.

        """
        del if_assignee
        self.updates.append((bead_id, change))
        self.metadata.setdefault(bead_id, {}).update(change.set_metadata)
        return True


def _identity(work_root: Path) -> Identity:
    return Identity(bead=BEAD, epic=EPIC, bead_type="task", pipeline="build", work_root=work_root)


def _start(beads: FakeBeads, work_root: Path, flow: str = FLOW) -> ProgressRun:
    return ProgressRun.start(beads, beads.bead(), _identity(work_root), FlowPlan(flow, ROOT_PLANS))


def _finish_next(journal: Journal) -> Step:
    step: Step | None = step_journal.next_step(journal)
    assert step is not None
    step["status"] = STATUS_DONE
    return step


def _complete_next(run: ProgressRun) -> Step:
    step: Step = step_journal.update_journal(run.path, _finish_next)
    asyncio.run(run.save())
    return step


def _done(beads: FakeBeads) -> Progress | None:
    return parse_progress(beads.metadata[BEAD][KEY_RUN_PROGRESS])


def test_first_attempt_runs_from_the_first_step_and_records_each(tmp_path: Path) -> None:
    """A bead with no progress runs from its first step; each completed step is recorded."""
    beads: FakeBeads = FakeBeads()
    run: ProgressRun = _start(beads, tmp_path)
    first: Step = _complete_next(run)
    assert first["script"] == "build:prepare"
    second: Step = _complete_next(run)
    assert second["agent"] == "writer"
    assert _done(beads) == Progress(FLOW, (f"{FLOW}/build:prepare", f"{FLOW}/writer"))
    assert len(beads.updates) == 2
    record: Path = completion_path(tmp_path, EPIC, BEAD, f"{FLOW}/writer")
    assert record.is_file()


def test_resume_starts_at_the_first_step_not_done_with_what_done_steps_produced(tmp_path: Path) -> None:
    """A new attempt starts at the first step not done, with the done steps' artifacts and planned steps."""
    beads: FakeBeads = FakeBeads()
    run: ProgressRun = _start(beads, tmp_path)

    def prepare_found_lint(journal: Journal) -> None:
        prepare: Step = _finish_next(journal)
        prepare["artifacts"] = [{"name": "findings", "kind": "value", "value": ["lint"]}]
        journal["steps"].insert(1, dict(ADDED))  # type: ignore[arg-type]  # a copy of the Step literal

    step_journal.update_journal(run.path, prepare_found_lint)
    asyncio.run(run.save())

    resumed: ProgressRun = _start(beads, tmp_path)
    upcoming: Step | None = resumed.plan.next_step()
    assert upcoming is not None
    assert upcoming["script"] == "build:fix"
    restored: Step = resumed.plan.journal["steps"][0]
    assert restored["status"] == STATUS_DONE
    assert restored["artifacts"] == [{"name": "findings", "kind": "value", "value": ["lint"]}]
    assert [step["description"] for step in resumed.plan.journal["steps"]] == ["Prepare", "Fix", "Write", "Check"]


def test_finished_plan_starts_over(tmp_path: Path) -> None:
    """A bead whose plan is finished (the owner re-opened it) starts from the first step."""
    beads: FakeBeads = FakeBeads()
    run: ProgressRun = _start(beads, tmp_path)
    for _ in ROOT_PLANS:
        _complete_next(run)
    assert run.plan.next_step() is None

    again: ProgressRun = _start(beads, tmp_path)
    assert again.progress == Progress(FLOW)
    upcoming: Step | None = again.plan.next_step()
    assert upcoming is not None
    assert upcoming["script"] == "build:prepare"


def test_progress_of_another_flow_starts_over(tmp_path: Path) -> None:
    """Progress recorded by another flow is not used."""
    beads: FakeBeads = FakeBeads()
    run: ProgressRun = _start(beads, tmp_path)
    _complete_next(run)

    other: ProgressRun = _start(beads, tmp_path, flow="story-deploy")
    assert other.progress == Progress("story-deploy")
    assert all(step["status"] != STATUS_DONE for step in other.plan.journal["steps"])


def test_a_done_key_without_its_record_runs_again(tmp_path: Path) -> None:
    """A done key whose completion record is missing, and every key after it, run again."""
    beads: FakeBeads = FakeBeads()
    run: ProgressRun = _start(beads, tmp_path)
    _complete_next(run)
    _complete_next(run)
    completion_path(tmp_path, EPIC, BEAD, f"{FLOW}/writer").unlink()

    resumed: ProgressRun = _start(beads, tmp_path)
    assert resumed.progress == Progress(FLOW, (f"{FLOW}/build:prepare",))
    upcoming: Step | None = resumed.plan.next_step()
    assert upcoming is not None
    assert upcoming["agent"] == "writer"
