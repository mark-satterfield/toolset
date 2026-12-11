"""The deterministic checks a passing suite must also pass before a Task commits.

After the whole suite passes (``build:green-check``, ``build:red-check`` once implementers have
worked on the Task, ``build:refactor-check``, ``build:refactor-restore`` and the final suite), the
build runs the repository's declared lint task
(``task lint``: its lint, format and type checks, cdk-nag included), the repository's commit hooks on
the Task's changed product paths (``pre-commit run --files <paths>``, kind ``hooks``: every rule the
commit enforces, so no finding first appears at commit), a dry run (``task --dry``) of every delivery
entry point the repository's type requires and of every optional one it declares (``build_delivery``: a
missing or broken one is the Task's own work) and, for every Task whatever its type or labels, a real
``cdk synth --profile $ATW_DEPLOY_ENV --context env=$ATW_DEPLOY_ENV`` of every CDK app the repository
declares (:func:`cdk_apps`), each followed by the repository's template check
(``.code-checks/template_check.py`` on the synthesized assembly, kind ``template-check``: EC2 security
group texts and cfn-lint errors AWS refuses only at deploy): the environment's name is also the AWS
profile the CDK CLI resolves the app's account and region from. Any change can alter what an app
synthesizes, and a defect already on the integration branch that the Task did not write fails the
deploy all the same, so a failing synth or template check is the Task's own work: the build routes it
to the CDK implementer, never to a correction record. At the final suite only, the coverage gate
(``build_coverage``: ``task coverage`` and its report, at least 80% of the whole repository) runs last
when the repository declares a ``coverage`` task; coverage below it goes to the unit test writer. A
repository that declares none yet is not measured: the checks record that as a note and pass.

When every check passes, the build runs the Story deploy's SSM check (:func:`parameter_wait`, the
driver's ``storydeploy.build_parameter_wait``; a release's checks skip it, because a release deploys
nothing): the SSM parameters the root CDK app's synthesized stacks read, or those the ``deploy``
task's dry run names literally when the repository has no root app. A parameter AWS dev lacks that
another repository publishes, while every producer of it is being deployed now or waits for its own
producers, holds the Task (``build_waits.parameters_held``): it waits for the producer, no failure and
no correction. The driver ends that hold when AWS dev holds one of the parameters or where a producer
stands changes: its deploy ends, its own wait ends, its develop branch moves or a Story of it deploys.
Every other missing parameter is the Story deploy's SSM check's, so the build does not wait for it: a
due producer is deployed there, a producer whose deploy from the same inputs failed is fixed there by
the deploy lane, and a producer that deployed and verified yet left the parameter missing, or a parameter
no other repository publishes, is corrected from there.

The hooks check runs when the worktree holds a committed ``.pre-commit-config.yaml`` and the Task
changed product paths; when every failed hook only changed the files it checked, it runs once more
on the fixed files. A non-zero exit stands in for the suite as the failing result, with ``findings``,
the complete findings file (``build_findings``), and ``unrunnable``, whether the checker could not
run. A failing lint or hooks check goes to ``build_lint_fix`` with no judgment; any other goes
through the failing-suite correction loop to the specialist that owns it, and when that loop's
rounds are spent the Task is held, never committed. :func:`run_lint` runs the declared lint task
alone, so ``build:tests-authored`` can hand a test writer the findings in its own test files. A
failing check is never carried as a review finding. With ``ATW_DEPLOY_ENV`` unset the synth check of a
repository with a CDK app fails with ``LANE_WIDE_CAUSE``: the build never guesses an environment, and
every such Task of the lane meets the same unset variable, so the driver stops the lane instead of
retrying it Task by Task. A malformed
``.code-checks/checks.json`` is a ``tooling-finding`` (``build_carried.record_tooling``) as well as the step's failure.

When the Task commits a tree on which the template check passed, ``build:commit`` records the commit and
the synth environment (:func:`template_pass`, value ``templateCheckPassed``), so the Story deploy skips
its own template check on that same commit and environment.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from driver_surface_types import DEPLOY_ENV_ENV
from typeguard import CollectionCheckStrategy, check_type

from orchestrator.core import driver_contracts
from orchestrator.core.handback_contract import LANE_WIDE_CAUSE, OTHER_CAUSE, ParameterHold
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import (
    build_carried,
    build_coverage,
    build_delivery,
    build_findings,
    build_policy,
    build_waits,
)
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.build_state import argument_object, workspace_of
from orchestrator.flows.build_suite import SuiteResult, declared_task, run_suite
from orchestrator.flows.build_workspace import CHECKPOINT_STAGE, HOOK_CONFIGURATION, classify_tooling_paths

if TYPE_CHECKING:
    from collections.abc import Mapping

    from step_journal_contract import ValueArtifact

    from orchestrator.core.journal_steps import StepRun

CHECKS: Final = "deterministicChecks"
"""The value artifact recording the checks that passed on a content tree, and the identity they ran for."""
LINT_TASK: Final = "lint"
"""The repository task that runs its lint, format and type checks (polyrepo ``checks-sync`` writes it)."""
LINT_CHECK: Final = "lint"
HOOKS_CHECK: Final = "hooks"
"""The repository's commit hooks run on the Task's changed product paths before any commit."""
SYNTH_CHECK: Final = "cdk-synth"
TEMPLATE_CHECK: Final = "template-check"
"""The repository's check of a synthesized assembly for what AWS refuses only at deploy."""
TEMPLATE_SCRIPT: Final = Path(".code-checks") / "template_check.py"
TEMPLATE_PASSED: Final = "templateCheckPassed"
"""The value ``build:commit`` records when the template check passed on the committed tree: commit and environment."""
ASSEMBLY_KINDS: Final = frozenset({SYNTH_CHECK, TEMPLATE_CHECK})
"""The checks of a CDK app's synthesized assembly, whose failures the CDK implementer corrects."""
FINDINGS_FILE: Final = "findings.json"
LINT_KINDS: Final = frozenset({LINT_CHECK, HOOKS_CHECK})
"""The checks whose findings the lint finding fixer fixes (``build_lint_fix``)."""
CDK_JSON: Final = "cdk.json"
CHECKS_JSON: Final = Path(".code-checks") / "checks.json"
CDK_APPS_KEY: Final = "cdk_apps"
RELEASE_STAGE: Final = "release-checks"
"""The stage of a release's checks, which skip the deploy's SSM check: a release deploys nothing."""


