"""Correct a checkpoint commit the repository's hooks rejected, once, then hold the Task or correct its specification.

When the hooks reject a checkpoint commit (``build:commit`` or ``build:refactor-snapshot``), the
committing step records the rejection (``commitHookRejection``: the failing hook ids, their trimmed
output and the command evidence), ``build:hook-fix`` hands those findings to ``lint-finding-fixer``,
and the step commits again. That is the one correction round the step gets in the Task's journal; a
rejection no fixer worked on is no round, and a round before the Task waited for a correction of
its specification (below) no longer counts.

When the hooks reject the step's commit again and the fixer reported, in its ``specConflicts``, a
remaining finding it could not fix because the approved specification requires the rejected code,
the step records the rejection again and plans ``build:hook-spec`` (``build_hook_spec``), which
records the specification text for the elaboration lane to correct, and the Task waits for it.
Otherwise nothing is committed: the step records a ``commit-hook-rejected`` finding naming the
remaining hook findings and raises :class:`TaskHeldError`, which :func:`held_handback` turns into
the Task's ``stopped-until-changed`` handback. An uncommitted hook configuration in the worktree,
which makes pre-commit refuse every commit, holds the Task the same way at once
(:func:`configuration_held`): no fixer may change it. That handback is no failure; the driver holds
the Task until what its ``hold`` names changes (the worktree the step uses, unless the step names
more), and the next dispatch runs the step again.

A hook that could not run reported no finding, so no fixer works on it and the Task is not held:
the step repairs the worktree's environment and commits again (:func:`repair`). When the same hooks
still cannot run after a repair in the same dispatch, the step fails, and the item is backed off
and dispatched again, which repairs and retries again.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final, NoReturn

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import HELD_STAGE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned, view_of
from orchestrator.flows.build_state import CONTRACTS, artifact_document, in_dispatch, workspace_of
from orchestrator.flows.build_state import new_step as _new
from orchestrator.flows.build_suite import declared_task, run_suite
from orchestrator.flows.build_workspace import HookUnrunnableError

if TYPE_CHECKING:
    from pathlib import Path

    from finding_contract import FindingKind
    from step_journal_contract import Step

    from orchestrator.core.handback_contract import Hold, HoldInputs
    from orchestrator.core.models import RunContext
    from orchestrator.flows.build_workspace import HookConfigurationError, HookFailureError

HOOK_REJECTION: Final = "commitHookRejection"
"""The artifact a committing step records for its hooks' rejection: hook ids, trimmed output, evidence."""
FIX_STAGE: Final = "build:hook-fix"
FIXER: Final = "lint-finding-fixer"
FIX_WORK: Final = "hookFixWork"
"""The fixer's accepted work, whose ``specConflicts`` name the findings the approved specification forces."""
CONFLICTS: Final = "specConflicts"
SPEC_STAGE: Final = "build:hook-spec"
"""The step that records the specification text the hooks reject for the elaboration lane (``build_hook_spec``)."""
SPEC_SCRIPTS: Final = frozenset({"build:refactor-snapshot", "build:commit"})
"""The committing steps of the Task's own code, the only ones whose rejection a specification can cause."""
REPAIR: Final = "hookRepair"
"""What a committing step ran to repair the environment of hooks that could not run, and for which report."""
INSTALL_TASK: Final = "install"
INSTALL_HOOKS: Final = "pre-commit install-hooks"
HEADLINE_REPORT_LINES: Final = 12


def held_headline(bead: str, rejection: HookFailureError) -> str:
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


def _since_specification(run: StepRun) -> list[Step]:
    """List the done steps after the latest correction wait a rejection's specification caused.

    Returns:
        The journal's done steps in walk order, after the latest done step a ``build:hook-spec``
        step planned; all of them when there is none.

    """
    done: list[Step] = [step for step in step_journal.steps_in_order(run.journal()) if step["status"] == "done"]
    planned: set[str] = {
        planned for step in done if step.get("script") == SPEC_STAGE for planned in step_journal.planned_by(step)
    }
    waits: list[int] = [index for index, step in enumerate(done) if step["id"] in planned]
    return done[waits[-1] + 1 :] if waits else done


def _corrected(run: StepRun, script: str) -> bool:
    """Tell whether this committing step already had its correction round, in any dispatch.

    Returns:
        True when, since the latest correction wait a rejection's specification caused, a step of the
        same script recorded a hook rejection and the fixer's step it planned is done.

    """
    steps: list[Step] = _since_specification(run)
    fixed: set[str] = {step["id"] for step in steps if step.get("script") == FIX_STAGE}
    return any(
        step.get("script") == script
        and any(artifact["name"] == HOOK_REJECTION for artifact in step["artifacts"])
        and not fixed.isdisjoint(step_journal.planned_by(step))
        for step in steps
    )


