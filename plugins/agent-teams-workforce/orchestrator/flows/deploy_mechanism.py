"""Read whether a Story's repository has anything to deploy to AWS, and how, without an agent session.

The code the Story deploys answers it: a repository with a CDK app at its root is deployed with
``cdk``; any other is deployed by its Taskfile's ``deploy`` task, which the ruling carries as
``task deploy``. A repository with neither has nothing to deploy, unless its Taskfile declares a
task whose name holds ``deploy`` under another name: that repository is not aligned with the
standard task names, and the step fails naming it rather than run a task it guesses at. Whether
the repository publishes a package plays no part.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import declaredtasks
from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.tools import Tools
from orchestrator.flows.deploy_support import arguments, handback

STAGE: Final = "deploy:mechanism"
CDK_APP_FILE: Final = "cdk.json"
INTEGRATION_REF: Final = declaredtasks.INTEGRATION_REF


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


def _deploy_task(repository: str, tree: Path, code: str, *, app: bool) -> bool:
    """Tell whether the code's Taskfile declares the standard ``deploy`` task.

    Returns:
        True when it does.

    Raises:
        StepError: The Task CLI or git fails, or the code has no CDK app and its Taskfile declares a
            deploy task under another name, so it is not aligned with the standard task names.

    """
    try:
        declared: frozenset[str] = declaredtasks.declared_tasks(tree, code)
    except declaredtasks.TaskfileError as error:
        raise StepError(STAGE, OTHER_CAUSE, (str(error),)) from error
    task: bool = declaredtasks.DEPLOY in declared
    other: list[str] = sorted(name for name in declared - {declaredtasks.DEPLOY} if declaredtasks.DEPLOY in name)
    if not app and not task and other:
        message: str = (
            f"{repository}: no `{declaredtasks.DEPLOY}` task: its Taskfile declares {', '.join(other)} and no task "
            f"named `{declaredtasks.DEPLOY}`, and it has no root {CDK_APP_FILE}; the pipeline runs only "
            f"`task {declaredtasks.DEPLOY}`"
        )
        refused: str = "no-deploy-task"
        raise StepError(refused, OTHER_CAUSE, (message,))
    return task


def run(context: RunContext) -> dict[str, JsonValue]:
    """Resolve whether the Story's repository deploys, and how, from the code it deploys.

    Returns:
        The mechanism handback.

    """
    args = arguments(context, "DeployMechanismArgs")
    tree = Path(check_type(args["repoPath"], str))
    story: str = check_type(json_object(args["story"])["id"], str)
    tools = Tools(context.work / "evidence")
    remote = tools.git(tree, ["remote", "get-url", "origin"], stage=STAGE).stdout.strip()
    repository = remote.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    code: str = deployed_code(tools, tree, story)
    app: bool = _has(tools, tree, f"{code}:{CDK_APP_FILE}")
    task: bool = _deploy_task(repository, tree, code, app=app)
    commands: list[JsonValue] = [] if app or not task else [f"task {declaredtasks.DEPLOY}"]
    found: list[str] = [*(["a CDK app"] if app else []), *([f"a `{declaredtasks.DEPLOY}` task"] if task else [])]
    mechanism: dict[str, JsonValue] = {
        "repository": str(tree),
        "deploys": app or task,
        "commands": commands,
        "reason": f"{repository} has {' and '.join(found) or f'no CDK app and no `{declaredtasks.DEPLOY}` task'}",
    }
    return handback(context, "ask", f"{repository}: whether it deploys to AWS was read", mechanism=mechanism)
