"""Build a Task through Python journal steps, direct commands and bounded reasoning sessions."""

from __future__ import annotations

import hashlib
import json
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Final, NoReturn

from gitutils import is_doc

# step_journal installs the canonical generated contract's import path.
from step_journal_contract import BEAD_TYPE_TASK, PIPELINE_BUILD, BeadId, Journal, Step, StepPlan, ValueArtifact
from typeguard import check_type

from orchestrator.core import pipeline_steps, step_journal
from orchestrator.core.agents import AgentRunner
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_run import JournalRunner, require_handled
from orchestrator.core.journal_steps import (
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    directory_artifact,
    file_artifact,
    value_artifact,
)
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tools import Tools
from orchestrator.flows import (
    build_carried,
    build_checks,
    build_correction_wait,
    build_corrections,
    build_coverage,
    build_delivery,
    build_findings,
    build_follow,
    build_gate,
    build_hook_spec,
    build_hooks,
    build_integrate,
    build_integration,
    build_lint_fix,
    build_packages,
    build_policy,
    build_prerequisite_round,
    build_prerequisites,
    build_release,
    build_reported,
    build_repository_setup,
    build_tree,
    build_waits,
    release_proof,
    release_publish,
)
from orchestrator.flows.build_reviews import (
    attach_reviews,
    audit_reviewed,
    correct_documents,
    task_sources,
)
from orchestrator.flows.build_sessions import (
    OutputContract,
    accepted_steps,
    attach,
    latest,
    latest_suite,
    reasoned,
    view_of,
)
from orchestrator.flows.build_state import (
    BUILD_TEST_WRITERS,
    CONTRACTS,
    DEPLOYMENT_TEST_WRITER,
    PLUGIN,
    SYSTEM_TEST_WRITERS,
    TEST_LEAD,
    TEST_SELECTION,
    UNIT_TEST_WRITER,
    build_rounds,
    in_dispatch,
)
from orchestrator.flows.build_state import (
    argument_object as _object,
)
from orchestrator.flows.build_state import (
    artifact_document as _document,
)
from orchestrator.flows.build_state import (
    count_in_dispatch as _count,
)
from orchestrator.flows.build_state import (
    new_step as _new,
)
from orchestrator.flows.build_state import (
    workspace_of as _workspace,
)
from orchestrator.flows.build_suite import declared_command, declared_task, failure_ids, noted_suite, run_suite
from orchestrator.flows.build_workspace import (
    HookConfigurationError,
    HookFailureError,
    Workspace,
    checkpoint,
    git_operation,
    provision,
)

if TYPE_CHECKING:
    from orchestrator.core.handback_contract import PackageRelease
    from orchestrator.core.journal_views import AcceptedArtifact, AcceptedView

TEST_STRATEGY: Final = "testStrategy"
SYSTEM_TEST_COMMAND: Final = f"task {build_delivery.TEST}"
"""The suite command of the system test repository, which it runs once its Taskfile declares ``test``."""
NO_TEST_TASK: Final = "no test task yet"
"""What a suite step of the system test repository records, and passes with, while it declares no ``test`` task."""
STRATEGY_DECIDER: Final = "test-strategy-decider"
REVIEWER: Final = "code-correctness-reviewer"
CODE_REVIEW_TREE: Final = "codeReviewTree"
FINAL_REVIEW_TREE: Final = "finalReviewTree"
CARRY_REASON: Final = "its correction belongs to the contract or the tooling, or its correction allowance is spent"
TESTS_UNOWNED: Final = "testCorrectionUnowned"
"""The content tree and governing sources on which the test lead selected no specialist for test findings."""
REVIEW_DOCUMENTS: Final = "reviewDocumentationCorrection"
"""The code review whose documentation-owned findings were handed to the documentation writers."""
EMPTY_SELECTION: Final = "emptySelectionReselected"
"""The failing suite an empty implementer selection left uncorrected, handed to the implementation lead."""
GREEN_REVIEWED: Final = "build:green-reviewed"
SUITE_REVIEWED: Final = "build:suite-reviewed"
OWNED_ROUTES: Final = ("test-repair", "implementation")
"""The suite judgment routes whose failures this Task's own specialists correct, test repair first."""
WAITING_ROUTES: Final = frozenset({"environment", "upstream"})
CORRECTION_PARAM: Final = "correction"
"""The parameter of a test plan and its test writers that names the judgment whose test defects they repair."""
SUITE_REVIEW: Final = "suiteReview"
LINT_FINDINGS: Final = "lintFindings"
"""The parameter of a test writer handed back the lint findings of the test files it wrote."""
LINT_EVIDENCE: Final = "lintEvidence"
LINT_RETRIED: Final = "lintRetried"
"""The parameter of ``build:tests-authored`` after the test writer's lint hand-back: the check is not repeated."""
FAILED_CHECK: Final = "failedCheck"
"""The parameter of a code plan and its implementers that names the failing deterministic check they correct."""
IMPLEMENTATION_CONFLICTS: Final = "implementationConflicts"
"""The ``specConflicts`` the implementers and the refactoring reported, gathered for ``build:hook-spec``."""
REVIEW_OPEN: Final = "codeReviewOpen"
"""How many required findings a code review left for this Task's specialists; re-review rounds go on while it
shrinks."""
NO_PROGRESS: Final = "rounds-without-progress"
TESTS_STANDARD: Final = (
    "Each acceptance criterion and definition-of-done item the Task cites has at least one test that asserts it. "
    "Every test file you write passes the repository's `task lint`, including its strict type check."
)
BUILD_TESTS: Final = (
    "A build writes only two kinds of test: unit tests that live in this repository, test only its own code and mock "
    "everything outside it (AWS resources, other services, APIs and databases), and deployment validation tests, "
    "with no mocks, which the deploy lane runs through the repository's `test:deployment` task after each deployment "
    "and the build never runs. No test of this build needs a deployed resource, another repository or a running "
    "environment."
)
WRITER_CHOICE: Final = (
    f"Choose only among {', '.join(sorted(BUILD_TEST_WRITERS))}: the unit test writers, and {DEPLOYMENT_TEST_WRITER} "
    "for the deployment validation tests the Task's specification or the Story's design defines."
)
"""The test writers a build's test selection may name."""
SYSTEM_BUILD_TESTS: Final = (
    "This Task's repository is the system test repository. Its build writes the system integration and functional "
    "tests its Story's contracts and criteria documents define, each naming the item it checks, and checks only that "
    "every test loads and is collected: the repository's `test` task collects them and runs none. The build never "
    "runs them against an environment; they run after the Stories the Task names under runsAfterStories are deployed "
    "and pass their deployment validation."
)
SYSTEM_WRITER_CHOICE: Final = f"Choose only among {', '.join(sorted(SYSTEM_TEST_WRITERS))}."
"""The test writers a system test repository's build may name."""
COVERAGE_CORRECTION: Final = "coverage"
"""The ``correction`` of a test plan whose writers bring the repository's unit-test coverage to the required level."""
COVERAGE_EVIDENCE: Final = "coverageEvidence"
"""The parameter naming the failing coverage check's findings and evidence, for a coverage correction."""
REREVIEW: Final = (
    "Re-review only the artifacts changed since your previous review against its unresolved findings; findings "
    "carried or owned by contract or tooling are not raised again. Assign every non-note finding an owner: "
    "implementation, tests, documentation, tooling, or contract"
)
IN_REPOSITORY: Final = (
    "The build's tests are unit tests that need nothing outside the repository, everything outside it mocked: a "
    "test that fails because it needs a deployed resource, another repository or a running environment is a test "
    "defect, routed test-repair"
)
"""The rule the suite judge applies to a test that reaches outside the repository."""
SUITE_JUDGMENT: Final = (
    "Judge whether the failing suite needs test repair, product correction, upstream readiness or environment "
    f"recovery. {IN_REPOSITORY}"
)


def _again(run: StepRun) -> NewStep:
    """Plan this step again, with its parameters, after the integration a safe point needs.

    Returns:
        The step.

    """
    return _new(run.step["script"], "Continue with the work this Task depends on", dict(run.params()))


def _suite(run: StepRun, name: str, *, fresh: bool = False) -> dict[str, JsonValue]:
    """Run the declared suite directly and retain its full output, or reuse identical accepted evidence.

    A passing accepted result stands for this run only when the accepted execution policy marks the
    suite reusable and its evidence key equals this run's; otherwise the suite runs and its result
    records the key and why it was not reused.

    Returns:
        The suite artifact.

    """
    command: str = check_type(latest(run, "suiteCommand"), str)
    key: dict[str, JsonValue] = build_policy.evidence_key(run, command)
    reused, why = build_policy.reusable_suite(run, key, fresh=fresh)
    if reused is not None:
        return reused
    evidence: Path = run.context.work / "build" / str(run.step["id"]) / f"{name}.json"
    document: dict[str, JsonValue] = _ran(run, command, evidence, run.step["script"])
    return {**document, "evidenceKey": key, "reuseRefused": why}


def _ran(run: StepRun, command: str, evidence: Path, stage: str) -> dict[str, JsonValue]:
    """Run the suite command, or record that the system test repository declares no ``test`` task yet.

    Returns:
        The suite's result document; a passing one whose output is :data:`NO_TEST_TASK` when the system
        test repository has no Taskfile or no ``test`` task.

    """
    tree: Path = _workspace(run).tree
    if command == SYSTEM_TEST_COMMAND and _system_tests(run) and declared_task(tree, build_delivery.TEST) is None:
        return noted_suite(command, evidence, f"{NO_TEST_TASK}: {tree} declares no `test` task").document()
    return run_suite(run.tools, tree, command, evidence, stage).document()


def _suite_artifacts(name: str, suite: dict[str, JsonValue], stage: str) -> tuple[ValueArtifact, ...]:
    """Record a suite result with whether it ran or reused accepted evidence.

    Returns:
        The suite artifact and its stage decision.

    """
    return (value_artifact(name, suite), build_policy.suite_decision(suite, stage))


def _verified(
    run: StepRun,
    suite: dict[str, JsonValue],
    stage: str,
) -> tuple[dict[str, JsonValue], build_checks.Checks | None]:
    """Run the deterministic checks on a passing suite's tree; a failing check stands in for the suite.

    Returns:
        The suite, or the failing check's suite-shaped result in its place, and the checks that ran
        (None when the suite itself fails and no check ran).

    """
    if suite.get("exitCode") != 0:
        return suite, None
    checks: build_checks.Checks = build_checks.run_checks(run, stage)
    return (suite if checks.failure is None else checks.failure), checks


def _checked(checks: build_checks.Checks | None) -> tuple[ValueArtifact, ...]:
    """Record the deterministic checks that passed, when they ran.

    Returns:
        The checks record, or nothing.

    """
    return checks.artifacts() if checks is not None else ()


def _spend(stage: str, suite: dict[str, JsonValue]) -> NoReturn:
    """Fail a step whose correction rounds are spent, in words that stay the same while the failure does.

    Raises:
        StepError: Always: ``correction rounds spent; <failing tests or findings>: <sorted ids>`` and
            the suite's evidence path, never an agent's wording.

    """
    label, ids = failure_ids(suite)
    raise StepError(
        stage,
        OTHER_CAUSE,
        (f"correction rounds spent; {label}: {', '.join(ids) or 'none named'}", str(suite.get("evidence"))),
    )


def _owned_route(review: dict[str, JsonValue]) -> str:
    """Read the route a suite judgment sends its failures down, the Task's own failures first.

    Returns:
        The judgment's route; for an upstream or environment judgment whose ``groups`` also name
        failures this Task owns, the owned route (test repair before implementation), so an upstream
        or environment group is diagnosed only once the owned groups pass.

    """
    route: str = check_type(review["route"], str)
    groups: list[JsonValue] = check_type(review.get("groups", []), list[JsonValue])
    owned: set[JsonValue] = {json_object(group).get("route") for group in groups}
    first: str | None = next((name for name in OWNED_ROUTES if name in owned), None)
    return first if route in WAITING_ROUTES and first is not None else route


def _diagnosed(run: StepRun, again: str) -> Completion:
    """Diagnose a failure that waits for producers or the environment, while this dispatch has diagnoses left.

    ``StepError`` propagates from :func:`_spend` when this dispatch already made as many diagnoses
    as its correction rounds allow.

    Returns:
        The diagnosis (``build_prerequisites.diagnose``).

    """
    if _count(run, "build:prerequisites-diagnosed") >= build_rounds():
        _spend(again, latest_suite(run))
    return build_prerequisites.diagnose(run, again)


