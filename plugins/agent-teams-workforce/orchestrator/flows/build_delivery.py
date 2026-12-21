"""The delivery entry points a Task's repository must declare, added as the Task's own work when it lacks one.

A repository's type is the suffix of its name, the naming convention's single source: ``-service``,
``-infra``, ``-lib``, ``-web``, ``-mobile``, ``-extension``, ``-assets`` and ``-docs``; the control
repository has none. Its name is that of its main repository folder (the folder holding the worktree's
git-common-dir), never the worktree's folder name nor the git remote. Each type delivers through the
Taskfile tasks :data:`ENTRY_POINTS` names, and a library also deploys when it has a root ``cdk.json`` (a
Lambda layer). The ``coverage`` and ``test:deployment`` tasks are optional (:data:`OPTIONAL_ENTRY_POINTS`):
the pipeline runs them when a repository declares them, and a repository that does not declare them yet
is not failed for it. The repository's Taskfile is the one source of its commands, read with ``task
--list-all --json`` (``declaredtasks``).

Before Red, ``build:delivery-entry-points`` adds each missing required entry point to the Task's work:
the deploy of a CDK repository goes to ``cdk-stack-author``, a library's publish to
``python-library-implementer``, and every other entry point to the specialist the implementation lead
selects. A repository that declares them all adds no work. The deterministic checks (``build_checks``)
then dry-run every required entry point, and every optional one the repository declares, on each
passing suite, so the Task does not commit until they all exist and compile; a failing one returns here
through the build's correction loop, where a failing coverage task goes to ``tdd-unit-test-generator``
and a failing deployment validation task to ``smoke-test-author``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import declaredtasks
import gitutils
from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.journal_steps import Completion, NewStep, ScriptHandler, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows.build_sessions import OutputContract, reasoned
from orchestrator.flows.build_state import CONTRACTS, artifact_document, new_step, workspace_of

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.io import JsonValue

STAGE: Final = "build:delivery-entry-points"
PLAN: Final = "build:delivery-entry-points-plan"
WORK: Final = "build:delivery-entry-points-work"
RECORD: Final = "deliveryEntryPoints"
"""The value artifact naming the repository's type, the entry points it needs and those it lacked."""
SELECTION: Final = "deliveryEntryPointSelection"
"""The implementation lead's selection of the specialists that add the entry points no fixed owner adds."""
WORK_RESULT: Final = "deliveryEntryPointWork"
"""One specialist's addition of delivery entry points: the artifact that marks its step."""
EVIDENCE_PARAM: Final = "evidence"
"""The parameter naming the failing dry run's command evidence, when a failing dry run plans the step."""
CHECK_PREFIX: Final = "delivery-"
"""The kind of a deterministic check that dry-runs one entry point is this prefix and its name."""
CDK_APP: Final = "cdk.json"
CDK_AUTHOR: Final = "cdk-stack-author"
LIBRARY_AUTHOR: Final = "python-library-implementer"
COVERAGE_AUTHOR: Final = "tdd-unit-test-generator"
DEPLOYMENT_TESTS_AUTHOR: Final = "smoke-test-author"
LEAD: Final = "implementation-lead"
SYSTEM_TESTS: Final = "tests"
"""The type of the system test repository, whose ``test`` only collects its tests and runs none."""
TEST: Final = declaredtasks.TEST
DEPLOY: Final = declaredtasks.DEPLOY
PUBLISH: Final = declaredtasks.PUBLISH
COVERAGE: Final = declaredtasks.COVERAGE
DEPLOYMENT_TESTS: Final = declaredtasks.DEPLOYMENT_TESTS
ENTRY_POINTS: Final[dict[str, tuple[str, ...]]] = {
    "service": (TEST, DEPLOY),
    "infra": (TEST, DEPLOY),
    "lib": (TEST, PUBLISH),
    "web": (TEST, DEPLOY),
    "mobile": (TEST,),
    "extension": (TEST,),
    "assets": (),
    "docs": (),
    SYSTEM_TESTS: (TEST,),
}
"""The Taskfile tasks each repository type must declare to deliver; a library with a root ``cdk.json`` also
deploys."""
OPTIONAL_ENTRY_POINTS: Final[dict[str, tuple[str, ...]]] = {
    "service": (COVERAGE, DEPLOYMENT_TESTS),
    "infra": (COVERAGE, DEPLOYMENT_TESTS),
    "lib": (COVERAGE,),
    "web": (COVERAGE, DEPLOYMENT_TESTS),
    "mobile": (COVERAGE,),
    "extension": (COVERAGE,),
    "assets": (),
    "docs": (),
    SYSTEM_TESTS: (),
}
"""The Taskfile tasks the pipeline runs for each repository type when the repository declares them, and
records as not there yet when it does not; a library with a root ``cdk.json`` also runs its deployment
validation tests."""
CDK_TYPES: Final = frozenset({"service", "infra", "lib"})
"""The types whose ``deploy`` deploys their stacks through CDK."""
PURPOSE: Final[dict[str, str]] = {
    TEST: "runs the repository's whole test suite; the build and a release run `task test`",
    DEPLOY: (
        "deploys the repository to AWS; the Story deploy runs cdk for a root cdk.json, otherwise `task deploy`, "
        "and fails with no-deploy-task without it"
    ),
    PUBLISH: "publishes the library's package to AWS CodeArtifact; a release runs `task publish` and fails without it",
    COVERAGE: (
        "runs the whole unit suite with line coverage measured over the whole repository (application, "
        "infrastructure and deployment code) and writes a Cobertura XML report (JaCoCo XML for Kotlin) to "
        ".agent-workforce/reports/coverage.xml; the build's coverage gate runs `task coverage` and requires at "
        "least 80%"
    ),
    DEPLOYMENT_TESTS: (
        "runs exactly the repository's deployment validation tests, with no mocks, against the deployment that "
        "ENV and the AWS profile name; the Story deploy runs `task test:deployment ENV=<environment>` after each "
        "deployment, the build only dry-runs it, and `test` and `coverage` never collect these tests"
    ),
}


