"""Correct a checkpoint commit the repository's hooks rejected, while each round shrinks what they reject.

When the hooks reject a checkpoint commit (``build:commit``, ``build:refactor-snapshot`` or another
committing step), the committing step records the rejection (``commitHookRejection``: the failing hook
ids, their trimmed output and the command evidence) and acts on it (:func:`correction`):

- Every failed hook only changed the files it checked (``build_workspace.HookAutoFixedError``): the
  step commits again at once, with the hooks' edits staged and no fixer session, once per step and
  dispatch.
- The first rejection since the implementers were last handed the specification conflicts:
  ``build:hook-fix`` hands every finding to ``lint-finding-fixer``, in a findings file the step writes
  from the command evidence (``build_findings``: hook, file, line, rule, message; none trimmed), and
  the step commits again.
- A rejection after a round whose fixer reported, in its ``specConflicts``, a finding it could not
  fix because the approved specification requires the rejected code: ``build:hook-spec``
  (``build_hook_spec``) hands them to the implementers, who make the code pass the hooks and depart
  from the specification text where they must.
- A rejection after a round that left fewer distinct findings than the round before it (the line
  number left out), within ``build_rounds()`` rounds: when the fixer reported findings whose only
  fix changes tested behavior or a public contract (``behaviorChanges``), the implementation lead
  selects the specialists that own them and their code work runs before the step commits again;
  otherwise the fixer gets another round.
- Otherwise nothing is committed: the step records a ``commit-hook-rejected`` finding listing every
  remaining finding and raises :class:`TaskHeldError`, which :func:`held_handback` turns into the
  Task's ``stopped-until-changed`` handback. That handback is no failure; the driver holds the Task
  until what its ``hold`` names changes (the worktree the step uses, unless the step names more),
  and the next dispatch runs the step again.

An uncommitted hook configuration in the worktree, which makes pre-commit refuse every commit, holds
the Task at once (:func:`configuration_held`) and records a ``tooling-finding`` with its diff: no
fixer may change it.

A hook that could not run reported no finding, so no fixer works on it: the step repairs the
worktree's environment and commits again (:func:`repair`). Each failure (the hooks and their output)
is repaired once, in any dispatch; when the same hooks still cannot run with the same output after
that repair, the step records a ``tooling-finding`` naming the hooks and their output and holds the
Task until its worktree changes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import HELD_STAGE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows import build_carried, build_findings
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned, view_of
from orchestrator.flows.build_state import CONTRACTS, artifact_document, build_rounds, in_dispatch, workspace_of
from orchestrator.flows.build_state import new_step as _new
from orchestrator.flows.build_suite import SuiteResult, declared_task, run_suite
from orchestrator.flows.build_workspace import HOOK_CONFIGURATION, HookAutoFixedError, HookUnrunnableError

if TYPE_CHECKING:
    from finding_contract import FindingKind
    from step_journal_contract import Step, ValueArtifact

    from orchestrator.core.handback_contract import Hold, HoldInputs
    from orchestrator.core.journal_steps import NewStep
    from orchestrator.core.models import RunContext
    from orchestrator.flows.build_workspace import HookConfigurationError, HookFailureError

HOOK_REJECTION: Final = "commitHookRejection"
"""The artifact a committing step records for its hooks' rejection: hook ids, trimmed output, evidence."""
FIX_STAGE: Final = "build:hook-fix"
FIXER: Final = "lint-finding-fixer"
FIX_WORK: Final = "hookFixWork"
"""The fixer's accepted work, whose ``specConflicts`` name the findings the approved specification forces."""
CONFLICTS: Final = "specConflicts"
CONFLICTS_REQUEST: Final = (
    "When the only code that fixes a lint, format, type, synth or hook finding departs from the Task's approved "
    "specification (the specification documents the arguments name), leave that code as the specification "
    f"requires and report the finding in {CONFLICTS}: the finding's line of the output, exactly; the "
    "specification document's absolute path; its exact text that requires the code; and why no code that meets "
    "that text passes the rule, with the change to the text that would let it (for example a typed properties "
    "object in place of a long parameter list, as sibling constructs take)."
)
"""What every producer whose code the checks or hooks judge is asked about findings its specification forces."""
BEHAVIOR: Final = "behaviorChanges"
"""The findings the fixer reports as fixable only by a change of tested behavior or a public contract."""
FINDINGS_FILE: Final = "hook-findings.json"
"""The complete list of the hooks' findings the fixer's request names."""
SELECTION: Final = "implementationSelection"
SELECTOR: Final = "implementation-lead"
PLAN_CODE: Final = "build:plan-code"
SPEC_STAGE: Final = "build:hook-spec"
"""The step that hands the specification conflicts the checks report to the implementers (``build_hook_spec``)."""
SPEC_SCRIPTS: Final = frozenset({"build:refactor-snapshot", "build:commit"})
"""The committing steps of the Task's own code, the only ones whose rejection a specification can cause."""
REPAIR: Final = "hookRepair"
"""What a committing step ran to repair the environment of hooks that could not run, and for which report."""
INSTALL_TASK: Final = "install"
INSTALL_HOOKS: Final = "pre-commit install-hooks"
HEADLINE_REPORT_LINES: Final = 12