class ParameterWait(ParameterHold):
    """The driver's answer that a Task's build waits for SSM parameters, with what it waits for in words."""

    headline: str


@dataclass(frozen=True, slots=True)
class Check:
    """One deterministic check: its kind, command and the folder it runs in."""

    kind: str
    command: str
    folder: Path


@dataclass(frozen=True, slots=True)
class Checks:
    """The outcome of the deterministic checks on one content tree."""

    identity: dict[str, JsonValue]
    commands: tuple[str, ...]
    lint_declared: bool
    failure: dict[str, JsonValue] | None
    notes: tuple[str, ...] = ()

    def artifacts(self) -> tuple[ValueArtifact, ...]:
        """Record the checks that passed, so a later step on the same identity reuses them.

        Returns:
            The ``deterministicChecks`` artifact when every check passed, otherwise nothing.

        """
        if self.failure is not None:
            return ()
        record: dict[str, JsonValue] = {
            "identity": self.identity,
            "commands": list(self.commands),
            "lintDeclared": self.lint_declared,
            "notes": list(self.notes),
        }
        return (value_artifact(CHECKS, record),)


def infrastructure(run: StepRun) -> bool:
    """Tell whether the Task is infrastructure work: its type or a label is in the infrastructure vocabulary.

    Returns:
        True for an infrastructure Task.

    """
    bead: dict[str, JsonValue] = argument_object(run, "bead")
    vocabulary: dict[str, JsonValue] = argument_object(run, "infraVocabulary")
    labels: list[str] = check_type(bead.get("labels", []), list[str])
    types: list[str] = check_type(vocabulary["types"], list[str])
    infrastructure_labels: list[str] = check_type(vocabulary["labels"], list[str])
    return bead.get("type") in types or bool(set(labels) & set(infrastructure_labels))