def kind_of(name: str) -> str | None:
    """Read a repository's type from the suffix of its name.

    Returns:
        The type, or None for a name with no type suffix (the control repository).

    """
    suffix: str = name.rsplit("-", 1)[-1] if "-" in name else ""
    return suffix if suffix in ENTRY_POINTS else None


def required(name: str, tree: Path) -> tuple[str, ...]:
    """Name the delivery entry points a repository must declare.

    Args:
        name: The repository's name.
        tree: Its worktree, whose root ``cdk.json`` makes a library deploy as well.

    Returns:
        The task names, in delivery order; none for a type that delivers nothing.

    """
    kind: str | None = kind_of(name)
    if kind is None:
        return ()
    needed: tuple[str, ...] = ENTRY_POINTS[kind]
    return (*needed, DEPLOY) if kind == "lib" and (tree / CDK_APP).is_file() else needed


def optional(name: str, tree: Path) -> tuple[str, ...]:
    """Name the delivery entry points the pipeline runs when a repository declares them.

    Args:
        name: The repository's name.
        tree: Its worktree, whose root ``cdk.json`` makes a library run deployment validation tests as well.

    Returns:
        The task names, in delivery order; none for a type that delivers nothing.

    """
    kind: str | None = kind_of(name)
    if kind is None:
        return ()
    usable: tuple[str, ...] = OPTIONAL_ENTRY_POINTS[kind]
    return (*usable, DEPLOYMENT_TESTS) if kind == "lib" and (tree / CDK_APP).is_file() else usable


def repository_name(tree: Path, stage: str) -> str:
    """Name the Task's repository: its main repository folder, the one holding the worktree's git-common-dir.

    Never the worktree's own folder name, nor the git remote.

    Returns:
        The repository's name.

    Raises:
        StepError: Git could not read the worktree's git-common-dir.

    """
    try:
        return gitutils.main_repository(str(tree)).name
    except gitutils.GitError as error:
        raise StepError(stage, OTHER_CAUSE, (str(error),)) from error