def held_headline(bead: str, rejection: HookFailureError) -> str:
    """Name the Task, the hooks that still fail and every finding they still report.

    Returns:
        The held Task's headline.

    """
    listed: str = build_findings.listing(rejection.findings) or rejection.report
    return (
        f"{bead} is stopped until its worktree changes: the repository's commit hooks still reject its commit "
        f"and its correction rounds no longer reduce their findings ({', '.join(rejection.hooks)}):\n{listed}"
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

    ``TaskHeldError`` always propagates from :func:`held`.

    """
    record_for_run(run, str(run.bead), kind=finding, detail=headline, evidence=tuple(cause.evidence[-1:]))
    held(run, cause, headline, changes)


def held(run: StepRun, cause: StepError, headline: str, changes: Hold | None = None) -> NoReturn:
    """Hold the Task with no failure, its finding already recorded.

    Args:
        run: The step that cannot go on.
        cause: What prevents the step, with its evidence.
        headline: The held Task's headline.
        changes: What must change; None for the step's own worktree.

    Raises:
        TaskHeldError: Always.

    """
    until: Hold = {"worktree": str(workspace_of(run).tree), "refs": []} if changes is None else changes
    raise TaskHeldError(headline, cause, until) from cause


def configuration_held(run: StepRun, blocked: HookConfigurationError) -> NoReturn:
    """Hold the Task whose worktree's uncommitted hook configuration prevents its commit, as a tooling finding.

    The finding (:func:`build_carried.record_tooling`) names the configuration file and its
    uncommitted diff, written beside the step's other evidence. ``TaskHeldError`` always
    propagates from :func:`held`.

    """
    tree: Path = workspace_of(run).tree
    diff: str = run.tools.git(
        tree,
        ["diff", "--no-ext-diff", "HEAD", "--", f":(literal){HOOK_CONFIGURATION}"],
        stage=str(run.step["script"]),
    ).stdout
    path: Path = run.context.work / "build" / str(run.step["id"]) / "hook-configuration.diff"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(diff, encoding="utf-8")
    problem: str = f"an uncommitted change prevents every product commit of this Task branch ({path})"
    build_carried.record_tooling(run, HOOK_CONFIGURATION, problem, (str(path),))
    held(run, blocked, f"{run.bead} is stopped until its worktree changes: {blocked.reason}")


def since_specification(run: StepRun) -> list[Step]:
    """List the done steps after the latest hand-over of specification conflicts to the implementers.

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


def _rounds(run: StepRun, script: str) -> list[dict[str, JsonValue]]:
    """List this committing step's correction rounds since the latest hand-over of specification conflicts.

    Returns:
        The recorded rejection of each done step of the same script whose rejection was not
        auto-fixed and planned a step that is done, oldest first.

    """
    steps: list[Step] = since_specification(run)
    done: set[str] = {step["id"] for step in steps}
    return [
        json_object(artifact["value"])
        for step in steps
        if step.get("script") == script and not done.isdisjoint(step_journal.planned_by(step))
        for artifact in step["artifacts"]
        if artifact["kind"] == "value"
        and artifact["name"] == HOOK_REJECTION
        and json_object(artifact["value"]).get("autoFixed") is not True
    ]


def _auto_fixed(run: StepRun, script: str) -> bool:
    """Tell whether a step of this script already committed again after an auto-fixed rejection in this dispatch.

    Returns:
        True when a done step of the script in this dispatch recorded an auto-fixed rejection.

    """
    return any(
        step.get("script") == script
        and in_dispatch(run, step)
        and any(
            artifact["kind"] == "value"
            and artifact["name"] == HOOK_REJECTION
            and json_object(artifact["value"]).get("autoFixed") is True
            for artifact in step["artifacts"]
        )
        for step in view_of(run).steps()
    )


def _reported(run: StepRun, script: str, field: str) -> bool:
    """Tell whether the fixer of this round reported findings in the named field of its work.

    Returns:
        True when the latest accepted fixer work names one or more entries in ``field``; for
        ``specConflicts`` only for a committing step of the Task's own code.

    """
    if (field == CONFLICTS and script not in SPEC_SCRIPTS) or latest(run, FIX_WORK) is None:
        return False
    return bool(check_type(artifact_document(run, FIX_WORK).get(field, []), list[JsonValue]))


def _keys(rejection: dict[str, JsonValue]) -> list[str]:
    """Identify the findings of a recorded rejection from its command evidence.

    Returns:
        Their keys (``build_findings.keys``); none when the evidence cannot be read.

    """
    try:
        output: str = build_findings.output_of(Path(check_type(rejection["evidence"], str)))
    except OSError, ValueError, TypeError:
        return []
    return build_findings.keys(build_findings.parse_hooks(output))


def _again(run: StepRun, script: str, description: str, *first: NewStep) -> tuple[StepGroup, ...]:
    """Plan the given steps, then this committing step again with its parameters.

    Returns:
        The one group.

    """
    return (
        StepGroup(
            (*first, _new(script, description, dict(run.params()))),
        ),
    )


def _selection(run: StepRun, script: str) -> Completion:
    """Have the implementation lead select the specialists whose code work fixes what the fixer cannot.

    Returns:
        The lead's selection and its code work, then this committing step again.

    """
    findings: JsonValue = artifact_document(run, FIX_WORK).get(BEHAVIOR, [])
    selected: Completion = reasoned(
        run,
        SELECTOR,
        OutputContract(CONTRACTS / "build-selection.schema.json", SELECTION),
        "The repository's commit hooks reject the Task's commit, and the lint finding fixer reported findings "
        f"whose only fix changes tested behavior or a public contract ({BEHAVIOR} of the accepted {FIX_WORK}: "
        f"{json.dumps(findings)}). Select the implementation specialists that own their correction, in build "
        "order: the specialist of the code each finding names (for a CDK construct, cdk-stack-author or the CDK "
        "specialist of that construct). It is never a carried tooling finding",
        followups=(_new(PLAN_CODE, "Correct what the commit hooks reject that changes behavior or a contract"),),
    )
    again: str = "Commit again after the code work on the hook findings"
    return Completion(artifacts=selected.artifacts, add=(*selected.add, *_again(run, script, again)))


def correction(run: StepRun, failure: HookFailureError) -> Completion:
    """Act on the hooks' failure of this step's commit: repair, commit again, fix, correct the specification, or hold.

    Args:
        run: The committing step.
        failure: What the repository's hooks did, naming the hooks, their output and every finding.

    Returns:
        For hooks that could not run, the repair and this step again (:func:`repair`). Otherwise the
        recorded rejection with the next round the module's docstring names, and this step again.

    """
    if isinstance(failure, HookUnrunnableError):
        return repair(run, failure)
    script: str = check_type(run.step["script"], str)
    fixed: bool = isinstance(failure, HookAutoFixedError) and not _auto_fixed(run, script)
    recorded: dict[str, JsonValue] = {
        "hooks": list(failure.hooks),
        "output": failure.report,
        "evidence": failure.evidence[-1],
        "autoFixed": fixed,
    }
    rejection: tuple[ValueArtifact, ...] = (value_artifact(HOOK_REJECTION, recorded),)
    rounds: list[dict[str, JsonValue]] = _rounds(run, script)
    if fixed:
        return Completion(artifacts=rejection, add=_again(run, script, "Commit again with the hooks' own fixes staged"))
    if not rounds:
        fix_step: NewStep = _new(FIX_STAGE, "Fix what the repository's commit hooks rejected")
        return Completion(
            artifacts=rejection,
            add=_again(run, script, "Commit again after the hook findings are fixed", fix_step),
        )
    if _reported(run, script, CONFLICTS):
        spec_step: NewStep = _new(SPEC_STAGE, "Make the code pass the hooks the specification conflicts with")
        corrected: str = "Commit again once the code passes the hooks"
        return Completion(artifacts=rejection, add=_again(run, script, corrected, spec_step))
    current: list[str] = build_findings.keys(failure.findings)
    if len(rounds) >= build_rounds() or not build_findings.shrank(_keys(rounds[-1]), current):
        hold(run, "commit-hook-rejected", failure, held_headline(str(run.bead), failure))
    if _reported(run, script, BEHAVIOR):
        selected: Completion = _selection(run, script)
        return Completion(artifacts=(*rejection, *selected.artifacts), add=selected.add)
    fix_again: NewStep = _new(FIX_STAGE, "Fix what the repository's commit hooks still reject")
    return Completion(
        artifacts=rejection,
        add=_again(run, script, "Commit again after the remaining hook findings are fixed", fix_again),
    )


def repaired_before(run: StepRun, name: str, digest: str) -> bool:
    """Tell whether any step of the Task's journal, in any dispatch, already repaired this failure.

    Args:
        run: The current step.
        name: The repair's value artifact (``hookRepair`` or ``checkRepair``).
        digest: The failure's digest.

    Returns:
        True when a step recorded that repair with that digest.

    """
    return any(
        artifact["kind"] == "value"
        and artifact["name"] == name
        and json_object(artifact["value"]).get("digest") == digest
        for step in view_of(run).steps()
        for artifact in step["artifacts"]
    )


def run_repair(run: StepRun, *, hooks: bool, tree: Path | None = None) -> list[JsonValue]:
    """Repair the worktree's environment: its Taskfile's ``install`` task, and for hooks ``pre-commit install-hooks``.

    Each command's result is recorded whether or not it succeeds; no rule and no configuration changes.

    Args:
        run: The step that repairs.
        hooks: Whether the hooks' own environments are installed too.
        tree: The worktree to repair; the Task's workspace when None. A Story's deploy fix names its own worktree.

    Returns:
        Each command's suite-shaped result.

    """
    repaired: Path = tree if tree is not None else workspace_of(run).tree
    folder: Path = run.context.work / "build" / str(run.step["id"])
    install: str | None = declared_task(repaired, INSTALL_TASK)
    commands: list[str] = [*([install] if install is not None else []), *([INSTALL_HOOKS] if hooks else [])]
    script: str = check_type(run.step["script"], str)
    return [
        run_suite(run.tools, repaired, command, folder / f"repair-{index}.json", script).document()
        for index, command in enumerate(commands)
    ]


def prepare_environment(run: StepRun, tree: Path) -> dict[str, JsonValue] | None:
    """Prepare a fresh worktree's environment with its Taskfile's ``install`` task, before any test or hook runs.

    Args:
        run: The step that created the worktree.
        tree: The worktree.

    Returns:
        The install's suite-shaped result, or None when the Taskfile declares no ``install`` task.

    Raises:
        StepError: The install task failed; the message carries its complete output.

    """
    install: str | None = declared_task(tree, INSTALL_TASK)
    if install is None:
        return None
    stage: str = check_type(run.step["script"], str)
    evidence: Path = run.context.work / "build" / str(run.step["id"]) / "install.json"
    result: SuiteResult = run_suite(run.tools, tree, install, evidence, stage)
    if result.exit_code != 0:
        output: str = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part)
        reason: str = (
            f"`{install}` failed in the Task worktree {tree} with exit {result.exit_code} "
            f"(evidence {evidence}):\n{output}"
        )
        raise StepError(stage, OTHER_CAUSE, (reason,))
    return result.document()