def _reported_conflicts(run: StepRun) -> list[JsonValue]:
    """Gather the ``specConflicts`` the implementers and the refactoring reported since the latest specification wait.

    Returns:
        Every conflict of each accepted ``codeWork`` and ``refactorWork`` since then.

    """
    documents: list[dict[str, JsonValue]] = [
        json_object(json.loads(Path(str(artifact["path"])).read_text(encoding="utf-8")))
        for step in build_hooks.since_specification(run)
        for artifact in step["artifacts"]
        if artifact["kind"] == "file" and artifact["name"] in {build_reported.CODE_WORK, build_reported.REFACTOR_WORK}
    ]
    return [
        item for document in documents for item in check_type(document.get(build_hooks.CONFLICTS, []), list[JsonValue])
    ]


def _spec_conflicts(run: StepRun, suite: dict[str, JsonValue], authority: str) -> Completion | None:
    """Record the specification text a failing check rejects, when its producers reported it, before any commit.

    Args:
        run: The step that ran the failing check.
        suite: The failing check's suite-shaped result.
        authority: The value artifact the step records it as (``greenRun`` or ``redRun``).

    Returns:
        The gathered conflicts whose finding the check's output reports, and ``build:hook-spec``, after
        which the Task waits at ``build:correction-ready`` and resumes at its green judgment; None
        when no reported conflict names a finding of this output.

    """
    output: str = build_findings.output_of(Path(check_type(suite["evidence"], str)))
    conflicts: list[JsonValue] = [
        item for item in _reported_conflicts(run) if str(json_object(item).get("finding")) in output
    ]
    if not conflicts:
        return None
    path: Path = run.context.work / "build" / str(run.step["id"]) / "spec-conflicts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {build_hooks.CONFLICTS: conflicts})
    spec: NewStep = build_hook_spec.planned(
        IMPLEMENTATION_CONFLICTS,
        authority,
        "Record the specification the checks reject",
        GREEN_REVIEWED,
    )
    return Completion(artifacts=(file_artifact(IMPLEMENTATION_CONFLICTS, path),), add=(StepGroup((spec,)),))


def _check_routed(run: StepRun, suite: dict[str, JsonValue], check_again: str, authority: str) -> Completion | None:
    """Route a check failing on a passing suite without asking the suite judge, where no judgment is needed.

    Findings the implementers or the refactoring reported as forced by the specification go to
    ``build:hook-spec`` (:func:`_spec_conflicts`); a failing lint or hooks check goes to the lint
    finding fixer's rounds (``build_lint_fix.route``); coverage below the gate goes to the unit test
    writer (:func:`_coverage_routed`); a synth or template check that ran and failed goes to the CDK
    implementer (:func:`_assembly_routed`).

    Args:
        run: The step that ran the check.
        suite: The failing check's suite-shaped result.
        check_again: The step that runs the suite and checks again after a lint round.
        authority: The value artifact the step records the result as.

    Returns:
        The routed round; None for any other failing check, which the suite judge routes.

    """
    conflicts: Completion | None = _spec_conflicts(run, suite, authority)
    if conflicts is not None:
        return conflicts
    if suite.get("check") in build_checks.LINT_KINDS:
        return build_lint_fix.route(run, suite, check_again, GREEN_REVIEWED)
    coverage: Completion | None = _coverage_routed(run, suite, check_again)
    return coverage if coverage is not None else _assembly_routed(run, suite)


def _coverage_rounds(run: StepRun) -> int:
    """Count the coverage corrections this dispatch made.

    Returns:
        The test writer steps that finished this dispatch with the coverage correction.

    """
    return sum(
        step.get("script") == "build:red-write"
        and in_dispatch(run, step)
        and json_object(step.get("params") or {}).get(CORRECTION_PARAM) == COVERAGE_CORRECTION
        for step in step_journal.steps_in_order(run.journal())
    )


def _coverage_routed(run: StepRun, suite: dict[str, JsonValue], check_again: str) -> Completion | None:
    """Send coverage below the gate straight to the unit test writer, then run the suite and checks again.

    Coverage is the Task's own work whoever wrote the uncovered code: never upstream, never the
    environment. ``StepError`` propagates from :func:`_spend` when this dispatch's correction rounds
    are spent.

    Returns:
        The unit test writer's coverage correction with the gate's findings and evidence, then
        ``check_again``; None for any other check, and for a coverage task that failed or wrote no
        readable report (an exit status other than 1), which the suite judge routes.

    """
    if suite.get("check") != build_coverage.COVERAGE_CHECK or suite.get("exitCode") != build_coverage.BELOW_EXIT:
        return None
    if _coverage_rounds(run) >= build_rounds():
        _spend(check_type(run.step["script"], str), suite)
    evidence: dict[str, JsonValue] = {"findings": suite["findings"], "evidence": suite["evidence"]}
    params: dict[str, JsonValue] = {
        "testAgent": UNIT_TEST_WRITER,
        CORRECTION_PARAM: COVERAGE_CORRECTION,
        COVERAGE_EVIDENCE: evidence,
    }
    return Completion(
        add=(
            StepGroup((
                _new("build:red-write", "Raise the repository's unit-test coverage to the gate", params),
                _new(check_again, "Run the whole suite and checks after the coverage correction"),
            )),
        ),
    )


def _assembly_routed(run: StepRun, suite: dict[str, JsonValue]) -> Completion | None:
    """Send a synth or template check that ran and failed straight to the CDK implementer.

    The deploy fails on it whoever wrote the failing code, so it is the Task's own work: never
    upstream, never the environment and never a correction record. ``StepError`` propagates from
    :func:`_spend` when this dispatch's correction rounds are spent.

    Returns:
        The implementation lead's selection (:func:`_check_selection`); None for any other check, and
        for one whose checker could not run (an exit status other than 1), which the suite judge routes.

    """
    if suite.get("check") not in build_checks.ASSEMBLY_KINDS:
        return None
    output: str = build_findings.output_of(Path(check_type(suite["evidence"], str)))
    status: int = build_findings.exit_status(check_type(suite["exitCode"], int), output)
    if status != build_findings.FINDINGS_EXIT:
        return None
    if _count(run, "build:green-check", "greenRun") >= build_rounds():
        _spend(check_type(run.step["script"], str), suite)
    return _check_selection(run, suite)


def _judgment_instruction(suite: dict[str, JsonValue]) -> str:
    """Ask the suite judge about a failing suite, or about the failing deterministic check standing in for it.

    Returns:
        The judgment request.

    """
    check: JsonValue = suite.get("check")
    if not isinstance(check, str):
        return SUITE_JUDGMENT
    if check.startswith(build_delivery.CHECK_PREFIX):
        return (
            f"The whole suite passes, but the dry run `{suite['command']}` of the delivery entry point "
            f"{check.removeprefix(build_delivery.CHECK_PREFIX)} the repository's type requires exited "
            f"{suite['exitCode']} (evidence {suite['evidence']}; missing from the Taskfile: "
            f"{suite.get('missingEntryPoints')}). The entry point is this Task's own work, never a carried tooling "
            "finding and never upstream: route it to implementation"
        )
    if check == build_coverage.COVERAGE_CHECK:
        return (
            f"The whole suite passes, but the coverage gate `{suite['command']}` exited {suite['exitCode']} "
            f"(evidence {suite['evidence']}): the repository's coverage task failed or wrote no readable Cobertura "
            f"or JaCoCo XML report at {build_coverage.REPORT}. The coverage entry point is this Task's own work, "
            "never a carried tooling finding and never upstream: route it to implementation"
        )
    if check in build_checks.ASSEMBLY_KINDS:
        return (
            f"The whole suite passes, but the {check} check `{suite['command']}` of the repository's CDK app could "
            f"not run (exit {suite['exitCode']}, evidence {suite['evidence']}). A failure of the app's own code, "
            "whoever wrote it, is this Task's own work: route it to implementation. Choose environment recovery "
            "only when the evidence shows the checker itself could not start (a missing program, credentials or "
            "account access); never upstream readiness"
        )
    return (
        f"The whole suite passes, but the repository's deterministic {check} check `{suite['command']}` exited "
        f"{suite['exitCode']} (evidence {suite['evidence']}); a failing deterministic check is never a pass and "
        "never a carried tooling finding. Judge whether it needs test repair, product correction (for a cdk-nag "
        "failure, the infrastructure code), upstream readiness or environment recovery"
    )


def _workspace_step(run: StepRun) -> Completion:
    """Establish and independently verify the existing Story workspace.

    Returns:
        The actual tree and branch artifacts.

    ``TaskHeldError`` propagates while the repository's creation is unfinished.

    """
    bead: dict[str, JsonValue] = _object(run, "bead")
    repository: Path = Path(check_type(bead["repoPath"], str))
    story: str = check_type(json_object(bead["story"])["id"], str)
    build_correction_wait.hold_for_repository(run, repository, story)
    workspace: Workspace = provision(run.tools, repository, story)
    additions: list[NewStep] = []
    if bead.get("cdsDesignSource") in {"bundle", "cds"}:
        additions.append(_new("build:design-source", "Carry the Task's recorded UI design source"))
    if build_checks.infrastructure(run):
        additions.append(_new("build:infra-intent", "Author concrete infrastructure intent"))
    additions.append(_new(build_delivery.STAGE, "Add the delivery entry points the repository lacks"))
    return Completion(
        artifacts=(
            directory_artifact("worktree", workspace.tree),
            value_artifact("branch", workspace.branch),
            value_artifact("defaultBranch", workspace.default_branch),
        ),
        add=(StepGroup(tuple(additions)),),
    )


def _baseline(run: StepRun) -> Completion:
    """Record the existing suite before changing tests, then select subject-specific test writers.

    Returns:
        Baseline evidence and real reasoning steps.

    """
    if latest(run, "baseline") is None:
        integration: Completion | None = build_integrate.before(run, _again(run))
        if integration is not None:
            return integration
    setup: Completion | None = _install(run)
    if setup is not None:
        return setup
    supplied: JsonValue = latest(run, "suiteCommand") or run.context.args.get("suiteCommand", "")
    command: str | None = declared_command(_workspace(run).tree, check_type(supplied, str)) or _system_command(run)
    if command is None:
        return reasoned(
            run,
            "test-command-resolver",
            OutputContract(CONTRACTS / "build-command.schema.json", "suiteDeclaration"),
            "Resolve conflicting or unstructured repository test declarations into the suite-command contract",
            followups=(_new("build:baseline-resolved", "Record the resolved suite declaration and baseline"),),
        )
    return _baseline_command(run, command)


def _install(run: StepRun) -> Completion | None:
    """Run the repository's declared install task before measuring the baseline.

    The tree is prepared the way the repository declares: its Taskfile's ``install`` task, when it
    declares one. A failure is diagnosed while this dispatch has diagnoses left; once it has none,
    the failure is recorded as a ``prerequisite-carried`` finding with the install evidence, and the
    baseline is measured all the same (a baseline is evidence, not the Task's test).

    Returns:
        A prerequisite diagnosis when the install fails and can still be diagnosed, otherwise None.

    """
    tree: Path = _workspace(run).tree
    install: str | None = declared_task(tree, build_release.INSTALL_TASK)
    if install is None:
        return None
    output: Path = _setup_attempt(run)
    document: dict[str, JsonValue] = run_suite(run.tools, tree, install, output, "build:baseline").document()
    if document.get("exitCode") == 0:
        return None
    observation: dict[str, JsonValue] = {"source": "install", "setupPath": str(output), "result": document}
    if build_prerequisites.exhausted(run, "build:baseline"):
        record_for_run(
            run,
            check_type(json_object(_object(run, "bead")["story"])["id"], str),
            kind="prerequisite-carried",
            detail="the repository's install task fails on inputs already diagnosed; the baseline is measured without "
            "it",
            evidence=(str(output),),
        )
        return None
    planned: Completion = build_prerequisites.diagnose(run, "build:baseline", observation)
    return Completion(
        artifacts=(*planned.artifacts, value_artifact("setupFailure", observation)),
        add=planned.add,
    )


def _setup_attempt(run: StepRun) -> Path:
    """Name the install output of this attempt in its own folder, so a retry keeps every earlier attempt's evidence.

    Returns:
        ``attempt-<n>/install-<n>.json`` under the step's folder, for the first attempt number not yet used.

    """
    folder: Path = run.context.work / "build" / str(run.step["id"])
    attempt: int = next(number for number in count(1) if not (folder / f"attempt-{number}").exists())
    return folder / f"attempt-{attempt}" / f"install-{attempt}.json"


def _kept_baseline(run: StepRun) -> dict[str, JsonValue] | None:
    """Keep the Task's accepted baseline: the suite as it stood before the Task changed the tree.

    A baseline step planned again, after the repository's declarations were corrected, still runs the
    install and selects the test writers, but the pre-change suite state it measured stands.

    Returns:
        A copy of the accepted baseline marked with the step that measured it, or None when none is accepted.

    """
    held: AcceptedArtifact | None = view_of(run).artifact("baseline")
    if held is None or not isinstance(held.value, dict):
        return None
    return {**held.value, "reusedFrom": held.step}