def missing(tree: Path, needed: tuple[str, ...], stage: str) -> tuple[str, ...]:
    """Name the required entry points the worktree's Taskfile does not declare.

    Returns:
        The missing task names, in delivery order.

    Raises:
        StepError: The Task CLI could not read the Taskfile.

    """
    if not needed:
        return ()
    try:
        declared: frozenset[str] = declaredtasks.declared_tasks(tree)
    except declaredtasks.TaskfileError as error:
        raise StepError(stage, OTHER_CAUSE, (str(error),)) from error
    return tuple(task for task in needed if task not in declared)


def _owner(kind: str, task: str) -> str | None:
    """Name the specialist whose specialty covers one entry point.

    Returns:
        ``cdk-stack-author`` for a CDK deploy, ``python-library-implementer`` for a library's publish,
        ``tdd-unit-test-generator`` for the coverage task, ``smoke-test-author`` for the deployment
        validation task, otherwise None: the implementation lead selects.

    """
    fixed: str | None = {COVERAGE: COVERAGE_AUTHOR, DEPLOYMENT_TESTS: DEPLOYMENT_TESTS_AUTHOR}.get(task)
    if fixed is not None:
        return fixed
    if task == DEPLOY and kind in CDK_TYPES:
        return CDK_AUTHOR
    if task == PUBLISH and kind == "lib":
        return LIBRARY_AUTHOR
    return None


def _work(agent: str, tasks: list[str], evidence: JsonValue = None) -> NewStep:
    """Plan one specialist's addition of entry points.

    Args:
        agent: The specialist.
        tasks: The entry points it adds or repairs.
        evidence: The failing dry run's command evidence, when one planned the work.

    Returns:
        The work step.

    """
    points: list[JsonValue] = [*tasks]
    params: dict[str, JsonValue] = {"implementer": agent, "entryPoints": points}
    if isinstance(evidence, str):
        params[EVIDENCE_PARAM] = evidence
    return new_step(WORK, f"Add the delivery entry points with {agent}", params)


def entry_points(run: StepRun) -> Completion:
    """Add each delivery entry point the Task's repository lacks to the Task's work.

    The step is planned before Red, and again by a failing dry run of an entry point (its ``entryPoint``
    parameter, and ``evidence``, the dry run's output, which the work is given), which is corrected
    even when the Taskfile declares it.

    Returns:
        The record of what the repository needs and lacks, and the work that adds what it lacks; no
        work when it lacks nothing.

    """
    tree: Path = workspace_of(run).tree
    name: str = repository_name(tree, STAGE)
    needed: tuple[str, ...] = required(name, tree)
    absent: list[str] = list(missing(tree, needed, STAGE))
    failing: JsonValue = run.params().get("entryPoint")
    if isinstance(failing, str) and failing not in absent:
        absent.append(failing)
    kind: str | None = kind_of(name)
    record = value_artifact(
        RECORD,
        {"repository": name, "type": kind, "required": list(needed), "missing": list(absent)},
    )
    if not absent or kind is None:
        return Completion(artifacts=(record,))
    owned: dict[str, list[str]] = {}
    unowned: list[str] = []
    for task in absent:
        agent: str | None = _owner(kind, task)
        if agent is None:
            unowned.append(task)
        else:
            owned.setdefault(agent, []).append(task)
    evidence: JsonValue = run.params().get(EVIDENCE_PARAM)
    work: tuple[NewStep, ...] = tuple(_work(agent, tasks, evidence) for agent, tasks in owned.items())
    if not unowned:
        return Completion(artifacts=(record,), add=(StepGroup(work),))
    selection: Completion = reasoned(
        run,
        LEAD,
        OutputContract(CONTRACTS / "build-selection.schema.json", SELECTION),
        f"The {name} repository is a {kind} repository and its Taskfile.yml lacks the delivery entry points "
        f"{', '.join(unowned)}. Select the implementation specialists that add exactly those Taskfile tasks: "
        f"{_guidance(name, kind, unowned)}",
        followups=(
            *work,
            new_step(
                PLAN,
                "Plan the selected entry point additions",
                {"entryPoints": [*unowned], **({EVIDENCE_PARAM: evidence} if isinstance(evidence, str) else {})},
            ),
        ),
    )
    return Completion(artifacts=(record, *selection.artifacts), add=selection.add)