def repair(run: StepRun, failure: HookUnrunnableError) -> Completion:
    """Repair the environment of hooks that could not run, then commit again.

    The repair installs what the repository declares (its Taskfile's ``install`` task) and the hooks'
    own environments (``pre-commit install-hooks``), each recorded with its result whether or not it
    succeeds. It changes no rule and no configuration.

    Args:
        run: The committing step.
        failure: The hooks that could not run and their output.

    Returns:
        The recorded repair and this step again. When the same hooks still cannot run, with the same
        output, after a repair this step's script made in any dispatch, a ``tooling-finding`` names
        them and their output, and ``TaskHeldError`` propagates from :func:`held`: the Task is held
        until its worktree changes.

    """
    script: str = check_type(run.step["script"], str)
    digest: str = hashlib.sha256(json.dumps([list(failure.hooks), failure.report]).encode()).hexdigest()
    if repaired_before(run, REPAIR, digest):
        subject: str = f"commit hooks {', '.join(failure.hooks)}"
        problem: str = f"still cannot run after the repair of their environment: {failure.report}"
        build_carried.record_tooling(run, subject, problem, (failure.evidence[-1],))
        headline: str = (
            f"{run.bead} is stopped until its worktree changes: the repository's commit hooks "
            f"{', '.join(failure.hooks)} still cannot run after their environment was repaired, which their "
            f"tooling owner must correct:\n{failure.report}"
        )
        held(run, failure, headline)
    repaired: dict[str, JsonValue] = {
        "digest": digest,
        "hooks": list(failure.hooks),
        "output": failure.report,
        "evidence": failure.evidence[-1],
        "commands": run_repair(run, hooks=True),
    }
    again: str = "Commit again after the hooks' environment is repaired"
    return Completion(
        artifacts=(value_artifact(REPAIR, repaired),),
        add=(StepGroup((_new(script, again, dict(run.params())),)),),
    )