def _measured_baseline(run: StepRun, command: str) -> dict[str, JsonValue]:
    """Measure the suite before the Task's change, or reuse the Story's previous passing final suite on this tree.

    Returns:
        The baseline suite result with its evidence key.

    """
    key: dict[str, JsonValue] = build_policy.evidence_key(run, command)
    prior: dict[str, JsonValue] | None = build_policy.prior_story_suite(run, key)
    if prior is not None:
        return prior
    evidence: Path = run.context.work / "build" / str(run.step["id"]) / "baseline.json"
    measured: dict[str, JsonValue] = _ran(run, command, evidence, "build:baseline")
    return {**measured, "evidenceKey": key}


def _baseline_command(run: StepRun, command: str) -> Completion:
    """Run a known declaration and plan the suite work.

    Returns:
        Baseline and specialist-selection steps.

    """
    baseline: dict[str, JsonValue] = _kept_baseline(run) or _measured_baseline(run, command)
    recorded: tuple[ValueArtifact, ...] = (
        value_artifact("suiteCommand", command),
        value_artifact("baseline", baseline),
    )
    decision: build_policy.Decision = build_policy.decide(run, "tests")
    if decision.action == "omit":
        return Completion(artifacts=(*recorded, decision.artifact()))
    planned: Completion = _select_tests(
        run,
        "Select the test specialists this Task's existing suite and required behavioral coverage need",
        _new("build:plan-tests", "Plan the selected test writers in suite context"),
    )
    return Completion(artifacts=(*planned.artifacts, *recorded, decision.artifact()), add=planned.add)


def _system_tests(run: StepRun) -> bool:
    """Tell whether the Task's repository is the system test repository.

    Returns:
        True when the repository's type (the suffix of its name) is the system test repository's.

    """
    name: str = build_delivery.repository_name(_workspace(run).tree, str(run.step["script"]))
    return build_delivery.kind_of(name) == build_delivery.SYSTEM_TESTS


def _system_command(run: StepRun) -> str | None:
    """Name the suite command of a system test repository that declares no ``test`` task yet.

    Returns:
        :data:`SYSTEM_TEST_COMMAND` in the system test repository, otherwise None.

    """
    return SYSTEM_TEST_COMMAND if _system_tests(run) else None


def _test_rule(run: StepRun) -> tuple[frozenset[str], str, str]:
    """Name the test writers a build of this Task may plan, the rule its tests follow and the lead's choice.

    Returns:
        The system test writers, their rule and choice in the system test repository; otherwise the
        unit and deployment validation test writers, their rule and choice.

    """
    if _system_tests(run):
        return SYSTEM_TEST_WRITERS, SYSTEM_BUILD_TESTS, SYSTEM_WRITER_CHOICE
    return BUILD_TEST_WRITERS, BUILD_TESTS, WRITER_CHOICE


def _select_tests(run: StepRun, action: str, followup: NewStep) -> Completion:
    """Have the test design lead route the required behavior to test specialists.

    Returns:
        The lead's selection session and its consumer.

    """
    return reasoned(
        run,
        TEST_LEAD,
        OutputContract(CONTRACTS / "build-selection.schema.json", TEST_SELECTION),
        f"{action}. {build_policy.instruction(run)} {' '.join(_test_rule(run)[1:])} Follow the Task's recorded "
        "testStrategy and any accepted testStrategy decision; an infrastructure change takes CDK assertion and "
        "synthesis checks, not invented application unit tests; an empty selection is valid when existing tests "
        "already cover the required behavior. Name strategyConflicts only for a concern accepted strategy "
        "evidence leaves unresolved",
        followups=(followup,),
    )


def _after(view: AcceptedView, later: AcceptedArtifact, earlier: AcceptedArtifact) -> bool:
    """Tell whether one accepted artifact was produced after another.

    Returns:
        True when its producing step comes later in walk order.

    """
    return view.boundary.index(later.step) > view.boundary.index(earlier.step)


def _resolved_baseline(run: StepRun) -> Completion:
    """Run a declaration selected through a genuine configuration judgment.

    Returns:
        Baseline and test-selection work.

    """
    return _baseline_command(run, check_type(_document(run, "suiteDeclaration")["command"], str))


def _plan_tests(run: StepRun) -> Completion:
    """Schedule the selected test writers, not a code-based fixed roster.

    The test design lead selects; the test strategy decider is brought in only for a strategy
    concern the selection names as unresolved, and the lead then selects again under its decision.

    Returns:
        Sequential test-writer steps and their suite check, the selection work they need first, or
        the review's test-owned findings carried when no test specialist can correct them.

    """
    view: AcceptedView = view_of(run)
    selection: AcceptedArtifact | None = view.artifact(TEST_SELECTION)
    strategy: AcceptedArtifact | None = view.artifact(TEST_STRATEGY)
    if selection is None or (strategy is not None and _after(view, strategy, selection)):
        return _select_tests(
            run,
            "Select the test specialists the suite's required corrections need",
            _new("build:plan-tests", "Plan the selected suite corrections", json_object(dict(run.params()))),
        )
    conflicts: JsonValue = _document(run, TEST_SELECTION).get("strategyConflicts")
    if isinstance(conflicts, list) and conflicts and strategy is None:
        return reasoned(
            run,
            STRATEGY_DECIDER,
            OutputContract(CONTRACTS / "build-test-strategy.schema.json", TEST_STRATEGY),
            "Decide the test strategy concerns the test specialist selection names in strategyConflicts, from the "
            "conflicting accepted evidence it cites",
            followups=(
                _new(
                    "build:plan-tests",
                    "Select the test writers under the decided strategy",
                    json_object(dict(run.params())),
                ),
            ),
        )
    selected: list[str] = check_type(_document(run, TEST_SELECTION)["agents"], list[str])
    writers: frozenset[str] = _test_rule(run)[0]
    agents: list[str] = [agent for agent in selected if step_journal.agent_name(agent) in writers]
    if not agents and run.params().get("required") is True:
        return _carry_unowned_tests(run)
    correction: JsonValue = run.params().get(CORRECTION_PARAM)
    repair: dict[str, JsonValue] = {CORRECTION_PARAM: correction} if isinstance(correction, str) else {}
    coverage: JsonValue = run.params().get(COVERAGE_EVIDENCE)
    repair.update({COVERAGE_EVIDENCE: coverage} if isinstance(coverage, dict) else {})
    children: tuple[NewStep, ...] = tuple(
        _new("build:red-write", f"Review and improve suite tests with {agent}", {"testAgent": agent, **repair})
        for agent in agents
    )
    return Completion(add=(StepGroup((*children, _new("build:red-check", "Run the suite after test work"))),))


def _carry_unowned_tests(run: StepRun) -> Completion:
    """Carry the code review's test-owned findings the test lead gave to no specialist.

    The lead's empty selection with its rationale is a judgment that no test specialist can make
    the correction, so the findings are recorded for their owners and the build continues. The tree
    and the Task's governing sources are recorded so the re-review does not ask for the same correction
    again on unchanged content under unchanged requirements.

    Returns:
        The carried findings and the tree they were carried on.

    """
    review: dict[str, JsonValue] = _document(run, "codeReview")
    required: list[JsonValue] = build_carried.required(check_type(review["findings"], list[JsonValue]))
    tests: list[JsonValue] = [finding for finding in required if json_object(finding).get("owner") == "tests"]
    rationale: str = check_type(_document(run, TEST_SELECTION)["rationale"], str)
    reason: str = f"no test specialist was selected to correct it: {rationale}"
    carried: tuple[ValueArtifact, ...] = (build_carried.carry(run, "codeReview", tests, reason),) if tests else ()
    return Completion(artifacts=(*carried, value_artifact(TESTS_UNOWNED, _unowned_identity(run))))


def _unowned_identity(run: StepRun) -> dict[str, JsonValue]:
    """Identify the content and requirements an empty test selection was judged on.

    Returns:
        The content tree and the Task's sorted governing sources.

    """
    sources: list[JsonValue] = [*sorted(task_sources(run))]
    return {"tree": build_policy.content_tree(run), "sources": sources}


def _tests(run: StepRun) -> Completion:
    """Review and change tests as code within the existing suite.

    A writer handed back its lint findings fixes only those; a writer repairing a suite judgment's
    test defects repairs only those.

    Returns:
        The selected test writer's genuine reasoning session.

    """
    agent: str = check_type(run.params().get("testAgent") or "tdd-unit-test-generator", str)
    findings: JsonValue = run.params().get(LINT_FINDINGS)
    return reasoned(
        run,
        agent,
        OutputContract(CONTRACTS / "build-tests.schema.json", "testWork"),
        _tests_request(run),
        followups=(
            _new(
                "build:tests-authored",
                "Record the test author's accepted suite file versions",
                {"testAgent": agent, LINT_RETRIED: isinstance(findings, str)},
            ),
        ),
    )


def _tests_request(run: StepRun) -> str:
    """State what a test writer is asked to do.

    Returns:
        The lint hand-back, the repair of a suite judgment's test defects, or the coverage review,
        each with the tests standard.

    """
    findings: JsonValue = run.params().get(LINT_FINDINGS)
    if isinstance(findings, str):
        return (
            f"The test files you wrote fail the repository's `task lint`. Fix each finding in {findings} (evidence "
            f"{run.params().get(LINT_EVIDENCE)}) that is in a test file you wrote, changing its types or style and "
            "never what a test asserts; leave every other finding, which the build hands to its owner. "
            + TESTS_STANDARD
        )
    coverage: JsonValue = run.params().get(COVERAGE_EVIDENCE)
    if run.params().get(CORRECTION_PARAM) == COVERAGE_CORRECTION and isinstance(coverage, dict):
        return (
            f"The repository's line coverage is below the build's {build_coverage.THRESHOLD:.0f}% gate. Read the "
            f"findings {coverage.get('findings')} and the coverage report {build_coverage.REPORT} (evidence "
            f"{coverage.get('evidence')}), and add unit tests for the uncovered application, infrastructure and "
            "deployment code of the whole repository, highest risk first, until `task coverage` reports at least "
            f"{build_coverage.THRESHOLD:.0f}%. Each test asserts required behaviour and mocks everything outside the "
            "repository; never exclude code from measurement, lower the threshold, or skip or weaken a test. "
            f"{BUILD_TESTS} {TESTS_STANDARD}"
        )
    if run.params().get(CORRECTION_PARAM) == SUITE_REVIEW:
        return (
            "Repair exactly the test defects the latest suiteReview names (tests, files, reasons); change no other "
            f"test. {TESTS_STANDARD} {build_policy.instruction(run)}"
        )
    return (
        "Review and improve the happy, negative, edge and boundary coverage of the components this Task changes "
        "(the executionPolicy's affectedComponents and their files) against the full contract; leave the tests of "
        f"every other component as they are. {_test_rule(run)[1]} {TESTS_STANDARD} {build_policy.instruction(run)}"
    )


def _tests_authored(run: StepRun) -> Completion:
    """Accept legitimate test-author updates, and hand lint findings in its test files back to their writer once.

    The repository's lint task runs on the tree the writer left. Findings in the test files the writer
    names go back to it once; what remains reaches the lint finding fixer at the next deterministic
    checks (``build_lint_fix``).

    Returns:
        The exact current versions of the test-author files, and the writer's lint hand-back when
        its test files fail the lint task.

    """
    printed: ValueArtifact = value_artifact("testPrint", _test_fingerprint(run))
    agent: JsonValue = run.params().get("testAgent")
    if not isinstance(agent, str) or run.params().get(LINT_RETRIED) is True:
        return Completion(artifacts=(printed,))
    failed: dict[str, JsonValue] | None = build_checks.run_lint(run, "tests-authored")
    if failed is None or failed.get("unrunnable") is True or not _in_test_files(run, failed):
        return Completion(artifacts=(printed,))
    handed: NewStep = _new(
        "build:red-write",
        f"Fix the lint findings of the test files {agent} wrote",
        {"testAgent": agent, LINT_FINDINGS: failed["findings"], LINT_EVIDENCE: failed["evidence"]},
    )
    return Completion(artifacts=(printed,), add=(StepGroup((handed,)),))


def _in_test_files(run: StepRun, failed: dict[str, JsonValue]) -> bool:
    """Tell whether a failing lint check reports a finding in a file the latest test writer wrote.

    Returns:
        True when a finding names one of the latest ``testWork``'s ``testFiles``.

    """
    tree: Path = _workspace(run).tree
    written: set[str] = {
        _relative(tree, name) for name in check_type(_document(run, "testWork")["testFiles"], list[str])
    }
    found: tuple[build_findings.Finding, ...] = build_findings.read(Path(check_type(failed["findings"], str)))
    return any(_relative(tree, finding.file) in written for finding in found if finding.file)