def _malformed(run: StepRun, declaration: Path, problem: str) -> tuple[str]:
    """Record a malformed checks declaration as a tooling finding.

    Returns:
        The step failure's evidence: the problem.

    """
    build_carried.record_tooling(run, str(CHECKS_JSON), problem, (str(declaration),))
    return (problem,)


def cdk_apps(run: StepRun, tree: Path) -> list[Path]:
    """Name the ``cdk.json`` of every CDK app the repository declares.

    Args:
        run: The step that runs the checks, for attribution of a malformed declaration.
        tree: The repository worktree.

    Returns:
        The apps ``.code-checks/checks.json`` lists under ``cdk_apps``, otherwise the root
        ``cdk.json`` when it exists, otherwise none.

    Raises:
        StepError: ``checks.json`` is not JSON or its ``cdk_apps`` is not a list of paths; a
            ``tooling-finding`` names it.

    """
    declaration: Path = tree / CHECKS_JSON
    if not declaration.is_file():
        return [tree / CDK_JSON] if (tree / CDK_JSON).is_file() else []
    try:
        declared: object = json_object(json.loads(declaration.read_text(encoding="utf-8"))).get(CDK_APPS_KEY)
    except (json.JSONDecodeError, TypeError) as error:
        stage: str = str(run.step["script"])
        raise StepError(
            stage,
            OTHER_CAUSE,
            _malformed(run, declaration, f"{declaration} is not a JSON object: {error}"),
        ) from error
    if declared is None:
        return [tree / CDK_JSON] if (tree / CDK_JSON).is_file() else []
    if not isinstance(declared, list) or not all(isinstance(app, str) for app in declared):
        problem: str = f"{declaration}: {CDK_APPS_KEY} is not a list of cdk.json paths"
        raise StepError(str(run.step["script"]), OTHER_CAUSE, _malformed(run, declaration, problem))
    return [tree / app for app in declared if isinstance(app, str)]


def _hooks(run: StepRun, tree: Path) -> list[Check]:
    """Plan the commit hooks on the Task's changed product paths.

    Returns:
        ``pre-commit run --files <paths>`` when the worktree holds a hook configuration that HEAD holds
        unchanged and the Task changed product paths that exist; otherwise nothing (an uncommitted hook
        configuration holds the Task at its commit instead).

    """
    if not (tree / HOOK_CONFIGURATION).is_file():
        return []
    changed: str = run.tools.git(
        tree,
        ["status", "--porcelain=v1", "--", f":(literal){HOOK_CONFIGURATION}"],
        stage=CHECKPOINT_STAGE,
    ).stdout
    if changed.strip():
        return []
    paths: list[str] = [path for path in classify_tooling_paths(run.tools, tree).product if (tree / path).is_file()]
    if not paths:
        return []
    return [Check(HOOKS_CHECK, f"pre-commit run --files {shlex.join(paths)}", tree)]


def _assembly_checks(tree: Path, app: Path, environment: str, output: Path) -> list[Check]:
    """Plan the synth of one CDK app and the template check of its assembly.

    Returns:
        The synth check, then the template check when the repository holds ``.code-checks/template_check.py``.

    """
    synth: Check = Check(SYNTH_CHECK, synth_command(environment, output), app.parent)
    script: Path = tree / TEMPLATE_SCRIPT
    if not script.is_file():
        return [synth]
    command: str = shlex.join([sys.executable, str(script), str(output)])
    return [synth, Check(TEMPLATE_CHECK, command, tree)]


def synth_command(environment: str, output: Path) -> str:
    """Build the synth check's command for one app.

    Returns:
        ``cdk synth --profile <environment> --context env=<environment> --quiet --output <output>``,
        quoted for the shell.

    """
    named: str = shlex.quote(environment)
    return f"cdk synth --profile {named} --context env={named} --quiet --output {shlex.quote(str(output))}"


def _assemblies(run: StepRun, stage: str) -> Path:
    """Name the folder the CDK apps of one stage's checks are synthesized into, one subfolder per app.

    Returns:
        The folder, beside the step's other evidence.

    """
    return run.context.work / "build" / str(run.step["id"]) / f"{stage}-cdk-out"