def _specified(run: StepRun, script: str) -> bool:
    """Tell whether the fixer of this round reported a finding the approved specification forces.

    Returns:
        True for a committing step of the Task's own code whose latest accepted fixer work names
        one or more ``specConflicts``.

    """
    if script not in SPEC_SCRIPTS or latest(run, FIX_WORK) is None:
        return False
    return bool(check_type(artifact_document(run, FIX_WORK).get(CONFLICTS, []), list[JsonValue]))


def correction(run: StepRun, failure: HookFailureError) -> Completion:
    """Act on the hooks' failure of this step's commit: repair, fix once, correct the specification, or hold.

    Args:
        run: The committing step.
        failure: What the repository's hooks did, naming the hooks and their output.

    Returns:
        For hooks that could not run, the repair and this step again (:func:`repair`). For a
        rejection, the recorded rejection, the fixer's step and this step again. When this step's
        commit already had its correction round and its fixer reported a finding the approved
        specification forces, the recorded rejection, ``build:hook-spec`` and this step again.
        Otherwise nothing is committed and the Task is held with the remaining findings (:func:`hold`).

    """
    if isinstance(failure, HookUnrunnableError):
        return repair(run, failure)
    script: str = check_type(run.step["script"], str)
    recorded: dict[str, JsonValue] = {
        "hooks": list(failure.hooks),
        "output": failure.report,
        "evidence": failure.evidence[-1],
    }
    if not _corrected(run, script):
        first: str = "Fix what the repository's commit hooks rejected"
        steps = (
            _new(FIX_STAGE, first),
            _new(script, "Commit again after the hook findings are fixed", dict(run.params())),
        )
    elif _specified(run, script):
        corrected: str = "Commit again once the specification the hooks reject is corrected"
        steps = (
            _new(SPEC_STAGE, "Record the specification the hooks reject"),
            _new(script, corrected, dict(run.params())),
        )
    else:
        hold(run, "commit-hook-rejected", failure, held_headline(str(run.bead), failure))
    return Completion(artifacts=(value_artifact(HOOK_REJECTION, recorded),), add=(StepGroup(steps),))


def repair(run: StepRun, failure: HookUnrunnableError) -> Completion:
    """Repair the environment of hooks that could not run, then commit again.

    The repair installs what the repository declares (its Taskfile's ``install`` task) and the hooks'
    own environments (``pre-commit install-hooks``), each recorded with its result whether or not it
    succeeds. It changes no rule and no configuration.

    Args:
        run: The committing step.
        failure: The hooks that could not run and their output.

    Returns:
        The recorded repair and this step again.

    Raises:
        HookUnrunnableError: The same hooks still could not run, with the same output, after a repair
            this step's script made in this dispatch; the item is backed off and dispatched again.

    """
    script: str = check_type(run.step["script"], str)
    digest: str = hashlib.sha256(json.dumps([list(failure.hooks), failure.report]).encode()).hexdigest()
    repeated: bool = any(
        step.get("script") == script
        and in_dispatch(run, step)
        and any(
            artifact["kind"] == "value"
            and artifact["name"] == REPAIR
            and json_object(artifact["value"]).get("digest") == digest
            for artifact in step["artifacts"]
        )
        for step in view_of(run).steps()
    )
    if repeated:
        raise HookUnrunnableError(failure.hooks, failure.report, failure.evidence[-1])
    tree: Path = workspace_of(run).tree
    folder: Path = run.context.work / "build" / str(run.step["id"])
    install: str | None = declared_task(tree, INSTALL_TASK)
    commands: list[str] = [*([install] if install is not None else []), INSTALL_HOOKS]
    ran: list[JsonValue] = [
        run_suite(run.tools, tree, command, folder / f"hook-repair-{index}.json", script).document()
        for index, command in enumerate(commands)
    ]
    repaired: dict[str, JsonValue] = {
        "digest": digest,
        "hooks": list(failure.hooks),
        "output": failure.report,
        "evidence": failure.evidence[-1],
        "commands": ran,
    }
    again: str = "Commit again after the hooks' environment is repaired"
    return Completion(
        artifacts=(value_artifact(REPAIR, repaired),),
        add=(StepGroup((_new(script, again, dict(run.params())),)),),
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
        "style, never what the test asserts. Never suppress, ignore or reconfigure a rule, and never ask "
        "for a change to a rule or to the checks' configuration. Report each finding you cannot fix with "
        f"its reason in evidence. When the only code that fixes a finding departs from the Task's approved "
        f"specification (the specification documents the arguments name), leave that code as the "
        f"specification requires and report the finding in {CONFLICTS}: the finding's line of the "
        "output, exactly; the specification document's absolute path; its exact text that requires the "
        "code; and why no code that meets that text passes the rule, with the change to the text that "
        "would let it (for example a typed properties object in place of a long parameter list, as "
        "sibling constructs take). Do not commit",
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
