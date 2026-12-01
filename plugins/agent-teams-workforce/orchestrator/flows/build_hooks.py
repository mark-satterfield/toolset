"""Correct a checkpoint commit the repository's hooks rejected, once, then hold the Task.

When the hooks reject a checkpoint commit (``build:commit`` or ``build:refactor-snapshot``), the
committing step records the rejection (``commitHookRejection``: the failing hook ids, their trimmed
output and the command evidence), ``build:hook-fix`` hands those findings to ``lint-finding-fixer``,
and the step commits again. That is the one correction round the step gets in the Task's journal; a
rejection no fixer worked on is no round.

When the hooks reject the step's commit again, nothing is committed. Missing work the fixer reported
is diagnosed before the Task is held (``build_prerequisites``). The step records a
``commit-hook-rejected`` finding naming the remaining hook findings and raises
:class:`TaskHeldError`, which :func:`held_handback` turns into the Task's
``stopped-until-changed`` handback. An uncommitted hook configuration in the worktree, which makes
pre-commit refuse every commit, holds the Task the same way at once (:func:`configuration_held`):
no fixer may change it. That handback is no failure; the driver holds the Task until
what its ``hold`` names changes (the worktree the step uses, unless the step names more), and the
next dispatch runs the step again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NoReturn

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import HELD_STAGE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows.build_sessions import OutputContract, reasoned, view_of
from orchestrator.flows.build_state import CONTRACTS, workspace_of
from orchestrator.flows.build_state import new_step as _new

if TYPE_CHECKING:
    from pathlib import Path

    from finding_contract import FindingKind

    from orchestrator.core.handback_contract import Hold, HoldInputs
    from orchestrator.core.models import RunContext
    from orchestrator.flows.build_workspace import HookConfigurationError, HookRejectionError

HOOK_REJECTION: Final = "commitHookRejection"
"""The artifact a committing step records for its hooks' rejection: hook ids, trimmed output, evidence."""
FIX_STAGE: Final = "build:hook-fix"
FIXER: Final = "lint-finding-fixer"
HEADLINE_REPORT_LINES: Final = 12


def _held_headline(bead: str, rejection: HookRejectionError) -> str:
    """Name the Task, the hooks that still fail and the first lines of their output.

    Returns:
        The held Task's headline.

    """
    report: str = "\n".join(rejection.report.splitlines()[:HEADLINE_REPORT_LINES])
    return (
        f"{bead} is stopped until its worktree changes: the repository's commit hooks still "
        f"reject its commit after one correction round ({', '.join(rejection.hooks)}):\n{report}"
    )


class TaskHeldError(StepError):
    """The Task cannot go on until its worktree, a ref its hold names, or one of its hold inputs changes."""

    def __init__(self, headline: str, cause: StepError, hold: Hold, inputs: HoldInputs | None = None) -> None:
        """Attach the held Task's headline, what must change, and the last evidence of what prevents the step."""
        self.headline: str = headline
        self.hold: Hold = hold
        self.inputs: HoldInputs | None = inputs
        super().__init__(cause.stage, OTHER_CAUSE, (headline, *cause.evidence[-1:]))


def hold(run: StepRun, finding: FindingKind, cause: StepError, headline: str, changes: Hold | None = None) -> NoReturn:
    """Record why a Task cannot go on as a finding, and hold the Task with no failure.

    Args:
        run: The step that cannot go on.
        finding: The kind of finding.
        cause: What prevents the step, with its evidence.
        headline: The held Task's headline.
        changes: What must change; None for the step's own worktree.

    Raises:
        TaskHeldError: Always.

    """
    record_for_run(run, str(run.bead), kind=finding, detail=headline, evidence=tuple(cause.evidence[-1:]))
    until: Hold = {"worktree": str(workspace_of(run).tree), "refs": []} if changes is None else changes
    raise TaskHeldError(headline, cause, until) from cause


def configuration_held(run: StepRun, blocked: HookConfigurationError) -> NoReturn:
    """Hold the Task whose worktree's uncommitted hook configuration prevents its commit (:func:`hold`)."""
    headline: str = f"{run.bead} is stopped until its worktree changes: {blocked.reason}"
    hold(run, "commit-hook-rejected", blocked, headline)


def corrected(run: StepRun) -> bool:
    """Tell whether this committing step already had its correction round, in any dispatch.

    Args:
        run: The committing step.

    Returns:
        True when an accepted step of the same script recorded a hook rejection and the fixer's step
        it planned is done.

    """
    script: str = check_type(run.step["script"], str)
    fixed: set[str] = {
        step["id"]
        for step in step_journal.steps_in_order(run.journal())
        if step.get("script") == FIX_STAGE and step["status"] == "done"
    }
    return any(
        step.get("script") == script
        and any(artifact["name"] == HOOK_REJECTION for artifact in step["artifacts"])
        and not fixed.isdisjoint(step_journal.planned_by(step))
        for step in view_of(run).steps()
    )


def correction(run: StepRun, rejection: HookRejectionError) -> Completion:
    """Hand a hook rejection of this step's commit to the lint finding fixer once, then commit again.

    Args:
        run: The committing step.
        rejection: The repository's hooks' rejection, naming the failing hooks and their output.

    Returns:
        The recorded rejection, the fixer's step and this step again. When this step's commit already
        had its correction round, nothing is committed and the Task is held with the remaining
        findings (:func:`hold`).

    """
    script: str = check_type(run.step["script"], str)
    if corrected(run):
        hold(run, "commit-hook-rejected", rejection, _held_headline(str(run.bead), rejection))
    recorded: dict[str, JsonValue] = {
        "hooks": list(rejection.hooks),
        "output": rejection.report,
        "evidence": rejection.evidence[-1],
    }
    return Completion(
        artifacts=(value_artifact(HOOK_REJECTION, recorded),),
        add=(
            StepGroup((
                _new(FIX_STAGE, "Fix what the repository's commit hooks rejected"),
                _new(script, "Commit again after the hook findings are fixed", dict(run.params())),
            )),
        ),
    )


def fix(run: StepRun) -> Completion:
    """Start the lint finding fixer on the latest hook rejection.

    Returns:
        The fixer's session.

    """
    return reasoned(
        run,
        FIXER,
        OutputContract(CONTRACTS / "build-implementation.schema.json", "hookFixWork"),
        f"The repository's commit hooks rejected the Task's commit. Fix every finding in the accepted "
        f"{HOOK_REJECTION} (its hooks, their output and the command evidence) with the smallest change, "
        "keeping the suite green. A finding in a test file is fixed like any other: change its types or "
        "style, never what the test asserts. Never suppress, ignore or reconfigure a rule; report each "
        "finding you cannot fix with its reason. Do not commit",
    )


def held_handback(context: RunContext, journal: Path, held: TaskHeldError) -> dict[str, JsonValue]:
    """State that the Task is held until what its hold names changes, with no failure.

    Returns:
        The ``stopped-until-changed`` handback.

    """
    return {
        "ok": False,
        "stage": HELD_STAGE,
        "beadId": context.bead,
        "headline": held.headline,
        "detailPath": str(journal),
        "sessions": json_object({"sessions": context.sessions})["sessions"],
        "lifecycleDone": False,
        "hold": json_object(held.hold),
        **({} if held.inputs is None else {"holdInputs": json_object(held.inputs)}),
    }