def _relative(tree: Path, name: str) -> str:
    """Name a file relative to the worktree, as a writer or a checker may name it either way.

    Returns:
        Its POSIX path relative to the worktree.

    """
    path: Path = Path(name)
    if path.is_absolute() and path.is_relative_to(tree):
        return path.relative_to(tree).as_posix()
    return path.as_posix().removeprefix("./")


def _red_check(run: StepRun) -> Completion:
    """Accept passing tests as evidence and preserve failing-suite evidence for implementation.

    Once implementers have worked on the Task, a passing suite also runs the deterministic checks, and
    a failing check is routed as ``build:green-check`` routes it.

    Returns:
        Suite facts without a manufactured-Red success condition, the routing of a failing check, or
        the suite judgment of a failing suite.

    """
    executed: dict[str, JsonValue] = _suite(run, "tests")
    fingerprint: dict[str, JsonValue] = _test_fingerprint(run)
    implemented: bool = latest(run, "implementers") is not None
    suite, checks = _verified(run, executed, "red-check") if implemented else (executed, None)
    recorded: tuple[ValueArtifact, ...] = (
        value_artifact("redRun", suite),
        build_policy.suite_decision(executed, "red-check"),
        *_checked(checks),
        value_artifact("testPrint", fingerprint),
    )
    if suite["exitCode"] == 0:
        return Completion(artifacts=recorded)
    integration: Completion | None = build_integrate.before(run, _again(run))
    if integration is not None:
        return Completion(artifacts=(value_artifact("testPrint", fingerprint),), add=integration.add)
    routed: Completion | None = _check_routed(run, suite, "build:red-check", "redRun") if checks is not None else None
    if routed is not None:
        return Completion(artifacts=(*recorded, *routed.artifacts), add=routed.add)
    judgment: Completion = (
        _judgment(run, suite)
        if checks is not None
        else reasoned(
            run,
            "acceptance-criteria-coverage-assessor",
            OutputContract(CONTRACTS / "build-suite-review.schema.json", SUITE_REVIEW),
            "Judge suite quality and classify failures as test defects, product defects, "
            f"upstream readiness or environment failures. {IN_REPOSITORY}",
            followups=(
                _new(
                    SUITE_REVIEWED,
                    "Act on the suite-quality review before implementation",
                    {"upstreamClassified": True},
                ),
            ),
        )
    )
    return Completion(artifacts=(*judgment.artifacts, *recorded), add=judgment.add)


def _judgment(run: StepRun, suite: dict[str, JsonValue], *again: NewStep) -> Completion:
    """Have the suite judge judge a failing suite, or the failing check standing in for it, for the green phase.

    Returns:
        The judgment and ``build:green-reviewed``, then ``again``.

    """
    return reasoned(
        run,
        "acceptance-criteria-coverage-assessor",
        OutputContract(CONTRACTS / "build-suite-review.schema.json", SUITE_REVIEW),
        _judgment_instruction(suite),
        followups=(
            _new(
                GREEN_REVIEWED,
                "Route the judged suite failure to its owning specialist",
                {"upstreamClassified": True},
            ),
            *again,
        ),
    )


def _test_fingerprint(run: StepRun) -> dict[str, JsonValue]:
    """Fingerprint the suite files authored by every test specialist, including missing files.

    Returns:
        Exact blob hashes and worktree digest from the existing git utility.

    """
    paths: set[str] = set()
    step: Step
    for step in step_journal.steps_in_order(run.journal()):
        if step["id"] == run.step["id"]:
            break
        paths.update(_step_test_files(step))
    return git_operation(
        run.tools,
        run.step["script"],
        ["hash-files", "--tree", str(_workspace(run).tree), *sorted(paths)],
    )


def _step_test_files(step: Step) -> list[str]:
    """Read the completed test specialists' declared file names.

    Returns:
        Every test file recorded by this completed step.

    """
    if step["status"] != "done":
        return []
    return [
        path
        for artifact in step["artifacts"]
        if artifact["name"] == "testFiles" and artifact["kind"] == "value"
        for path in check_type(artifact["value"], list[str])
    ]


def _legacy_upstream_review(run: StepRun, review: dict[str, JsonValue], again: str) -> Completion | None:
    """Reclassify one legacy implementation verdict with accepted missing-producer evidence.

    Returns:
        A fresh bounded assessor, or None when the judgment already includes upstream routing.

    Evidence rows without a statement or evidence are passed over. Evidence already reclassified
    is recorded as a ``contract-finding`` and the review's implementation route stands.

    """
    if run.params().get("upstreamClassified") is True or review["route"] != "implementation":
        return None
    missing: list[JsonValue] = []
    for step in accepted_steps(run):
        for artifact in step["artifacts"]:
            if artifact["kind"] != "value" or artifact["name"] != "upstreamMissing":
                continue
            rows: list[dict[str, JsonValue]] = check_type(artifact["value"], list[dict[str, JsonValue]])
            missing.extend(row for row in rows if all(str(row.get(key) or "").strip() for key in ("what", "evidence")))
    if not missing:
        return None
    identity: str = hashlib.sha256(json.dumps([review, missing], sort_keys=True).encode()).hexdigest()
    if any(
        artifact["kind"] == "value" and artifact["name"] == "legacyUpstreamReview" and artifact["value"] == identity
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
    ):
        record_for_run(
            run,
            str(run.bead),
            kind="contract-finding",
            detail="the legacy upstream evidence was already reclassified; the implementation route stands",
            evidence=tuple(str(json_object(row).get("evidence")) for row in missing),
        )
        return None
    planned: Completion = reasoned(
        run,
        "acceptance-criteria-coverage-assessor",
        OutputContract(CONTRACTS / "build-suite-review.schema.json", "suiteReview"),
        "Reclassify the exact accepted failing suite using current source and the accepted upstreamMissing facts. "
        "Those historical facts are evidence to check, not proof of current missing readiness. "
        "Choose upstream only when another Task's output must be built or its package published; "
        "choose implementation for work this Task owns. Preserve the exact suiteEvidence; do not execute tests.",
        followups=(_new(again, "Act on the current failure ownership", {"upstreamClassified": True}),),
    )
    return Completion(
        artifacts=(*planned.artifacts, value_artifact("legacyUpstreamReview", identity)),
        add=planned.add,
    )


def _suite_reviewed(run: StepRun) -> Completion:
    """Repair poor tests before interpreting their failure as missing product behavior.

    A judgment whose groups name failures this Task owns sends those first (:func:`_owned_route`).
    ``StepError`` propagates when this dispatch's diagnoses or repair rounds are spent.

    Returns:
        Test corrections when needed; genuine product defects proceed to implementation review.

    """
    review: dict[str, JsonValue] = _document(run, SUITE_REVIEW)
    route: str = _owned_route(review)
    if route == "pass":
        return _passed_review(run, review)
    legacy: Completion | None = _legacy_upstream_review(run, review, SUITE_REVIEWED)
    if legacy is not None:
        return legacy
    if route == "implementation":
        if latest(run, "implementationSelection") is not None or latest(run, "implementers") is not None:
            return Completion(add=(StepGroup((_new("build:plan-code", "Correct the validated product failure"),)),))
        return Completion()
    if route in WAITING_ROUTES:
        return _diagnosed(run, SUITE_REVIEWED)
    return _suite_repair(run, review)


def _suite_repair(run: StepRun, review: dict[str, JsonValue]) -> Completion:
    """Give the suite judgment's test defects to the test writers, while repair rounds shrink the failing tests.

    ``StepError`` propagates from :func:`_spend` when the repair rounds are spent.

    Returns:
        The test plan that repairs exactly the judged defects, or the held suite of a repair that
        did not shrink the failing tests (:func:`_repair_stalled`).

    """
    suite: dict[str, JsonValue] = latest_suite(run)
    if _count(run, SUITE_REVIEWED, "suiteCorrection") >= build_rounds() - 1:
        _spend(SUITE_REVIEWED, suite)
    ids: list[str] = failure_ids(suite)[1]
    stopped: Completion | None = _repair_stalled(run, ids, suite)
    if stopped is not None:
        return stopped
    repair: NewStep = _new("build:plan-tests", "Repair the suite's test defects", {CORRECTION_PARAM: SUITE_REVIEW})
    return Completion(
        artifacts=(value_artifact("suiteCorrection", {**review, "failingIds": [*ids]}),),
        add=(StepGroup((repair,)),),
    )


def _repair_stalled(run: StepRun, ids: list[str], suite: dict[str, JsonValue]) -> Completion | None:
    """Stop test repair whose last round of this dispatch did not shrink the failing tests.

    Returns:
        The held suite with a ``rounds-without-progress`` finding (:func:`_stalled`); None when no
        earlier repair of this dispatch names its failing tests, or the failing tests shrank.

    """
    held: AcceptedArtifact | None = view_of(run).artifact("suiteCorrection")
    if held is None or not _made_in_dispatch(run, held.step):
        return None
    before: list[str] = check_type(json_object(held.value).get("failingIds", []), list[str])
    if not before or not ids or build_findings.shrank(before, ids):
        return None
    return _stalled(run, SUITE_REVIEWED, suite, (str(suite.get("evidence")),))


def _stalled(run: StepRun, again: str, suite: dict[str, JsonValue], evidence: tuple[str, ...]) -> Completion:
    """Hold a Task whose correction round left the same failures, or more, until its inputs change.

    The finding names the failures; the held suite runs again in a later dispatch and is judged
    only when its failures or the Task's inputs changed (``build_correction_wait.stop``).

    Returns:
        The held suite.

    """
    label, ids = failure_ids(suite)
    detail: str = (
        f"correction rounds no longer reduce the {label} ({', '.join(ids) or 'none named'}): the Task waits until "
        "its specification, its inputs or the plugin's specialists change"
    )
    return build_correction_wait.stop(
        run,
        again,
        (build_prerequisite_round.story_of(run), NO_PROGRESS, detail),
        evidence,
        build_prerequisite_round.problem_fingerprint(run, again, suite)[0],
    )


def _select_implementers(run: StepRun) -> Completion:
    """Review architecture and code quality unless every deterministic check passes.

    The first review of a Task is left out when the deterministic checks that stand in for it all
    pass (``build_gate``); a re-review of an earlier review's findings always runs, and judges only
    what changed since that review against its unresolved findings.

    Returns:
        Green with the decision that no review was needed, or an independent code review followed
        by a deterministic implementation decision.

    """
    suite: dict[str, JsonValue] = latest_suite(run)
    reason: str | None = None if latest(run, "codeReview") is not None else build_gate.passed(run, suite, "code-review")
    if reason is not None:
        return Completion(
            artifacts=(
                value_artifact("greenRun", suite),
                value_artifact(CODE_REVIEW_TREE, build_policy.content_tree(run)),
                build_policy.Decision("code-review", "omit", reason).artifact(),
            ),
        )
    request: str = (
        REREVIEW
        if latest(run, "codeReview") is not None
        else "Review this Task's code and tests against architecture, requirements, quality and best practices. "
        "Assign every non-note finding an owner: implementation, tests, documentation, tooling, or contract. "
        "Judge current governing evidence, distinguishing derived Task/specification drift from owner decisions"
    )
    return reasoned(
        run,
        "code-correctness-reviewer",
        OutputContract(CONTRACTS / "build-review.schema.json", "codeReview"),
        request,
        followups=(_new("build:code-reviewed", "Decide what code work the suite and code review require"),),
    )


def _passed_review(run: StepRun, review: dict[str, JsonValue]) -> Completion:
    """Accept a pass judgment only for the latest completed factual suite.

    Returns:
        An empty completion once exact current execution establishes the pass.

    Raises:
        StepError: The judgment does not name the current successfully executed suite.

    """
    suite: dict[str, JsonValue] = latest_suite(run)
    if suite.get("exitCode") != 0 or review.get("suiteEvidence") != suite.get("evidence"):
        raise StepError(run.step["script"], OTHER_CAUSE, ("Pass judgment does not match current suite execution",))
    return Completion()


def _review_ownership(run: StepRun, findings: list[JsonValue]) -> Completion | None:
    """Obtain one current ownership judgment for legacy unclassified findings.

    A fresh judgment that still names no owner for a finding is recorded as a ``contract-finding``
    and the findings without an owner are carried as the contract's (``build_carried``).

    Returns:
        A fresh independent review when ownership is missing, otherwise None.

    """
    if all(json_object(finding).get("owner") for finding in findings):
        return None
    tree: str = build_policy.content_tree(run)
    if latest(run, "reviewOwnershipRequested") == tree:
        unowned: list[str] = [
            check_type(json_object(finding).get("detail", ""), str)
            for finding in findings
            if not json_object(finding).get("owner")
        ]
        record_for_run(
            run,
            str(run.bead),
            kind="contract-finding",
            detail="code review named no owner for these findings; they are carried as the contract's",
            evidence=tuple(unowned),
        )
        return None
    return Completion(
        artifacts=(value_artifact("reviewOwnershipRequested", tree),),
        add=(
            StepGroup((
                _new("build:select-implementers", "Classify unresolved review work against current authority"),
            )),
        ),
    )