def fix_request(findings: Path, source: str, evidence: str) -> str:
    """State what the lint finding fixer is asked to do with a complete findings file.

    Args:
        findings: The findings file (``build_findings.write``).
        source: What reported them, for example "The repository's commit hooks rejected the Task's commit".
        evidence: The command evidence they were read from.

    Returns:
        The request, which also asks for ``specConflicts`` and ``behaviorChanges``.

    """
    return (
        f"{source}. Fix every finding in {findings} (each one's hook or check, file, line, rule and message; the "
        f"command evidence is {evidence}) with the smallest change that satisfies its rule while keeping the "
        "tested behavior and the approved specification's public contract; a type, complexity or argument-count "
        "rule may need a structural change inside the code, which you make. Keep the suite green. A finding in a "
        "test file is fixed like any other: change its types or style, never what the test asserts. Never "
        "suppress, ignore or reconfigure a rule, and never ask for a change to a rule or to the checks' "
        f"configuration. Report each finding you cannot fix with its reason in evidence. {CONFLICTS_REQUEST} "
        "When every fix of a finding changes tested behavior or a public contract the "
        f"specification leaves to the implementation, leave it and report it in {BEHAVIOR} with the reason; the "
        "implementation specialists make that change. Do not commit"
    )


def fix(run: StepRun) -> Completion:
    """Start the lint finding fixer on every finding of the latest hook rejection.

    The step writes the complete findings file from the rejection's command evidence
    (``build_findings.parse_hooks``), so the request names every finding, none trimmed.

    Returns:
        The fixer's session.

    """
    rejection: dict[str, JsonValue] = json_object(latest(run, HOOK_REJECTION))
    evidence: str = check_type(rejection["evidence"], str)
    path: Path = run.context.work / "build" / str(run.step["id"]) / FINDINGS_FILE
    build_findings.write(path, build_findings.parse_hooks(build_findings.output_of(Path(evidence))), evidence)
    return reasoned(
        run,
        FIXER,
        OutputContract(CONTRACTS / "build-implementation.schema.json", FIX_WORK),
        fix_request(path, "The repository's commit hooks rejected the Task's commit", evidence),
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
