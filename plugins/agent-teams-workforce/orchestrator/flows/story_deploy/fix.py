"""A fix round's steps: ``deploy:fix``, ``deploy:fix-pull-request`` and ``deploy:fix-merge-wait``.

``deploy:fix`` first settles the failure without an agent where its cause is known (:mod:`settle`).
Otherwise it cuts the fix's own branch, ``deploy-fix/<repository>-<develop head>-<n>``, from the
develop commit the deploy failed on, in a worktree of its own, and runs the story-deploy-fix steps
under it (``story_deploy_fix``). What the fix resolved decides what follows:

- ``changed``: the fix is committed; its pull request into develop opens and the round waits for it
  to merge. While GitHub reports it open, the Story is handed back with reason ``pull-request``
  (:func:`waiting`). Once merged, develop is checked out fresh and the synth after the round runs.
- ``rerun``: nothing in the code was wrong; the synth after the round runs again.
- anything else (outside the repository, in AWS dev, in the pipeline): a ``deploy-stopped`` finding
  is recorded on the Story and the attempt fails.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, directory_artifact, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_carried, build_hooks, build_release, release_proof, story_deploy_fix
from orchestrator.flows.build_sessions import accepted_steps, latest
from orchestrator.flows.story_deploy import checkout, failure, plan, settle

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from pathlib import Path

    from atw.contracts import Handback

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.models import RunContext
    from orchestrator.core.plan_contract import Journal
    from orchestrator.core.tools import CommandResult

REOPENS: Final = 1
"""How often a deploy fix pull request closed unmerged is opened again before the attempt fails."""
FIX_WAIT: Final = build_release.OpenWait(
    plan.KIND_FIX_MERGE_WAIT,
    plan.ARTIFACT_FIX_PULL_REQUEST,
    "deploy fix pull request",
)


def _fix_branch(run: StepRun) -> plan.FixBranch:
    """Name the branch and worktree of the fix round's fix.

    Returns:
        The fix; its number counts the Story's fixes, this one included.

    Raises:
        StepError: No step recorded the develop commit the deploy failed on.

    """
    head: JsonValue = latest(run, plan.ARTIFACT_FAILED_HEAD)
    if not isinstance(head, str) or not head:
        raise StepError(plan.KIND_FIX, OTHER_CAUSE, ("no step recorded the develop commit the deploy failed on",))
    return plan.FixBranch(checkout.repository(run), head, len(failure.done_fixes(run)) + 1)


async def _cut(run: StepRun, fix: plan.FixBranch) -> None:
    """Make the fix's worktree on its own branch at the failed commit, keeping one an earlier attempt made."""
    if fix.tree.is_dir():
        return
    await run.tools.git(fix.repo, ["fetch", "origin"], stage=plan.KIND_FIX)
    await run.tools.git(fix.repo, ["worktree", "add", "-B", fix.branch, str(fix.tree), fix.head], stage=plan.KIND_FIX)


async def _remove(run: StepRun, fix: plan.FixBranch) -> None:
    """Remove the fix's worktree and its local branch."""
    await checkout.remove_tree(run.tools, fix.repo, fix.tree, run.step["description"])
    stage: str = run.step["description"]
    await run.tools.command(["git", "branch", "-D", fix.branch], stage=stage, cwd=fix.repo, check=False)


def _fix_context(run: StepRun, fix: plan.FixBranch, failed: dict[str, JsonValue]) -> RunContext:
    """Build the story-deploy-fix arguments: the Story, the fix's worktree and branch, the failure, this step.

    Returns:
        The step's context with those arguments.

    """
    args: dict[str, JsonValue] = {
        "story": run.context.args["story"],
        "repoPath": str(fix.tree),
        "branch": fix.branch,
        "defaultBranch": plan.INTEGRATION_BRANCH,
        "failure": failed,
        "journal": {"path": str(run.journal_path), "run": run.context.run_id, "step": str(run.step["id"])},
    }
    return dataclasses.replace(run.context, args=args)