def _review_reported(run: StepRun, required: list[JsonValue]) -> Completion | None:
    """Record the wrong text a code review names, and diagnose the missing work it reports.

    Returns:
        The diagnosis; None when the review can be acted on.

    """
    build_corrections.record_findings(run, "codeReview", required)
    return build_prerequisites.reported(run, build_reported.RECHECK)


def _code_reviewed(run: StepRun) -> Completion:
    """Keep working on review findings even when the tests pass, and never stop on a finding.

    Implementation, test and documentation findings go to their specialists. Contract and tooling
    findings, and test and documentation findings still open when their correction allowance is
    spent, are carried: recorded on this step and in the handback while the build continues. A
    re-review that leaves as many required findings for this Task's specialists as the review before
    it, or more, ends the rounds: its findings are carried too.

    Returns:
        The diagnosis of missing work the review reports, test correction, specialist selection
        when the suite or implementation findings require code work, or Green with the carried findings recorded.

    """
    review: dict[str, JsonValue] = _document(run, "codeReview")
    suite: dict[str, JsonValue] = latest_suite(run)
    required: list[JsonValue] = build_carried.required(check_type(review["findings"], list[JsonValue]))
    first: Completion | None = _review_ownership(run, required) or _review_reported(run, required)
    if first is not None:
        return first
    required = build_carried.contract_unless_owned(required)
    reviewed: ValueArtifact = value_artifact(CODE_REVIEW_TREE, build_policy.content_tree(run))
    carried: list[JsonValue] = build_carried.owned_elsewhere(required)
    tests: list[JsonValue] = [finding for finding in required if json_object(finding)["owner"] == "tests"]
    documents: list[JsonValue] = build_carried.documentation(required)
    work: list[JsonValue] = [finding for finding in required if json_object(finding)["owner"] == "implementation"]
    opened, shrinking = _review_open(run, len(tests) + len(documents) + len(work))
    if tests and shrinking and _test_rounds_left(run):
        return _with(_review_test_correction(run, review), opened)
    if documents and shrinking and _started_with(run, "build:code-reviewed", REVIEW_DOCUMENTS) < build_rounds():
        return _with(_review_documentation_correction(run, review), opened)
    carried.extend((*tests, *documents, *(() if shrinking else work)))
    work = work if shrinking else []
    recorded: tuple[ValueArtifact, ...] = (
        (build_carried.carry(run, "codeReview", carried, CARRY_REASON),) if carried else ()
    )
    if suite.get("exitCode") == 0 and not work and (review["approved"] is True or carried):
        return Completion(artifacts=(value_artifact("greenRun", suite), reviewed, opened, *recorded))
    selected: Completion = reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
        "Select the implementation specialists needed for the suite failures and the implementation-owned "
        "code review findings. Findings owned by the contract or the tooling are carried as recorded residuals "
        "and are not implementation work",
        followups=(_new("build:plan-code", "Plan the selected code specialists and suite check"),),
    )
    return Completion(artifacts=(*selected.artifacts, reviewed, opened, *recorded), add=selected.add)


def _review_open(run: StepRun, remaining: int) -> tuple[ValueArtifact, bool]:
    """Record how many required findings a code review leaves for this Task's specialists.

    Returns:
        The record, and whether it is fewer than the previous review left (True for a first review).

    """
    previous: JsonValue = latest(run, REVIEW_OPEN)
    return value_artifact(REVIEW_OPEN, remaining), not isinstance(previous, int) or remaining < previous


def _test_rounds_left(run: StepRun) -> bool:
    """Tell whether the review's test findings may go to the test writers once more in this dispatch.

    Returns:
        True when the test lead did not already judge them unowned on this content and the correction
        allowance is not spent.

    """
    unowned: bool = latest(run, TESTS_UNOWNED) == _unowned_identity(run)
    return not unowned and _count(run, "build:code-reviewed", "reviewTestCorrection") < build_rounds()


def _with(planned: Completion, *artifacts: ValueArtifact) -> Completion:
    """Add artifacts to a planned completion.

    Returns:
        The completion with the artifacts recorded too.

    """
    return Completion(artifacts=(*planned.artifacts, *artifacts), add=planned.add, again=planned.again)


def _review_test_correction(run: StepRun, review: dict[str, JsonValue]) -> Completion:
    """Give the code review's test-owned findings to fresh test specialists, then re-review.

    Returns:
        The test lead's selection, its test work and an independent re-review.

    """
    selected_tests: Completion = reasoned(
        run,
        TEST_LEAD,
        OutputContract(CONTRACTS / "build-selection.schema.json", TEST_SELECTION),
        "Select fresh test specialists for the current codeReview findings owned by tests. "
        "Preserve all other findings for independent re-review; do not change governing requirements",
        followups=(
            _new("build:plan-tests", "Repair the review's test-owned findings", {"required": True}),
            _new("build:select-implementers", "Re-review the corrected suite and remaining findings"),
        ),
    )
    return Completion(
        artifacts=(*selected_tests.artifacts, value_artifact("reviewTestCorrection", review)),
        add=selected_tests.add,
    )


def _review_documentation_correction(run: StepRun, review: dict[str, JsonValue]) -> Completion:
    """Give the code review's documentation-owned findings to the documentation writers, then re-review.

    Returns:
        The documentation lead's selection, the writers' corrections and an independent re-review.

    """
    rereview: NewStep = _new("build:select-implementers", "Re-review the corrected documents and remaining findings")
    selected: Completion = correct_documents(run, "codeReview", (rereview,))
    return Completion(artifacts=(*selected.artifacts, value_artifact(REVIEW_DOCUMENTS, review)), add=selected.add)


def _plan_code(run: StepRun) -> Completion:
    """Schedule selected implementers followed by factual suite verification.

    Returns:
        Code-work steps in the selected order.

    """
    selection: JsonValue = latest(run, "implementationSelection")
    agents: list[str] = (
        check_type(_document(run, "implementationSelection")["agents"], list[str])
        if selection is not None
        else check_type(latest(run, "implementers"), list[str])
    )
    if not agents:
        return _empty_selection(run, selection)
    failed: JsonValue = run.params().get(FAILED_CHECK)
    named: dict[str, JsonValue] = {FAILED_CHECK: failed} if isinstance(failed, dict) else {}
    additions: tuple[NewStep, ...] = tuple(
        _new("build:implement", f"Build and improve the Task with {agent}", {"implementer": agent, **named})
        for agent in agents
    )
    return Completion(
        artifacts=(value_artifact("implementers", list(agents)),),
        add=(StepGroup((*additions, _new("build:green-check", "Run the whole suite after implementation"))),),
    )


def _empty_selection(run: StepRun, selection: JsonValue) -> Completion:
    """Reassess an empty selection once when the recorded repository state changed.

    Returns:
        Fresh verification work for an observable change; on a passing suite, Green with the
        review findings no implementer was selected for carried; on a failing suite, a new
        selection by the implementation lead (:func:`_reselect`).

    """
    review: dict[str, JsonValue] = _document(run, "codeReview")
    findings: list[JsonValue] = check_type(review["findings"], list[JsonValue])
    required: list[JsonValue] = [finding for finding in findings if json_object(finding)["severity"] != "note"]
    ownership: Completion | None = _review_ownership(run, required)
    if ownership is not None:
        return ownership
    required = build_carried.contract_unless_owned(required)
    if selection is not None and _selection_outdated(run):
        return reasoned(
            run,
            "implementation-lead",
            OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
            "Select the implementation specialists needed for the current suite failures and code review findings; "
            "the earlier empty selection was made before the latest suite judgment or code review",
            followups=(_new("build:plan-code", "Plan the selected code specialists and suite check"),),
        )
    fingerprint: dict[str, JsonValue] = _test_fingerprint(run)
    prior: JsonValue = latest(run, "testPrint")
    changed: bool = isinstance(prior, dict) and prior.get("treeDigest") != fingerprint["treeDigest"]
    recovered: bool = latest(run, "implementationRecovery") == fingerprint["treeDigest"]
    if (
        changed
        and not recovered
        and _count(run, "build:implementation-recheck", "implementationRecovery") < build_rounds()
    ):
        return Completion(add=(StepGroup((_new("build:implementation-recheck", "Reassess the changed repository"),)),))
    rationale: tuple[str, ...] = (
        (check_type(_document(run, "implementationSelection")["rationale"], str),) if selection is not None else ()
    )
    suite: dict[str, JsonValue] = latest_suite(run)
    if suite.get("exitCode") == 0:
        return _carry_unowned_implementation(run, suite, required, rationale)
    return _reselect(run, suite, rationale)


def _reselect(run: StepRun, suite: dict[str, JsonValue], rationale: tuple[str, ...]) -> Completion:
    """Have the implementation lead select implementers for a failing suite an empty selection left uncorrected.

    Returns:
        The lead's selection and the planning of the selected code work.

    The lead is asked once more, for at least one specialist; when it again selects none, no agent in
    the roster covers the failing tests, and the Task is held until the roster changes with a
    ``roster-finding`` (``build_waits.roster_held``).

    """
    if _started_with(run, "build:plan-code", EMPTY_SELECTION) >= 1:
        label, ids = failure_ids(suite)
        work: str = f"the {label} {', '.join(ids) or suite.get('evidence')} ({' '.join(rationale)})"
        build_waits.roster_held(run, "implementation-lead", work)
    selected: Completion = reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
        "The whole suite fails and the earlier selection named no implementer. Select at least one "
        "implementation specialist whose specialty covers the failing tests, in build order",
        followups=(_new("build:plan-code", "Plan the selected code specialists and suite check"),),
    )
    return Completion(artifacts=(*selected.artifacts, value_artifact(EMPTY_SELECTION, suite)), add=selected.add)


def _started_with(run: StepRun, key: str, outcome: str) -> int:
    """Count the steps of a kind started in this dispatch that recorded an outcome, finished or not.

    A step that plans its correction under itself stays running until that correction is done,
    so its outcome counts while it runs.

    Returns:
        The number of such steps.

    """
    return sum(
        step.get("script") == key
        and step.get("started", "") >= run.context.started
        and any(artifact["name"] == outcome for artifact in step["artifacts"])
        for step in step_journal.steps_in_order(run.journal())
    )


def _judged(
    run: StepRun,
    suite: dict[str, JsonValue],
    outcome: str,
    again: tuple[NewStep, ...],
    check_again: str,
) -> Completion:
    """Hand a failing suite to its judge and then to the specialist that owns the failure.

    The suite is recorded as the latest Green run, the assessor judges it, and the judgment is
    routed as Green routes it (``build:green-reviewed``); ``again`` follows that correction.

    Returns:
        The suite evidence, the judgment and its routing.

    A failing deterministic check that needs no judgment is routed as ``build:green-check`` routes
    it (:func:`_check_routed`), and ``check_again`` runs the suite and checks after its round.

    ``StepError`` propagates from :func:`_spend` when this dispatch already handed this step's
    failing suite on as many times as its correction rounds allow; the suite still fails, the Task
    closes only when its tests pass, and the next dispatch starts again with a fresh allowance.

    """
    stage: str = check_type(run.step["script"], str)
    recorded: tuple[ValueArtifact, ...] = _suite_artifacts("greenRun", suite, stage.removeprefix("build:"))
    routed: Completion | None = (
        _check_routed(run, suite, check_again, "greenRun") if isinstance(suite.get("check"), str) else None
    )
    if routed is not None:
        return _with(routed, *recorded)
    if _started_with(run, stage, outcome) >= build_rounds():
        _spend(stage, suite)
    judgment: Completion = _judgment(run, suite, *again)
    return Completion(
        artifacts=(*recorded, value_artifact(outcome, suite), *judgment.artifacts),
        add=judgment.add,
    )


def _carry_unowned_implementation(
    run: StepRun,
    suite: dict[str, JsonValue],
    required: list[JsonValue],
    rationale: tuple[str, ...],
) -> Completion:
    """Carry the review's implementation findings no implementer was selected for, on a passing suite.

    With the whole suite passing, what remains is review findings, which are judgments rather than
    errors, so they are recorded for their owners and the build continues to Green.

    Returns:
        Green with the reviewed tree and the carried findings.

    """
    work: list[JsonValue] = [finding for finding in required if json_object(finding).get("owner") == "implementation"]
    reason: str = " ".join(("no implementation specialist was selected to correct it", *rationale))
    carried: tuple[ValueArtifact, ...] = (build_carried.carry(run, "codeReview", work, reason),) if work else ()
    reviewed: ValueArtifact = value_artifact(CODE_REVIEW_TREE, build_policy.content_tree(run))
    return Completion(artifacts=(value_artifact("greenRun", suite), reviewed, *carried))


