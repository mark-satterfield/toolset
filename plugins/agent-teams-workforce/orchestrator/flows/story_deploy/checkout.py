"""The deploy's checkout of develop, and what every deploy step reads of the Story and its run.

The checkout is a fresh, detached checkout of ``origin/develop`` in
``<repository>/.worktrees/deploy-<story>``, made after a fetch and replacing an older one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Final

import declaredtasks
from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.story_deploy import plan

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.tools import Tools

ORIGIN_DEVELOP: Final = f"origin/{plan.INTEGRATION_BRANCH}"


def repository(run: StepRun) -> Path:
    """Name the Story's repository root.

    Returns:
        The ``repoPath`` of the Story's arguments.

    """
    return Path(check_type(run.context.args["repoPath"], str))


def profile() -> str:
    """Name the AWS profile every cdk, aws and task command of the deploy runs under.

    Returns:
        ``ATW_AWS_PROFILE``.

    """
    return env.required(env.Var.AWS_PROFILE)


def environment() -> str:
    """Name the environment the deploy targets, the ``env`` context of the CDK app and ``ENV`` of a task.

    Returns:
        ``ATW_DEPLOY_ENV``.

    """
    return env.required(env.Var.DEPLOY_ENV)


def worktree(run: StepRun) -> Path:
    """Name the deploy's current checkout of develop.

    Returns:
        The newest ``worktree`` an earlier step recorded.

    Raises:
        StepError: No step recorded one.

    """
    recorded: JsonValue = latest(run, plan.ARTIFACT_WORKTREE)
    if not isinstance(recorded, str) or not recorded:
        raise StepError(run.step["description"], OTHER_CAUSE, ("no step recorded the deploy's checkout of develop",))
    return Path(recorded)


def mechanism(run: StepRun) -> plan.Mechanism:
    """Read whether the repository deploys, and how.

    Returns:
        The recorded ``mechanism``.

    Raises:
        StepError: ``deploy:mechanism`` recorded none.

    """
    found: plan.Mechanism | None = plan.Mechanism.of(latest(run, plan.ARTIFACT_MECHANISM))
    if found is None:
        raise StepError(run.step["description"], OTHER_CAUSE, ("deploy:mechanism recorded no mechanism",))
    return found


async def head(run: StepRun, tree: Path) -> str:
    """Read the commit a checkout holds.

    Returns:
        Its full hash.

    """
    return (await run.tools.git(tree, ["rev-parse", "HEAD"], stage=run.step["description"])).stdout.strip()


async def remove_tree(tools: Tools, repo: Path, tree: Path, stage: str) -> None:
    """Remove a worktree of the repository, and prune what git still records of it.

    A folder git no longer knows as a worktree is left on disk for whoever made it.
    """
    listed: str = (await tools.git(repo, ["worktree", "list", "--porcelain"], stage=stage)).stdout
    if f"worktree {tree}" in listed.splitlines():
        await tools.git(repo, ["worktree", "remove", "--force", str(tree)], stage=stage)
    await tools.git(repo, ["worktree", "prune"], stage=stage)


async def fresh_checkout(run: StepRun) -> Path:
    """Check out ``origin/develop`` fresh and detached for the Story, replacing an older checkout.

    Returns:
        The checkout.

    """
    repo: Path = repository(run)
    stage: str = run.step["description"]
    tree: Path = repo / plan.WORKTREES_DIRNAME / f"{plan.DEPLOY_CHECKOUT_PREFIX}{run.bead}"
    await run.tools.git(repo, ["fetch", "origin"], stage=stage)
    await remove_tree(run.tools, repo, tree, stage)
    await run.tools.git(repo, ["worktree", "add", "--detach", str(tree), ORIGIN_DEVELOP], stage=stage)
    return tree


async def commands(run: StepRun, tree: Path) -> tuple[str, ...]:
    """Name the commands that deploy a checkout with no root CDK app.

    Returns:
        The recorded mechanism's commands; when it recorded none (a ``no-deploy-task`` the deploy
        fix has since resolved), ``task deploy`` when the checkout's Taskfile declares it.

    """
    recorded: tuple[str, ...] = mechanism(run).commands
    if recorded:
        return recorded
    declared: frozenset[str] = await asyncio.to_thread(declaredtasks.declared_tasks, tree)
    return (f"task {declaredtasks.DEPLOY}",) if declaredtasks.DEPLOY in declared else ()