def plan(run: StepRun) -> Completion:
    """Plan one addition per specialist the implementation lead selected.

    An empty selection adds nothing: the deterministic checks find the entry point still missing and
    hand it back through the build's correction loop.

    Returns:
        The work steps, or nothing.

    """
    tasks: list[str] = check_type(run.params()["entryPoints"], list[str])
    agents: list[str] = check_type(artifact_document(run, SELECTION)["agents"], list[str])
    if not agents:
        return Completion()
    evidence: JsonValue = run.params().get(EVIDENCE_PARAM)
    return Completion(add=(StepGroup(tuple(_work(agent, tasks, evidence) for agent in agents)),))


def work(run: StepRun) -> Completion:
    """Start one specialist's addition of delivery entry points to the repository's Taskfile.

    A failing dry run's output (``evidence``) is named in the request.

    Returns:
        Its code-work session.

    """
    agent: str = check_type(run.params()["implementer"], str)
    tasks: list[str] = check_type(run.params()["entryPoints"], list[str])
    tree: Path = workspace_of(run).tree
    name: str = repository_name(tree, WORK)
    kind: str = check_type(kind_of(name), str)
    evidence: JsonValue = run.params().get(EVIDENCE_PARAM)
    failed: str = (
        f" Their dry run failed; its complete output is {evidence}: correct what it reports."
        if isinstance(evidence, str)
        else ""
    )
    return reasoned(
        run,
        agent,
        OutputContract(CONTRACTS / "build-implementation.schema.json", WORK_RESULT),
        f"The {name} repository is a {kind} repository (the suffix of its name), so its Taskfile.yml must declare "
        f"the delivery entry points {', '.join(required(name, tree))}. Add or repair exactly "
        f"these tasks in its Taskfile.yml, with whatever packaging or CDK wiring they need: "
        f"{_guidance(name, kind, tasks)}.{failed} Never run them for real (never deploy or publish); confirm each with "
        "`task --list-all` and `task --dry <task>`, which the build's checks run before the Task can commit. "
        "Leave the Taskfile's lint task and every other tooling file as they are, and change nothing else. "
        "List every file you changed in changedFiles",
    )


def _guidance(name: str, kind: str, tasks: list[str]) -> str:
    """Say what each entry point does for this type of repository and why it is needed.

    Returns:
        One clause per entry point.

    """
    paired: str = name.removesuffix("-web") + "-infra"
    how: dict[str, str] = {
        TEST: (
            "`test` loads and collects every system test and runs none, so the build checks them without an environment"
            if kind == SYSTEM_TESTS
            else "`test` runs the whole unit suite"
        ),
        COVERAGE: "`coverage` runs the whole unit suite with coverage",
        DEPLOYMENT_TESTS: "`test:deployment` runs the deployment validation tests",
        PUBLISH: "`publish` builds the package and publishes it to AWS CodeArtifact",
        DEPLOY: (
            f"`deploy` installs, builds, runs `aws s3 sync` of the build output into the bucket and `aws cloudfront "
            f"create-invalidation` on the distribution, both read from the SSM parameters its paired {paired} "
            "repository publishes; it has no CDK of its own"
            if kind == "web"
            else "`deploy` deploys the repository's stacks through its CDK app"
        ),
    }
    return "; ".join(how[task] if kind == SYSTEM_TESTS else f"{how[task]} (it {PURPOSE[task]})" for task in tasks)


HANDLERS: Final[dict[str, ScriptHandler]] = {STAGE: entry_points, PLAN: plan, WORK: work}
"""The build script keys this module handles."""