def _selection_outdated(run: StepRun) -> bool:
    """Tell whether a suite judgment or code review was accepted after the latest implementation selection.

    Returns:
        True when the latest selection predates the latest suiteReview or codeReview in walk order.

    """
    places: dict[str, int] = {
        artifact["name"]: place for place, step in enumerate(accepted_steps(run)) for artifact in step["artifacts"]
    }
    selected: int | None = places.get("implementationSelection")
    return selected is not None and any(places.get(name, -1) > selected for name in ("suiteReview", "codeReview"))


def _implementation_recheck(run: StepRun) -> Completion:
    """Append current suite evidence and independent review after a repository change.

    Returns:
        Accepted state facts and a fresh review followed by normal specialist selection.

    """
    fingerprint: dict[str, JsonValue] = _test_fingerprint(run)
    suite: dict[str, JsonValue] = _suite(run, "implementation-recheck")
    return Completion(
        artifacts=(
            value_artifact("implementationRecovery", fingerprint["treeDigest"]),
            value_artifact("testPrint", fingerprint),
            *_suite_artifacts("greenRun", suite, "implementation-recheck"),
        ),
        add=(StepGroup((_new("build:select-implementers", "Review the changed repository independently"),)),),
    )


def _implement(run: StepRun) -> Completion:
    """Implement the Task's own behavior while leaving test rulings to test writers.

    An implementer planned for a failing deterministic check (``failedCheck``) is given its evidence
    and findings; every implementer reports in ``specConflicts`` a finding only code that departs
    from the approved specification fixes.

    Returns:
        One specialist's real code-work session.

    """
    agent: str = check_type(run.params()["implementer"], str)
    failed: JsonValue = run.params().get(FAILED_CHECK)
    check: str = (
        ""
        if not isinstance(failed, dict)
        else f" The deterministic {failed.get('check')} check `{failed.get('command')}` fails: its complete output "
        f"is {failed.get('evidence')} and its findings are listed in {failed.get('findings')}. Correct what it "
        "reports in the code your specialty owns."
    )
    return reasoned(
        run,
        agent,
        OutputContract(CONTRACTS / "build-implementation.schema.json", build_reported.CODE_WORK),
        "Implement and improve this Task's own behavior. Report a prerequisite that no code provides; never build "
        f"it.{check} {build_hooks.CONFLICTS_REQUEST}",
    )


def _audit_reviewed(run: StepRun) -> Completion:
    """Take an audit once the missing work it reports is diagnosed.

    Returns:
        The diagnosis, or what the audit's findings need (``build_reviews``).

    """
    again: str = check_type(run.params()["again"], str)
    missing: Completion | None = build_prerequisites.reported(run, again) if again in build_reported.REPORTS else None
    return audit_reviewed(run) if missing is None else missing


def _green_check(run: StepRun) -> Completion:
    """Use actual suite and deterministic check exits and bounded correction work, not an agent's success assertion.

    A deterministic check that fails on a passing suite goes to ``build:hook-spec`` when the
    implementers reported its findings as forced by the specification, and a failing lint or hooks
    check to the lint finding fixer (:func:`_check_routed`), with no suite judgment. A failing suite
    whose correction round left the same failures, or more, holds the Task (:func:`_without_progress`).

    Returns:
        Accepted suite evidence, another selected implementation round, the diagnosis of a
        prerequisite the implementers report missing, or the test author's ruling on test-author
        files the implementation changed.

    """
    fingerprint: dict[str, JsonValue] = _test_fingerprint(run)
    previous: JsonValue = latest(run, "testPrint")
    if isinstance(previous, dict) and previous.get("files") != fingerprint["files"]:
        return _rule_changed_tests(run, previous, fingerprint)
    missing: Completion | None = build_prerequisites.reported(run, build_reported.PLAN_CODE)
    if missing is not None:
        return missing
    executed: dict[str, JsonValue] = _suite(run, "green")
    suite, checks = _verified(run, executed, "green-check")
    artifacts = (
        value_artifact("greenRun", suite),
        build_policy.suite_decision(executed, "green-check"),
        value_artifact("testPrint", fingerprint),
        *_checked(checks),
    )
    if suite["exitCode"] == 0:
        return Completion(artifacts=artifacts)
    integration: Completion | None = build_integrate.before(run, _again(run))
    if integration is not None:
        return Completion(artifacts=(value_artifact("testPrint", fingerprint),), add=integration.add)
    routed: Completion | None = (
        _check_routed(run, suite, "build:green-check", "greenRun") if checks is not None else None
    )
    planned: Completion = routed or _without_progress(run, suite) or _judgment(run, suite)
    return _with(planned, *artifacts)


def _made_in_dispatch(run: StepRun, step_id: str) -> bool:
    """Tell whether a step of the journal finished during this dispatch.

    Returns:
        True when the step is in the journal and finished since the dispatch began.

    """
    found: list[Step] = [step for step in step_journal.steps_in_order(run.journal()) if step["id"] == step_id]
    return bool(found) and in_dispatch(run, found[0])


def _without_progress(run: StepRun, suite: dict[str, JsonValue]) -> Completion | None:
    """Hold the Task when a correction round of this dispatch left the same failures, or more.

    The failures are compared with the previous green run of this dispatch, whatever the round
    changed in the tree: the same failing tests or findings, or a superset of them, end the rounds.
    A runner that names no failure is compared by its whole evidence identity.

    Returns:
        The held suite with a ``rounds-without-progress`` finding (:func:`_stalled`); None when the
        round made progress or no correction round of this dispatch precedes the suite.

    """
    held: AcceptedArtifact | None = view_of(run).artifact("greenRun")
    previous: JsonValue = None if held is None or not _made_in_dispatch(run, held.step) else held.value
    if not isinstance(previous, dict) or latest(run, SUITE_REVIEW) is None:
        return None
    if _owned_route(_document(run, SUITE_REVIEW)) not in OWNED_ROUTES or not _no_progress(previous, suite):
        return None
    return _stalled(run, GREEN_REVIEWED, suite, (str(previous.get("evidence")), str(suite.get("evidence"))))


def _no_progress(previous: dict[str, JsonValue], suite: dict[str, JsonValue]) -> bool:
    """Tell whether a suite fails on everything the previous one failed on.

    Returns:
        True when the previous failures are a subset of the current ones; for a runner that names
        none, when the evidence identity, command, exit and failures are all unchanged.

    """
    before: list[str] = failure_ids(previous)[1]
    after: list[str] = failure_ids(suite)[1]
    if before and after:
        return set(before) <= set(after)
    key: JsonValue = suite.get("evidenceKey")
    same: bool = all(suite.get(field) == previous.get(field) for field in ("command", "exitCode", "failing"))
    return isinstance(key, dict) and bool(key.get("digest")) and key == previous.get("evidenceKey") and same


def _rule_changed_tests(
    run: StepRun,
    previous: dict[str, JsonValue],
    fingerprint: dict[str, JsonValue],
) -> Completion:
    """Give test-author files the implementation changed back to their author's update mode.

    The changed files join the implementer's reported ``testIssues``, the named tests the test
    author rules on; its accepted versions become the next ``testPrint`` before the suite runs
    again.

    Returns:
        The test issues to rule on and the test planning that schedules their author.

    Raises:
        StepError: Rulings on implementation-changed tests exhaust their configured allowance.

    """
    recorded: dict[str, str] = check_type(previous["files"], dict[str, str])
    current: dict[str, str] = check_type(fingerprint["files"], dict[str, str])
    changed: list[str] = sorted(
        path for path in recorded.keys() | current.keys() if recorded.get(path) != current.get(path)
    )
    if _count(run, check_type(run.step["script"], str), "testIssues") >= build_rounds():
        stage: str = "green-modified-tests"
        raise StepError(stage, OTHER_CAUSE, (f"correction rounds spent; test-author files: {', '.join(changed)}",))
    reason: str = "The implementation changed this test-author file; rule whether the change stands"
    edited: list[JsonValue] = [{"testId": path, "reason": reason} for path in changed]
    reported: JsonValue = latest(run, "testIssues")
    issues: list[JsonValue] = [*(reported if isinstance(reported, list) else []), *edited]
    return Completion(
        artifacts=(value_artifact("testIssues", issues),),
        add=(StepGroup((_new("build:plan-tests", "Rule on the test-author files the implementation changed"),)),),
    )


def _green_reviewed(run: StepRun) -> Completion:
    """Give valid product failures to implementers and poor tests back to their authors.

    Returns:
        The next bounded correction, chosen from the explicit suite judgment.

    A judgment whose groups name failures this Task owns sends those first (:func:`_owned_route`).
    ``StepError`` propagates from :func:`_spend` when product or test corrections, or this
    dispatch's diagnoses, exhaust their configured allowance; its message names the failures that
    remain, never the judge's wording.

    """
    review: dict[str, JsonValue] = _document(run, SUITE_REVIEW)
    route: str = _owned_route(review)
    if route == "pass":
        return _passed_review(run, review)
    legacy: Completion | None = _legacy_upstream_review(run, review, GREEN_REVIEWED)
    if legacy is not None:
        return legacy
    if route in WAITING_ROUTES:
        return _diagnosed(run, GREEN_REVIEWED)
    failed: dict[str, JsonValue] = latest_suite(run)
    if _count(run, "build:green-check", "greenRun") >= build_rounds():
        _spend(GREEN_REVIEWED, failed)
    if route == "implementation" and isinstance(failed.get("check"), str):
        return _check_correction(run, failed)
    if route == "test-repair":
        repair: NewStep = _new("build:plan-tests", "Repair the judged test defects", {CORRECTION_PARAM: SUITE_REVIEW})
        return Completion(add=(StepGroup((repair,)),))
    return Completion(add=(StepGroup((_new("build:plan-code", "Correct the judged suite failure"),)),))


def _check_correction(run: StepRun, failed: dict[str, JsonValue]) -> Completion:
    """Correct a failing deterministic check the suite judge sent to implementation.

    Returns:
        A failing delivery entry point's work with its dry run's evidence, then the suite and checks
        again; for any other check, the implementation lead's selection (:func:`_check_selection`).

    """
    check: str = check_type(failed["check"], str)
    if check == build_coverage.COVERAGE_CHECK:
        check = f"{build_delivery.CHECK_PREFIX}{build_delivery.COVERAGE}"
    if not check.startswith(build_delivery.CHECK_PREFIX):
        return _check_selection(run, failed)
    entry: str = check.removeprefix(build_delivery.CHECK_PREFIX)
    named: dict[str, JsonValue] = {"entryPoint": entry, build_delivery.EVIDENCE_PARAM: failed["evidence"]}
    return Completion(
        add=(
            StepGroup((
                _new(build_delivery.STAGE, "Add or repair the failing delivery entry point", named),
                _new("build:green-check", "Run the whole suite and checks after the entry point work"),
            )),
        ),
    )


def _check_selection(run: StepRun, failed: dict[str, JsonValue]) -> Completion:
    """Have the implementation lead select the specialists that own a failing deterministic check.

    Returns:
        The lead's selection and the planning of the selected code work.

    """
    return reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
        f"The whole suite passes but the deterministic {failed['check']} check `{failed['command']}` fails "
        f"(evidence {failed['evidence']}). Select the implementation specialists that own its correction, in "
        "build order: for a CDK synth, template check or cdk-nag failure the CDK implementer (cdk-stack-author, or "
        "the CDK specialist of the failing construct), even when the failing code predates this Task; for a lint, "
        "format or type finding the specialist of the code it names. It is never a carried tooling finding",
        followups=(
            _new(
                "build:plan-code",
                "Correct the failing deterministic check",
                {
                    FAILED_CHECK: {
                        "check": failed["check"],
                        "command": failed["command"],
                        "evidence": failed["evidence"],
                        "findings": failed.get("findings"),
                    },
                },
            ),
        ),
    )


def _prerequisites_rediagnose(run: StepRun) -> Completion:
    """Diagnose once more a failure whose earlier diagnosis named no exact missing work or text.

    Returns:
        One diagnosis of the observably changed Task graph.

    """
    return build_prerequisites.diagnose(run, check_type(run.params()["again"], str))


def _prerequisites_suite(run: StepRun) -> Completion:
    """Rerun the exact recorded suite and append an independent assessment.

    Returns:
        Fresh suite facts and a new assessor session in the original red or green phase, or the
        test author's ruling on test-author files changed during a green-phase prerequisite wait.

    """
    again: str = check_type(run.params()["again"], str)
    fingerprint: dict[str, JsonValue] = _test_fingerprint(run)
    previous: JsonValue = latest(run, "testPrint")
    if again == "build:green-reviewed" and isinstance(previous, dict) and previous.get("files") != fingerprint["files"]:
        return _rule_changed_tests(run, previous, fingerprint)
    held: Completion | None = build_correction_wait.before_suite(run, again)
    if held is not None:
        return held
    suite: dict[str, JsonValue] = _suite(run, "prerequisites", fresh=True)
    build_correction_wait.hold_if_unchanged(run, again, suite, latest_suite(run))
    return Completion(
        artifacts=(
            *_suite_artifacts("greenRun" if again == "build:green-reviewed" else "redRun", suite, "prerequisites"),
            value_artifact("testPrint", fingerprint),
        ),
        add=(
            StepGroup((
                _new(
                    "build:prerequisites-assess",
                    "Assess the fresh suite independently",
                    {"again": again},
                ),
            )),
        ),
    )


