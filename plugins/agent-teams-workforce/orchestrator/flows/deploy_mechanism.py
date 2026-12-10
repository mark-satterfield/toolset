"""Read whether a Story's repository has anything to deploy to AWS, and how, without an agent session.

The code the Story deploys answers it: its branch (develop while it has none), into which the deploy
merges develop before every synth, so what develop holds counts too. A repository with a CDK app at
its root is deployed with ``cdk``; any other is deployed by its Taskfile's ``deploy`` task, which the
ruling carries as ``task deploy``. Whether the repository publishes a package plays no part.

A repository with neither is ``no-deploy-task`` when its type (the suffix of its name,
``build_delivery.kind_of``) delivers through a ``deploy`` task, or when its Taskfile declares a task
whose name holds ``deploy`` under another name. That is missing work in the repository, not a failed
deploy: the step records it as a ``missing-work`` correction record for the repository
(``core.corrections``), which the elaboration lane turns into a Task the build lane builds, and the
ruling names the record. Any other repository with neither has nothing to deploy.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

import beadgraph
import declaredtasks
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import WORK_DIRECTORY_PARTS, JsonValue, json_object, safe_key, write_json
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import Tools
from orchestrator.flows import build_delivery
from orchestrator.flows.deploy_support import arguments, handback

STAGE: Final = "deploy:mechanism"
CDK_APP_FILE: Final = "cdk.json"
INTEGRATION_REF: Final = declaredtasks.INTEGRATION_REF
NO_DEPLOY_TASK: Final = "no-deploy-task"
"""The cause of a repository that must deploy and has neither a root CDK app nor a ``deploy`` task."""
OUTPUT_KEY: Final = "deploy-entry-point"
"""The output key of the correction record that adds a repository's ``deploy`` task, one per repository."""