def _delivery(name: str, tree: Path) -> list[Check]:
    """Plan the dry run of each delivery entry point the repository must, or optionally does, declare.

    Returns:
        One dry run per entry point the repository's type requires, then one per optional entry point
        its Taskfile declares.

    """
    declared: list[str] = [task for task in build_delivery.optional(name, tree) if declared_task(tree, task)]
    entries: tuple[str, ...] = (*build_delivery.required(name, tree), *declared)
    return [Check(f"{build_delivery.CHECK_PREFIX}{task}", f"task --dry {task}", tree) for task in entries]


def _measured(name: str, tree: Path, stage: str) -> bool:
    """Tell whether this stage measures the repository's coverage when it declares a ``coverage`` task.

    Returns:
        True at the final suite for every repository type that may declare one (every type but the
        system test repository's and those that deliver nothing).

    """
    return stage == build_coverage.STAGE and build_delivery.COVERAGE in build_delivery.optional(name, tree)


def _notes(name: str, tree: Path, stage: str, planned: list[Check]) -> tuple[str, ...]:
    """State what the checks did not measure because the repository does not declare its task yet.

    Returns:
        :data:`build_coverage.NO_TASK` when this stage measures coverage and no coverage gate was
        planned, otherwise nothing.

    """
    gate: bool = any(check.kind == build_coverage.COVERAGE_CHECK for check in planned)
    return (build_coverage.NO_TASK,) if _measured(name, tree, stage) and not gate else ()


def _planned(run: StepRun, stage: str, apps: list[Path], environment: str) -> list[Check]:
    """Plan the deterministic checks of the current worktree.

    Returns:
        The lint check when the repository declares it, the hooks check, one dry run per delivery
        entry point the repository's type requires and per optional one it declares, for each CDK
        app its synth check and its template check, then at the final suite the coverage gate when
        the repository's type may measure coverage and its Taskfile declares ``coverage``.

    Raises:
        StepError: The repository has CDK apps to synthesize and ``ATW_DEPLOY_ENV`` is unset (cause
            ``LANE_WIDE_CAUSE``).

    """
    tree: Path = workspace_of(run).tree
    lint: str | None = declared_task(tree, LINT_TASK)
    planned: list[Check] = [Check(LINT_CHECK, lint, tree)] if lint is not None else []
    planned.extend(_hooks(run, tree))
    name: str = build_delivery.repository_name(tree, str(run.step["script"]))
    planned.extend(_delivery(name, tree))
    if apps and not environment:
        detail: str = (
            f"{DEPLOY_ENV_ENV} is unset, so the CDK synth check cannot name the environment it targets "
            f"(cdk synth --profile <name> --context env=<name>); the build never guesses one"
        )
        raise StepError(str(run.step["script"]), LANE_WIDE_CAUSE, (detail,))
    scratch: Path = _assemblies(run, stage)
    planned.extend(
        check
        for index, app in enumerate(apps)
        for check in _assembly_checks(tree, app, environment, scratch / str(index))
    )
    coverage: str | None = declared_task(tree, build_coverage.COVERAGE_TASK) if _measured(name, tree, stage) else None
    planned.extend([Check(build_coverage.COVERAGE_CHECK, coverage, tree)] if coverage is not None else [])
    return planned


def _executed(run: StepRun, stage: str, index: int, check: Check) -> SuiteResult:
    """Run one deterministic check through the suite runner, keeping its full output as evidence.

    A hooks check whose every failed hook only changed the files it checked runs once more on the
    fixed files.

    Returns:
        The check's factual result.

    """
    folder: Path = run.context.work / "build" / str(run.step["id"])
    ran: SuiteResult = run_suite(
        run.tools,
        check.folder,
        check.command,
        folder / f"{stage}-{check.kind}-{index}.json",
        str(run.step["script"]),
    )
    blocks: list[build_findings.HookBlock] = (
        build_findings.failed_hooks(f"{ran.stdout}\n{ran.stderr}") if check.kind == HOOKS_CHECK else []
    )
    if check.kind == build_coverage.COVERAGE_CHECK:
        return build_coverage.judged(ran, check.folder)
    if ran.exit_code == 0 or not blocks or not all(block.auto_fixed for block in blocks):
        return ran
    again: Path = folder / f"{stage}-{check.kind}-{index}-again.json"
    return run_suite(run.tools, check.folder, check.command, again, str(run.step["script"]))