def _prerequisites_assess(run: StepRun) -> Completion:
    """Assess a completed factual suite step before resuming the original phase.

    Returns:
        A fresh assessor session and the original red or green judgment consumer.

    """
    again: str = check_type(run.params()["again"], str)
    return reasoned(
        run,
        "acceptance-criteria-coverage-assessor",
        OutputContract(CONTRACTS / "build-suite-review.schema.json", "suiteReview"),
        "Assess this freshly rerun whole suite and current readiness evidence; choose pass when sound tests pass, "
        "naming the exact suite JSON evidence path as suiteEvidence; otherwise distinguish test defects, product work "
        "upstream readiness and environment failures. Never reuse the old judgment. When correctedText names "
        "corrected specification text, judge the tests by the corrected text: one that holds the old text is a "
        "test defect. When movedWork names work moved from this Task to another, a test of that work is a test "
        "defect, since the Task it moved to builds and tests it; work moved into this Task is its own product work.",
        followups=(_new(again, "Act on the fresh suite assessment", {"upstreamClassified": True}),),
    )


def _refactoring(run: StepRun) -> build_policy.Decision:
    """Decide whether the refactoring opportunity still needs a session.

    The accepted execution policy may omit it with its reason. Otherwise an accepted code review of
    this exact tree that approved with no improvement finding is the accepted assessment that no
    worthwhile refactoring exists.

    Returns:
        The decision.

    """
    decision: build_policy.Decision = build_policy.decide(run, "refactor")
    if decision.action == "omit":
        return decision
    view: AcceptedView = view_of(run)
    review: AcceptedArtifact | None = view.artifact("codeReview")
    tree: AcceptedArtifact | None = view.artifact(CODE_REVIEW_TREE)
    if review is None or tree is None or not _after(view, tree, review):
        return decision
    document: dict[str, JsonValue] = _document(run, "codeReview")
    findings: list[JsonValue] = check_type(document["findings"], list[JsonValue])
    clean: bool = document["approved"] is True and all(json_object(item)["severity"] == "note" for item in findings)
    if not clean or tree.value != build_policy.content_tree(run):
        return decision
    reason: str = "the accepted code review of this exact tree approved it with no improvement worth making"
    return build_policy.Decision("refactor", "reuse", reason, reused_from=review.step)


def _snapshot(run: StepRun) -> Completion:
    """Keep a recoverable Green tree before refactoring code or tests.

    Returns:
        The existing git utility's complete snapshot, or the decision that no refactoring session runs.

    """
    decision: build_policy.Decision = _refactoring(run)
    if decision.action != "run":
        return Completion(artifacts=(decision.artifact(),))
    workspace: Workspace = _workspace(run)
    try:
        checkpoint(run.tools, workspace, _message(run, f"feat(build): checkpoint {run.bead}"))
    except HookConfigurationError as blocked:
        build_hooks.configuration_held(run, blocked)
    except HookFailureError as failure:
        return build_hooks.correction(run, failure)
    snapshot: dict[str, JsonValue] = git_operation(
        run.tools,
        "build:refactor-snapshot",
        ["snapshot", "--tree", str(workspace.tree)],
    )
    return Completion(artifacts=(value_artifact("refactorSnapshot", check_type(snapshot["tree"], str)),))


def _refactor(run: StepRun) -> Completion:
    """Consider worthwhile architecture, code and suite improvements.

    Returns:
        A refactoring session, whose no-change result must explain why no improvement is warranted,
        or the decision that the opportunity is already satisfied.

    """
    decision: build_policy.Decision = _refactoring(run)
    if decision.action != "run":
        return Completion(artifacts=(decision.artifact(),))
    return reasoned(
        run,
        "code-refactoring-specialist",
        OutputContract(CONTRACTS / "build-implementation.schema.json", build_reported.REFACTOR_WORK),
        "Review and improve architecture conformance, code quality and tests while preserving required behavior",
    )


def _refactor_check(run: StepRun) -> Completion:
    """Keep successful refactoring and restore a regressing refactor to its Green snapshot.

    Missing work the refactoring reports is taken by this step again, after the suite is judged and
    any restoration is done, so the restoration never takes later work out.

    Returns:
        Suite evidence, or reused identical evidence when the refactoring changed nothing, and a
        restoration step when needed; no suite when no refactoring session ran. For a judged
        refactoring, the diagnosis of the missing work it reports.

    """
    if run.params().get(build_reported.JUDGED_PARAM) is True:
        return build_prerequisites.reported(run, build_reported.REFACTOR) or Completion()
    recorded: tuple[ValueArtifact, ...]
    additions: tuple[StepGroup, ...] = ()
    if latest(run, "refactorSnapshot") is None or latest(run, build_reported.REFACTOR_WORK) is None:
        recorded = (_refactoring(run).artifact(),)
    else:
        executed: dict[str, JsonValue] = _suite(run, "refactor")
        suite, checks = _verified(run, executed, "refactor-check")
        recorded = (
            value_artifact("refactorRun", suite),
            build_policy.suite_decision(executed, "refactor-check"),
            *_checked(checks),
        )
        if suite["exitCode"] != 0:
            additions = (
                StepGroup((_new("build:refactor-restore", "Restore the Green snapshot after regressing refactor"),)),
            )
        if build_reported.rows(run, build_reported.REFACTOR):
            additions = (*additions, StepGroup((build_reported.take_again(build_reported.REFACTOR),)))
    design: JsonValue = latest(run, "design")
    if isinstance(design, dict) and design.get("designSource") in {"bundle", "cds"}:
        additions = (
            *additions,
            StepGroup((_new("build:cds-audit", "Audit the changed UI against its design source"),)),
        )
    return Completion(artifacts=recorded, add=additions)


def _restore(run: StepRun) -> Completion:
    """Take the failed refactoring out of the worktree, then verify Green again.

    Everything else was committed before the refactoring, so its changes are the uncommitted
    product work. They are kept under a ref, its documentation edits stay, and a commit another
    Task of the Story made since stays as it is.

    Returns:
        The restoration evidence.

    A restored suite that fails is judged and handed to the specialist that owns the failure
    (:func:`_judged`); the build goes on to the final suite after that correction.

    """
    reason: str = "its suite failed after this refactoring"
    ref: str = build_tree.set_aside(run.tools, _workspace(run).tree, str(run.bead), reason, is_doc)
    restored: dict[str, JsonValue] = {"restored": True, "ref": ref}
    suite, checks = _verified(run, _suite(run, "restored"), "refactor-restore")
    if suite["exitCode"] != 0:
        judged: Completion = _judged(run, suite, "restoreFailure", (), "build:green-check")
        return Completion(artifacts=(value_artifact("refactorRestore", restored), *judged.artifacts), add=judged.add)
    return Completion(
        artifacts=(
            value_artifact("refactorRestore", restored),
            *_suite_artifacts("greenRun", suite, "refactor-restore"),
            *_checked(checks),
        ),
    )


def _final_review_covers(run: StepRun) -> bool:
    """Tell whether an accepted, approved final review covers the current tree.

    The presence of a final review alone is not enough: it covers the tree its enforcing check
    recorded, and only while that tree is unchanged. A journal planned before the execution policy
    existed has no build:execution-policy step and its enforcing check recorded no tree; there the
    accepted final review covers the tree as it did when that journal was planned, so a resumed
    journal does not replay a completed review.

    Returns:
        True when the latest final review was approved for exactly the current content tree, or a
        final review exists in a journal planned before the execution policy.

    """
    view: AcceptedView = view_of(run)
    review: AcceptedArtifact | None = view.artifact("finalCodeReview")
    if review is not None and not any(step.get("script") == "build:execution-policy" for step in view.steps()):
        return True
    tree: AcceptedArtifact | None = view.artifact(FINAL_REVIEW_TREE)
    if review is None or tree is None or not _after(view, tree, review):
        return False
    return tree.value == build_policy.content_tree(run)


def _final_suite(run: StepRun) -> Completion:
    """Require the complete repository suite and its deterministic checks to pass before the Task can commit.

    The final review is left out when the final suite passes and the other deterministic checks
    that stand in for it pass too (``build_gate``); a failing final suite goes to its judgment.
    Missing work that a session other than an implementer or the refactoring reports is taken
    first, so what its diagnosis changes is reviewed and tested here.

    Returns:
        Factual whole-suite evidence with the decision that no review was needed, the diagnosis of
        reported missing work, the independent final review it needs first, or, for a failing suite,
        its judgment, the correction by the specialist that owns the failure and the final suite
        again (:func:`_judged`).

    """
    integration: Completion | None = build_integrate.before(run, _again(run))
    if integration is not None:
        return integration
    missing: Completion | None = build_prerequisites.reported(run, build_reported.FINAL_SUITE)
    if missing is not None:
        return missing
    if not _final_review_covers(run):
        unreviewed: Completion | None = _final_suite_unreviewed(run)
        if unreviewed is not None:
            return unreviewed
        return reasoned(
            run,
            REVIEWER,
            OutputContract(CONTRACTS / "build-review.schema.json", "finalCodeReview"),
            "Review the resulting code and test diff for correctness, architecture and quality before final "
            "verification, and judge whether the verification evidence meets the acceptance criteria. "
            f"{build_policy.instruction(run)} A needed verification that was not carried out is a blocking "
            "finding. Accepted suite results whose evidenceKey names the current tree may be cited instead of "
            "being rerun",
            followups=(
                _new("build:final-review-checked", "Require the final code and test review to pass"),
                _new("build:final-suite-checked", "Run the final suite after independent code review"),
            ),
        )
    suite, checks = _verified(run, _suite(run, "final"), "final-suite")
    if suite["exitCode"] != 0:
        return _judged(
            run,
            suite,
            "finalFailure",
            (_new("build:final-suite", "Run the suite a final time after the correction"),),
            "build:final-suite",
        )
    build_policy.record_story_suite(run, suite)
    return Completion(artifacts=(*_suite_artifacts("finalRun", suite, "final-suite"), *_checked(checks)))


def _final_suite_unreviewed(run: StepRun) -> Completion | None:
    """Run the final suite first, and stand it in for the final review when every check passes.

    Returns:
        The passing final suite with the decision that no review was needed, the failing suite's
        judgment and correction, or None when the suite passes but another check fails or cannot
        decide, so the final review runs.

    """
    suite, checks = _verified(run, _suite(run, "final"), "final-suite")
    if suite["exitCode"] != 0:
        return _judged(
            run,
            suite,
            "finalFailure",
            (_new("build:final-suite", "Run the suite a final time after the correction"),),
            "build:final-suite",
        )
    reason: str | None = build_gate.passed(run, suite, "final-review", checks)
    if reason is None:
        return None
    build_policy.record_story_suite(run, suite)
    return Completion(
        artifacts=(
            *_suite_artifacts("finalRun", suite, "final-suite"),
            build_policy.Decision("final-review", "omit", reason).artifact(),
            *_checked(checks),
        ),
    )


def _final_review(run: StepRun) -> Completion:
    """Review final code and tests after a correction of the final review findings.

    Returns:
        An independent final review and its enforcing consumer.

    """
    return reasoned(
        run,
        REVIEWER,
        OutputContract(CONTRACTS / "build-review.schema.json", "finalCodeReview"),
        "Re-review the artifacts changed since your previous final review against its unresolved findings and "
        "the full contract; accepted unrelated work stays judged",
        followups=(_new("build:final-review-checked", "Require the corrected final code review to pass"),),
    )


def _final_review_checked(run: StepRun) -> Completion:
    """Correct the final review's findings within the allowance, and never stop on a finding.

    Findings owned by the contract or the tooling are carried at once; implementation, test and
    documentation findings are corrected. Findings still open when the correction allowance is
    spent are carried too, and the review then covers the current tree.

    Returns:
        Approval, approval with the carried findings recorded, or implementation and re-review steps.

    """
    review: dict[str, JsonValue] = _document(run, "finalCodeReview")
    required: list[JsonValue] = build_carried.required(check_type(review["findings"], list[JsonValue]))
    work: list[JsonValue] = build_carried.owned_here(required)
    build_corrections.record_findings(run, "finalCodeReview", required)
    missing: Completion | None = build_prerequisites.reported(run, build_reported.FINAL_REVIEW)
    if missing is not None:
        return missing
    covered: ValueArtifact = value_artifact(FINAL_REVIEW_TREE, build_policy.content_tree(run))
    if not work and (review["approved"] is True or required):
        recorded: tuple[ValueArtifact, ...] = (
            (build_carried.carry(run, "finalCodeReview", required, CARRY_REASON),) if required else ()
        )
        return Completion(artifacts=(covered, *recorded))
    if _count(run, "build:final-review-checked", "finalReviewCorrection") >= build_rounds() - 1:
        spent: tuple[ValueArtifact, ...] = (
            (build_carried.carry(run, "finalCodeReview", required, CARRY_REASON),) if required else ()
        )
        return Completion(artifacts=(covered, *spent))
    return Completion(
        artifacts=(value_artifact("finalReviewCorrection", review),),
        add=(
            StepGroup((
                _new(
                    "build:correct-findings",
                    "Resolve the final code review's implementation, test and documentation findings",
                    {"review": "finalCodeReview"},
                ),
                _new("build:final-review", "Independently review the final corrections"),
            )),
        ),
    )