async def fix_step(run: StepRun) -> Completion:
    """Fix the failed deploy on the fix's own branch.

    Returns:
        The fix record, and for a committed fix its worktree, branch, pull request and merge wait.

    """
    settled: Completion | dict[str, JsonValue] = await settle.without_agent(run)
    if isinstance(settled, Completion):
        return settled
    fix: plan.FixBranch = _fix_branch(run)
    await _cut(run, fix)
    result: dict[str, JsonValue] = await story_deploy_fix.run(_fix_context(run, fix, settled))
    resolution: str = str(result.get("resolution"))
    record: dict[str, JsonValue] = {
        "cause": result.get("cause"),
        "resolution": resolution,
        "changedFiles": result.get("changedFiles") or [],
        "testsPassed": result.get("testsPassed") is True,
        "commit": result.get("commit"),
        "rerun": resolution == story_deploy_fix.RERUN,
        plan.FIX_SIGNATURE: plan.failure_signature(json_object(run.params()[plan.PARAM_FAILURE])),
    }
    if resolution == story_deploy_fix.CHANGED:
        return Completion(
            artifacts=(
                value_artifact(plan.ARTIFACT_FIX, record),
                directory_artifact(plan.ARTIFACT_FIX_WORKTREE, fix.tree),
                value_artifact(plan.ARTIFACT_FIX_BRANCH, fix.branch),
            ),
            add=(StepGroup((plan.step(plan.KIND_FIX_PULL_REQUEST), plan.step(plan.KIND_FIX_MERGE_WAIT))),),
        )
    await _remove(run, fix)
    if resolution != story_deploy_fix.RERUN:
        headline: str = (
            f"{run.bead}: the deploy fix found the cause outside the Story's code ({resolution}, owner "
            f"{result.get('owner')}): {result.get('cause')}"
        )
        cause: StepError = StepError(plan.KIND_FIX, OTHER_CAUSE, (str(result.get("cause")),))
        await build_hooks.fail_with_finding(run, failure.DEPLOY_STOPPED, cause, headline)
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_FIX, record),))


def _recorded_fix(run: StepRun) -> plan.FixBranch:
    """Read the fix branch the round's ``deploy:fix`` recorded.

    Returns:
        The fix.

    Raises:
        StepError: The recorded branch is not a deploy fix branch of the repository.

    """
    branch: str = check_type(latest(run, plan.ARTIFACT_FIX_BRANCH), str)
    found: plan.FixBranch | None = plan.FixBranch.recorded(checkout.repository(run), branch)
    if found is None:
        raise StepError(run.step["description"], OTHER_CAUSE, (f"{branch} is not a deploy fix branch",))
    return found


async def _standing(run: StepRun, fix: plan.FixBranch) -> str | None:
    """Find the fix branch's open or merged pull request into develop.

    Returns:
        Its URL; None when there is none, or only closed ones.

    """
    arguments: list[str] = ["list", "--head", fix.branch, "--base", plan.INTEGRATION_BRANCH]
    rows: list[dict[str, JsonValue]] = await build_release.github(
        run.tools,
        fix.repo,
        run.step["description"],
        [*arguments, "--state", "all", "--json", "url,state"],
    )
    found: dict[str, str] = {str(row["state"]): str(row["url"]) for row in rows}
    return found.get(build_release.OPEN) or found.get(build_release.MERGED)