def findings_of(check: str, result: SuiteResult) -> tuple[build_findings.Finding, ...]:
    """Read every finding of a failing check's output.

    Returns:
        The hooks' findings for the hooks check, otherwise the check's (``build_findings``).

    """
    output: str = f"{result.stdout}\n{result.stderr}"
    return build_findings.parse_hooks(output) if check == HOOKS_CHECK else build_findings.parse_check(check, output)


def _failure(
    run: StepRun,
    stage: str,
    failed: tuple[Check, SuiteResult],
    tree_identity: JsonValue,
) -> dict[str, JsonValue]:
    """State the first failing check as the suite-shaped result that stands in for the suite.

    Returns:
        The check's result with ``check``, ``tree``, ``findings`` (the complete findings file) and
        ``unrunnable`` (whether the checker could not run).

    """
    check, result = failed
    findings: tuple[build_findings.Finding, ...] = findings_of(check.kind, result)
    path: Path = run.context.work / "build" / str(run.step["id"]) / f"{stage}-{check.kind}-{FINDINGS_FILE}"
    build_findings.write(path, findings, str(result.evidence))
    unrunnable: bool = build_findings.unrunnable(result.exit_code, f"{result.stdout}\n{result.stderr}", findings)
    return {
        **result.document(),
        "check": check.kind,
        "tree": tree_identity,
        "findings": str(path),
        "unrunnable": unrunnable,
    }