def _message(run: StepRun, subject: str) -> str:
    """Write a checkpoint's message, naming every owner when the worktree holds the inseparable work of several Tasks.

    Returns:
        The subject alone, or with one ``Atw-Task`` trailer per owner.

    """
    holders: tuple[str, ...] = build_tree.owners(run.tools, _workspace(run).tree)
    if set(holders) <= {str(run.bead)}:
        return subject
    return "\n".join((subject, "", *(f"{build_tree.TASK_TRAILER}: {task}" for task in holders)))


def _commit(run: StepRun) -> Completion:
    """Use normal repository hooks when committing the completed Task, then correct the matrix from its code.

    Returns:
        The actual resulting HEAD, the step that makes the matrix follow the committed code and, for
        a release Task, the first step of its release; or the final suite and the commit again,
        after the integration of a Task that still needs work it depends on, or when a session
        reported missing work since the final suite.

    """
    again: tuple[NewStep, ...] = (
        _new(build_reported.FINAL_SUITE, "Test the Task as it will be committed"),
        _new("build:commit", "Commit the Task its final suite passed"),
    )
    integration: Completion | None = build_integrate.before(run, *again)
    if integration is not None:
        return integration
    if build_reported.reported_since_final_suite(run):
        return Completion(add=(StepGroup(again),))
    packages: Completion = build_packages.planned(run)
    bead: dict[str, JsonValue] = _object(run, "bead")
    title: str = check_type(bead.get("title") or run.bead, str)
    try:
        commit: str = checkpoint(run.tools, _workspace(run), _message(run, f"feat(build): {run.bead} {title}"))
    except HookConfigurationError as blocked:
        build_hooks.configuration_held(run, blocked)
    except HookFailureError as failure:
        return build_hooks.correction(run, failure)
    tree: Path = _workspace(run).tree
    build_integration.keep(run.tools, tree, str(run.bead), commit)
    build_tree.record_owners(run.tools, tree, [])
    return Completion(
        artifacts=(
            value_artifact("commit", commit),
            *build_checks.template_pass(run, commit),
            value_artifact("executionSummary", build_policy.summary(run)),
            *packages.artifacts,
        ),
        add=(
            StepGroup((
                _new(build_follow.STAGE, "Record in the matrix what the Task's code uses"),
                *([build_release.first_step()] if build_release.package_of(run.context) else []),
            )),
        ),
    )


def _registry() -> Registry:
    """Register the code of every build script key.

    Returns:
        A registry isolated from elaboration and deploy.

    """
    registry: Registry = Registry()
    attach_reviews(registry)
    attach(registry, PLUGIN)
    handlers = {
        "build:workspace": _workspace_step,
        "build:execution-policy": build_policy.author,
        "build:execution-policy-checked": build_policy.checked,
        "build:baseline": _baseline,
        "build:baseline-resolved": _resolved_baseline,
        "build:plan-tests": _plan_tests,
        "build:red-write": _tests,
        "build:tests-authored": _tests_authored,
        "build:red-check": _red_check,
        "build:suite-reviewed": _suite_reviewed,
        "build:select-implementers": _select_implementers,
        "build:code-reviewed": _code_reviewed,
        "build:audit-reviewed": _audit_reviewed,
        "build:plan-code": _plan_code,
        "build:implementation-recheck": _implementation_recheck,
        "build:prerequisites-diagnosed": build_prerequisites.diagnosed,
        **build_correction_wait.HANDLERS,
        "build:prerequisites-rediagnose": _prerequisites_rediagnose,
        "build:prerequisites-suite": _prerequisites_suite,
        "build:prerequisites-assess": _prerequisites_assess,
        "build:implement": _implement,
        "build:green-check": _green_check,
        "build:green-reviewed": _green_reviewed,
        "build:refactor-snapshot": _snapshot,
        "build:refactor": _refactor,
        "build:refactor-check": _refactor_check,
        "build:refactor-restore": _restore,
        "build:final-suite": _final_suite,
        "build:final-suite-checked": _final_suite,
        "build:final-review": _final_review,
        "build:final-review-checked": _final_review_checked,
        "build:commit": _commit,
        build_hooks.FIX_STAGE: build_hooks.fix,
        **build_lint_fix.HANDLERS,
        **build_hook_spec.HANDLERS,
        build_follow.STAGE: build_follow.follow,
        **build_integrate.HANDLERS,
        **build_packages.HANDLERS,
        **build_release.HANDLERS,
        **release_publish.HANDLERS,
        **build_repository_setup.HANDLERS,
        **build_delivery.HANDLERS,
    }
    for key, handler in handlers.items():
        registry.script_step(key)(handler)
    return registry


def run(context: RunContext) -> dict[str, JsonValue]:
    """Run one Task's build: the steps its journal holds that are not done, then each up-front step it reaches.

    The journal records only the steps that ran and the steps a result added. A step not done
    whose kind the build no longer has is taken out first (``pipeline_steps.retired_steps``).
    The next step is the journal's first step not done; when none is left, the build's next
    up-front step is added (``pipeline_steps.plan_next``), and after the last one a release
    Task's release.

    Args:
        context: The driver's validated dispatch context.

    Returns:
        The build handback assembled from journal evidence.

    Raises:
        TypeError: The context or journal arguments violate the shared contract.

    """
    if not isinstance(context, RunContext):
        message: str = "Task build requires RunContext"
        raise TypeError(message)
    given: dict[str, JsonValue] = json_object(context.args["journal"])
    path: Path = Path(check_type(given["path"], str))
    agents: AgentRunner = AgentRunner(context)
    tools: Tools = Tools(context.work / "build-evidence")
    pipeline_steps.open_journal(path.parent, BeadId(context.bead), BEAD_TYPE_TASK)
    if pipeline_steps.retired_steps(step_journal.read_journal(path)):
        step_journal.update_journal(path, _drop_retired)
    runner: JournalRunner = JournalRunner(path, agents, tools, _registry())
    require_handled(step_journal.read_journal(path), runner.registry)
    lock: build_tree.WorktreeLock = build_tree.WorktreeLock()
    while True:
        journal = step_journal.read_journal(path)
        next_step: Step | None = step_journal.next_step(journal)
        held: dict[str, JsonValue] | None = _waiting(context, path, journal, tools)
        if held is not None:
            return held
        if next_step is not None and not lock.held:
            _use_worktree(tools, path, next_step, lock)
        ran: dict[str, JsonValue] | bool = _run_next(runner, context, path)
        if isinstance(ran, dict):
            return ran
        if not ran and not _planned_next(path) and not _release_planned(context, path):
            break
    return _built(context, path)


def _drop_retired(journal: Journal) -> None:
    """Take out each step not done whose kind the build no longer has, with the steps below it."""
    step_journal.remove_steps(journal, pipeline_steps.retired_steps(journal), step_journal.timestamp())


def _planned_next(path: Path) -> bool:
    """Add the build's next up-front step once no step of the journal is left to run.

    Returns:
        True when a step was added; False when the journal holds the last up-front step.

    """
    added: list[Step] = step_journal.update_journal(
        path,
        lambda held: pipeline_steps.plan_next(held, step_journal.timestamp()),
    )
    return bool(added)


def _waiting(
    context: RunContext,
    path: Path,
    journal: Journal,
    tools: Tools,
) -> dict[str, JsonValue] | None:
    """Give the build slot back while the journal's next step waits.

    Returns:
        The handback of a wait for what the Task needs, or for a release pull request; None when the
        next step can run.

    """
    return build_correction_wait.waiting(context, path, journal, tools) or build_release.waiting(
        context,
        path,
        journal,
        tools,
    )


def _built(context: RunContext, path: Path) -> dict[str, JsonValue]:
    """Assemble the handback of a Task whose every step is done.

    Returns:
        The success; a release Task's carries the proof of its release.

    """
    journal = step_journal.read_journal(path)
    release: PackageRelease | None = release_proof.recorded(path.parent, context.bead)
    artifacts: dict[str, JsonValue] = {
        artifact["name"]: artifact["value"] if artifact["kind"] == "value" else artifact["path"]
        for step in step_journal.steps_in_order(journal)
        for artifact in step["artifacts"]
        if step["status"] == "done"
    }
    carried: list[JsonValue] = build_carried.collected(
        [step for step in step_journal.steps_in_order(journal) if step["status"] == "done"],
    )
    headline: str = f"{context.bead} built with its whole suite passing"
    if release is not None:
        headline += f"; {release['distribution']} {release['version']} is published and holds its code"
    if carried:
        headline += f"; {len(carried)} review finding(s) carried for their owners"
    return {
        "ok": True,
        "stage": "committed",
        "beadId": context.bead,
        "headline": headline,
        "carriedFindings": carried,
        "detailPath": str(path),
        "sessions": json_object({"sessions": context.sessions})["sessions"],
        "worktree": artifacts.get("worktree"),
        "branch": artifacts.get("branch"),
        "commit": artifacts.get("commit"),
        "suite": artifacts.get("finalRun"),
        **({} if release is None else {"packageRelease": json_object(release)}),
    }


def _release_planned(context: RunContext, path: Path) -> bool:
    """Plan the release of a release Task whose steps are all done without one.

    Its build was committed before it was named the release Task, or before releases were part of the build.

    Returns:
        True when the release was planned; False when the Task releases nothing or its release is proved.

    """
    if not build_release.package_of(context) or release_proof.recorded(path.parent, context.bead) is not None:
        return False
    plan: StepPlan = pipeline_steps.step_plan(PIPELINE_BUILD, build_release.BRANCH_STAGE)
    step_journal.update_journal(
        path,
        lambda held: step_journal.add_steps(held, [plan], step_journal.timestamp()),
    )
    return True


def _use_worktree(tools: Tools, path: Path, next_step: Step, lock: build_tree.WorktreeLock) -> None:
    """Take the Story worktree for this dispatch, and plan ``build:integrate`` first when its work must be settled.

    Nothing happens before the journal records a worktree, and nothing once the Task is released: a
    release uses a worktree of its own. ``StepError`` propagates when another process uses the
    worktree; its cause is transient, so it is never the Task's failure.

    Args:
        tools: The command boundary.
        path: The Task's journal.
        next_step: The journal's next step.
        lock: This dispatch's hold on its worktree, taken here.

    """
    journal: Journal = step_journal.read_journal(path)
    recorded: list[str] = [
        artifact["path"]
        for step in step_journal.steps_in_order(journal)
        if step["status"] == "done"
        for artifact in step["artifacts"]
        if artifact["kind"] == "directory" and artifact["name"] == "worktree"
    ]
    if not recorded or _releasing(journal, next_step):
        return
    tree: Path = Path(recorded[-1])
    lock.take(tools, tree)
    planned: bool = next_step.get("script") in build_integrate.HANDLERS
    if not build_integrate.needed(tools, tree, str(journal["bead"])) or planned:
        return
    plan = pipeline_steps.step_plan(
        PIPELINE_BUILD,
        build_integrate.STAGE,
        None,
        purpose="Settle the worktree's uncommitted work before this Task's next step uses it",
    )

    step_journal.update_journal(
        path,
        lambda held: step_journal.add_steps_before(held, [plan], step_journal.timestamp(), next_step["id"]),
    )


def _releasing(journal: Journal, next_step: Step) -> bool:
    """Tell whether a journal's next step belongs to the release that follows its commit.

    Returns:
        True from the first release step on.

    """
    return next_step.get("script") == build_release.BRANCH_STAGE or any(
        step.get("script") == build_release.BRANCH_STAGE and step["status"] == "done"
        for step in step_journal.steps_in_order(journal)
    )


def _run_next(runner: JournalRunner, context: RunContext, path: Path) -> dict[str, JsonValue] | bool:
    """Run the journal's next step, or hand the Task back when the step cannot go on yet.

    Returns:
        The handback of a Task that waits for other Tasks or is held until something changes, else
        whether a step ran.

    """
    try:
        return runner.run_next()
    except build_hooks.TaskHeldError as stopped:
        return build_hooks.held_handback(context, path, stopped)