def _has(tools: Tools, tree: Path, revision: str) -> bool:
    """Tell whether a repository holds an object.

    Returns:
        True when git resolves the revision.

    """
    found = tools.command(
        ["git", "rev-parse", "--verify", "--quiet", revision],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    return found.exit == 0


def deployed_code(tools: Tools, tree: Path, story: str) -> str:
    """Name the revision that holds the code a Story deploys.

    Returns:
        The Story's branch, or the integration branch while it has none.

    """
    branch: str = f"refs/heads/story/{story}"
    return branch if _has(tools, tree, branch) else INTEGRATION_REF


def _declared(tree: Path, revisions: tuple[str, ...]) -> frozenset[str]:
    """Name the tasks the Taskfiles of the revisions declare, together.

    Returns:
        The task names.

    Raises:
        StepError: The Task CLI or git fails.

    """
    try:
        return frozenset().union(*(declaredtasks.declared_tasks(tree, revision) for revision in revisions))
    except declaredtasks.TaskfileError as error:
        raise StepError(STAGE, OTHER_CAUSE, (str(error),)) from error


def missing_deploy(repository: str, declared: frozenset[str]) -> str | None:
    """Say why a repository with no root CDK app and no ``deploy`` task must still deploy.

    Args:
        repository: The repository's name, whose suffix is its type.
        declared: The tasks its Taskfile declares.

    Returns:
        The reason, or None when the repository has nothing to deploy.

    """
    kind: str | None = build_delivery.kind_of(repository)
    if kind is not None and declaredtasks.DEPLOY in build_delivery.ENTRY_POINTS[kind]:
        return (
            f"{repository} is a {kind} repository, which deploys through the `{declaredtasks.DEPLOY}` task of its "
            f"Taskfile.yml, and it has no root {CDK_APP_FILE} and no task named `{declaredtasks.DEPLOY}`"
        )
    other: list[str] = sorted(name for name in declared - {declaredtasks.DEPLOY} if declaredtasks.DEPLOY in name)
    if other:
        return (
            f"{repository}'s Taskfile declares {', '.join(other)} and no task named `{declaredtasks.DEPLOY}`, and it "
            f"has no root {CDK_APP_FILE}; the pipeline runs only `task {declaredtasks.DEPLOY}`"
        )
    return None


def _statement(repository: str, why: str) -> str:
    """Say what the missing work is, for the elaboration lane and the Task it writes.

    Returns:
        The statement.

    """
    kind: str | None = build_delivery.kind_of(repository)
    how: str = (
        "install, build, `aws s3 sync` of the build output into the bucket and `aws cloudfront "
        "create-invalidation` on the distribution, both read from the SSM parameters its paired "
        f"{repository.removesuffix('-web')}-infra repository publishes, with no CDK of its own"
        if kind == "web"
        else "deploy the repository's stacks through its CDK app"
    )
    return (
        f"{NO_DEPLOY_TASK}: {why}. A Story of {repository} cannot deploy until the Taskfile.yml of {repository} "
        f"declares the standard `{declaredtasks.DEPLOY}` task, which must {how}. The work is that task, built "
        "by a Task of this repository; the Story's deploy runs again once its code holds it"
    )


def record_missing_deploy(tools: Tools, repository: str, story: str, evidence: Path, why: str) -> Path:
    """Record the missing ``deploy`` task as the repository's one correction record, for the Story's Tasks.

    Args:
        tools: The step's tools.
        repository: The repository's name.
        story: The Story whose deploy found it.
        evidence: The absolute path of what shows it.
        why: Why the repository must deploy.

    Returns:
        The record's file.

    Raises:
        StepError: The Story has no Task to record it for, or the record cannot be written.

    """
    graph: beadgraph.Graph = tools.portfolio_read(STAGE, beadgraph.load, control_repo())
    tasks: list[str] = sorted(bead.id for bead in graph.beads.values() if bead.parent == story and bead.kind == "task")
    if not tasks:
        raise StepError(STAGE, OTHER_CAUSE, (f"{why}; Story {story} has no Task to record the correction for",))
    need: corrections.Need = {
        "output": f"the `{declaredtasks.DEPLOY}` task of the Taskfile.yml of {repository}",
        "requiredStage": "built",
        "matrixIds": [],
        "repository": repository,
        "statement": _statement(repository, why),
        "evidence": [str(evidence)],
    }
    runs: Path = control_repo().joinpath(*WORK_DIRECTORY_PARTS[:-1])
    problem: corrections.Problem = corrections.missing_work(OUTPUT_KEY, need)
    try:
        found: list[Path] = [
            corrections.record_problem(runs, problem, corrections.waiting(task, story, str(evidence), blocking=False))
            for task in tasks
        ]
    except corrections.CorrectionError as error:
        raise StepError(STAGE, OTHER_CAUSE, (str(error),)) from error
    return found[-1]


@dataclass(frozen=True)
class Code:
    """What the code a Story deploys holds: the revisions read, whether one has a root CDK app, and its tasks."""

    revisions: tuple[str, ...]
    app: bool
    declared: frozenset[str]


def read_code(tools: Tools, tree: Path, story: str) -> Code:
    """Read the code a Story deploys: its branch, else develop, and develop, which the deploy merges in.

    Returns:
        What it holds.

    """
    tools.git(tree, ["fetch", "origin"], stage=STAGE)
    revisions: tuple[str, ...] = tuple(dict.fromkeys((deployed_code(tools, tree, story), INTEGRATION_REF)))
    app: bool = any(_has(tools, tree, f"{revision}:{CDK_APP_FILE}") for revision in revisions)
    return Code(revisions, app, _declared(tree, revisions))


def _correction(context: RunContext, repository: str, story: str, code: Code, why: str) -> tuple[str, Path]:
    """Keep what shows a ``no-deploy-task`` and record its correction.

    Returns:
        The handback's headline and the record's file.

    """
    evidence: Path = context.work / "evidence" / f"{NO_DEPLOY_TASK}-{safe_key(repository)}-{safe_key(story)}.json"
    shown: dict[str, JsonValue] = {
        "repository": repository,
        "revisions": [*code.revisions],
        "declared": [*sorted(code.declared)],
        "why": why,
    }
    write_json(evidence, shown)
    record: Path = record_missing_deploy(Tools(context.work / "evidence"), repository, story, evidence, why)
    return f"{repository}: {NO_DEPLOY_TASK}; the build lane adds its `{declaredtasks.DEPLOY}` task ({record})", record


def run(context: RunContext) -> dict[str, JsonValue]:
    """Resolve whether the Story's repository deploys, and how, from the code it deploys.

    Returns:
        The mechanism handback; for a repository that must deploy and cannot, its ``correction``
        names the correction record that adds the ``deploy`` task.

    """
    args = arguments(context, "DeployMechanismArgs")
    tree = Path(check_type(args["repoPath"], str))
    story: str = check_type(json_object(args["story"])["id"], str)
    tools = Tools(context.work / "evidence")
    remote = tools.git(tree, ["remote", "get-url", "origin"], stage=STAGE).stdout.strip()
    repository = remote.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    code: Code = read_code(tools, tree, story)
    task: bool = declaredtasks.DEPLOY in code.declared
    found: list[str] = [*(["a CDK app"] if code.app else []), *([f"a `{declaredtasks.DEPLOY}` task"] if task else [])]
    mechanism: dict[str, JsonValue] = {
        "repository": str(tree),
        "deploys": code.app or task,
        "commands": [] if code.app or not task else [f"task {declaredtasks.DEPLOY}"],
        "reason": f"{repository} has {' and '.join(found) or f'no CDK app and no `{declaredtasks.DEPLOY}` task'}",
    }
    why: str | None = None if code.app or task else missing_deploy(repository, code.declared)
    if why is None:
        return handback(context, "ask", f"{repository}: whether it deploys to AWS was read", mechanism=mechanism)
    headline, record = _correction(context, repository, story, code, why)
    mechanism.update({"reason": f"{NO_DEPLOY_TASK}: {why}", "correction": str(record)})
    return handback(context, "ask", headline, mechanism=mechanism)