def parameter_wait(run: StepRun, stage: str, apps: list[Path]) -> None:
    """Run the Story deploy's SSM check on the Task's worktree, holding the Task while it waits for a producer.

    The reads are the deploy's: the stacks of the root CDK app, synthesized by this stage's synth
    check, otherwise the repository's ``deploy`` task. ``TaskHeldError`` propagates from
    ``build_waits.parameters_held`` while AWS dev lacks a parameter another repository publishes and
    every producer of it is being deployed now or waits for its own producers.

    Args:
        run: The step whose checks all passed.
        stage: The verifying stage, whose synth check wrote the assemblies.
        apps: The CDK apps the checks synthesized, in order.

    Raises:
        StepError: AWS dev, the matrix, a producer's develop branch or the dry run could not be read.

    """
    tree: Path = workspace_of(run).tree
    root: Path = tree / CDK_JSON
    assembly: Path | None = _assemblies(run, stage) / str(apps.index(root)) if root in apps else None
    deploy: str | None = None if root.is_file() else declared_task(tree, build_delivery.DEPLOY)
    commands: list[str] = [deploy] if deploy is not None else []
    if assembly is None and not commands:
        return
    script: str = str(run.step["script"])
    try:
        found: Mapping[str, object] | None = driver_contracts.build_parameter_wait(
            tree,
            build_delivery.repository_name(tree, script),
            assembly,
            commands,
        )
    except driver_contracts.DriverOperationError as error:
        raise StepError(script, OTHER_CAUSE, (str(error),)) from error
    if found is None:
        return
    wait: ParameterWait = check_type(
        dict(found),
        ParameterWait,
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    held: ParameterHold = {"parameters": wait["parameters"], "producers": wait["producers"], "state": wait["state"]}
    build_waits.parameters_held(run, wait["headline"], held)


def _reused(prior: JsonValue, identity: dict[str, JsonValue]) -> Checks | None:
    """Reuse the checks that passed on the same identity.

    Returns:
        The recorded checks when ``prior`` ran for ``identity``, otherwise None.

    """
    if not isinstance(prior, dict) or prior.get("identity") != identity:
        return None
    commands: list[str] = check_type(prior["commands"], list[str])
    notes: list[str] = check_type(prior.get("notes", []), list[str])
    return Checks(identity, tuple(commands), prior.get("lintDeclared") is True, None, tuple(notes))


def run_checks(run: StepRun, stage: str) -> Checks:
    """Run the deterministic checks on the current content tree, or reuse the ones that passed on it.

    Args:
        run: The step that verifies a passing suite.
        stage: The verifying stage, for the evidence file names.

    Returns:
        The checks, with the first failing check's suite-shaped result as ``failure``.

    ``TaskHeldError`` propagates from :func:`parameter_wait` when every check passed and the
    repository's deploy waits for another repository's SSM parameters.

    """
    environment: str = os.environ.get(DEPLOY_ENV_ENV, "").strip()
    tree: Path = workspace_of(run).tree
    name: str = build_delivery.repository_name(tree, str(run.step["script"]))
    needed: tuple[str, ...] = build_delivery.required(name, tree)
    identity: dict[str, JsonValue] = {
        "tree": build_policy.content_tree(run),
        "environment": environment,
        "delivery": list(needed),
        "coverage": stage == build_coverage.STAGE,
    }
    reused: Checks | None = _reused(latest(run, CHECKS), identity)
    if reused is not None:
        return reused
    apps: list[Path] = cdk_apps(run, tree)
    planned: list[Check] = _planned(run, stage, apps, environment)
    outcomes = ((check, _executed(run, stage, index, check)) for index, check in enumerate(planned))
    failed: tuple[Check, SuiteResult] | None = next(
        ((check, result) for check, result in outcomes if result.exit_code != 0),
        None,
    )
    lint_declared: bool = any(check.kind == LINT_CHECK for check in planned)
    passed: tuple[str, ...] = tuple(check.command for check in planned)
    if failed is None:
        if stage != RELEASE_STAGE:
            parameter_wait(run, stage, apps)
        return Checks(identity, passed, lint_declared, None, _notes(name, tree, stage, planned))
    failure: dict[str, JsonValue] = _failure(run, stage, failed, identity["tree"])
    if failed[0].kind.startswith(build_delivery.CHECK_PREFIX):
        absent: tuple[str, ...] = build_delivery.missing(tree, needed, str(run.step["script"]))
        failure["missingEntryPoints"] = list(absent)
    return Checks(identity, passed, lint_declared, failure, _notes(name, tree, stage, planned))


def _template_identity(prior: JsonValue) -> dict[str, JsonValue] | None:
    """Read the identity of recorded checks that ran the template check.

    Returns:
        The checks' identity when they include the template check, otherwise None.

    """
    if not isinstance(prior, dict):
        return None
    identity: JsonValue = prior.get("identity")
    commands: JsonValue = prior.get("commands")
    if not isinstance(identity, dict) or not isinstance(commands, list):
        return None
    ran: bool = any(isinstance(command, str) and str(TEMPLATE_SCRIPT) in command for command in commands)
    return identity if ran else None


def template_pass(run: StepRun, commit: str) -> tuple[ValueArtifact, ...]:
    """Record the commit the template check passed on, with the synth environment it ran for.

    Args:
        run: The step that committed the Task.
        commit: The commit it made.

    Returns:
        ``templateCheckPassed`` (``commit``, ``environment``) when the latest passing checks ran the
        template check on exactly the committed tree, otherwise nothing.

    """
    identity: dict[str, JsonValue] | None = _template_identity(latest(run, CHECKS))
    if identity is None:
        return ()
    tree: Path = workspace_of(run).tree
    committed: str = run.tools.git(tree, ["rev-parse", f"{commit}^{{tree}}"], stage=CHECKPOINT_STAGE).stdout.strip()
    if identity.get("tree") != committed:
        return ()
    return (value_artifact(TEMPLATE_PASSED, {"commit": commit, "environment": identity.get("environment")}),)


def run_lint(run: StepRun, stage: str) -> dict[str, JsonValue] | None:
    """Run only the repository's declared lint task on the current worktree.

    Args:
        run: The step that checks a test author's files.
        stage: The checking stage, for the evidence file names.

    Returns:
        The failing lint check's suite-shaped result (``check``, ``findings``, ``unrunnable``), or None
        when it passes or the repository declares no lint task.

    """
    tree: Path = workspace_of(run).tree
    lint: str | None = declared_task(tree, LINT_TASK)
    if lint is None:
        return None
    check: Check = Check(LINT_CHECK, lint, tree)
    result: SuiteResult = _executed(run, stage, 0, check)
    if result.exit_code == 0:
        return None
    return _failure(run, stage, (check, result), build_policy.content_tree(run))