async def pull_request(run: StepRun) -> Completion:
    """Open the fix's pull request into develop with the project's command, unless one already stands.

    Returns:
        ``fixPullRequest`` as ``{ url }``.

    Raises:
        StepError: GitHub has no open or merged pull request of the branch after the command ran.

    """
    fix: plan.FixBranch = _recorded_fix(run)
    standing: str | None = await _standing(run, fix)
    if standing is None:
        record: dict[str, JsonValue] = json_object(latest(run, plan.ARTIFACT_FIX))
        opened: CommandResult = await run.tools.command(
            [
                env.required(env.Var.PR_COMMAND),
                *("--title", f"fix(deploy): {run.bead} {record.get('cause')}"[:200]),
                *("--body", f"Fixes the failed deploy of Story {run.bead}: {record.get('cause')}"),
                *("--base", plan.INTEGRATION_BRANCH),
            ],
            stage=run.step["description"],
            cwd=fix.tree,
            time_limit=build_release.PULL_REQUEST_SECONDS,
            check=False,
        )
        standing = await _standing(run, fix)
        if standing is None:
            printed: str = (opened.stdout + opened.stderr).strip()
            reason: str = f"the pull request command exited {opened.exit} and {fix.branch} has no pull request"
            raise StepError(run.step["description"], OTHER_CAUSE, (reason, printed))
        unattended: str | None = build_release.UNATTENDED.get(opened.exit)
        if unattended is not None:
            problem: str = f"{unattended}: {opened.stderr.strip()}"
            await build_carried.record_tooling(run, "the pull request command", problem, (standing,))
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_FIX_PULL_REQUEST, {"url": standing}),))


def _closes(run: StepRun) -> int:
    """Count the fix pull requests of the round closed without merging.

    Returns:
        The count.

    """
    return sum(
        artifact["name"] == plan.ARTIFACT_FIX_CLOSED for step in accepted_steps(run) for artifact in step["artifacts"]
    )


async def merge_wait(run: StepRun) -> Completion:
    """Continue once the fix's pull request merged: check out develop fresh for the synth after the round.

    Args:
        run: The ``deploy:fix-merge-wait`` step; :func:`waiting` runs before it, so GitHub no longer
            reports the pull request open.

    Returns:
        The merge commit and the new checkout; or, the first time the pull request was closed
        unmerged, a new pull request and its wait.

    Raises:
        StepError: The pull request was closed unmerged again, or its merge commit is not on
            develop's first-parent history.

    """
    fix: plan.FixBranch = _recorded_fix(run)
    stage: str = run.step["description"]
    url: str = check_type(json_object(latest(run, plan.ARTIFACT_FIX_PULL_REQUEST))["url"], str)
    pull: dict[str, JsonValue] = await build_release.viewed(run.tools, fix.repo, url, stage)
    if pull["state"] != build_release.MERGED:
        if _closes(run) >= REOPENS:
            reason: str = f"{url} was closed without merging after it was opened again once; whoever closed it decides"
            raise StepError(stage, OTHER_CAUSE, (reason, str(pull["state"])))
        return Completion(
            artifacts=(value_artifact(plan.ARTIFACT_FIX_CLOSED, url),),
            add=(StepGroup((plan.step(plan.KIND_FIX_PULL_REQUEST), plan.step(plan.KIND_FIX_MERGE_WAIT))),),
        )
    merge: str = str(json_object(pull.get("mergeCommit") or {}).get("oid") or "")
    await run.tools.git(fix.repo, ["fetch", "origin"], stage=stage)
    history: frozenset[str] = await release_proof.first_parents(run.tools, fix.repo, plan.INTEGRATION_BRANCH, stage)
    if merge not in history:
        reason = f"{url} merged as {merge!r}, which is not on {plan.INTEGRATION_BRANCH}'s first-parent history"
        raise StepError(stage, OTHER_CAUSE, (reason,))
    await _remove(run, fix)
    tree: Path = await checkout.fresh_checkout(run)
    return Completion(
        artifacts=(
            value_artifact(plan.ARTIFACT_FIX_MERGE_COMMIT, merge),
            directory_artifact(plan.ARTIFACT_WORKTREE, tree),
        ),
    )


async def waiting(context: RunContext, journal: Journal) -> Handback | None:
    """Give the deploy slot back while the next step waits for a fix pull request GitHub reports open.

    Returns:
        ``again`` with reason ``pull-request``; None when the deploy goes on.

    """
    return await build_release.open_wait(context, journal, FIX_WAIT)
