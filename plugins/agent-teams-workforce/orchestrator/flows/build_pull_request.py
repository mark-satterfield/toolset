"""The build steps that land a Task in develop through the Task's own pull request.

After ``build:commit`` and ``build:matrix-follow``:

- ``build:pull-request``: when ``task/<task id>`` adds nothing to the integration branch, the outcome
  ``nothing-to-merge`` is recorded and no pull request is opened. Otherwise GitHub is asked first for a
  pull request of the branch, so none is opened twice; with none, the project's command
  (``prCommand``) runs in the Task worktree, pushes the branch, opens the pull request with GitHub
  auto-merge on and starts the shepherd.
- ``build:merge-wait``: while the pull request is open the Task hands the build slot back
  (:func:`waiting`). Once GitHub reports it merged, its merge commit, on the integration branch's
  first-parent history, is recorded as ``mergeCommit``: the fleet squash-merges, so that commit is the
  one proof the Task landed. The Task worktree and its local and remote branch are then removed. A
  pull request closed unmerged is opened again once; closed a second time, the build stops with its
  state. A release Task's release starts after this merge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import COMMIT, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, ScriptHandler, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_carried, build_release, release_proof
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.build_state import argument_object, new_step, workspace_of
from orchestrator.flows.build_workspace import Workspace, git_operation

if TYPE_CHECKING:
    from pathlib import Path

    from atw.contracts import Handback

    from orchestrator.core.journal_steps import NewStep
    from orchestrator.core.models import RunContext
    from orchestrator.core.plan_contract import Journal, ValueArtifact
    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:pull-request"
MERGE_WAIT_STAGE: Final = "build:merge-wait"

PULL_REQUEST: Final = "taskPullRequest"
"""``{ url }`` of the Task's pull request, or ``{ nothingToMerge: true }`` when the branch adds nothing."""
CLOSED: Final = "taskPullRequestClosed"
"""The URL of a Task pull request closed without merging."""
MERGE_COMMIT: Final = "mergeCommit"
"""The commit the Task's pull request merged as, on the integration branch's first-parent history."""
OUTCOME: Final = "mergeOutcome"
"""How the Task landed: :data:`MERGED` or :data:`NOTHING_TO_MERGE`."""
CLEANUP: Final = "taskCleanup"
"""What could not be removed of the Task worktree and its branches."""
MERGED: Final = "merged"
NOTHING_TO_MERGE: Final = "nothing-to-merge"
REOPENS: Final = 1
"""How often a Task pull request closed unmerged is opened again before the build stops."""


def first_step() -> NewStep:
    """Plan the opening of the Task's pull request.

    Returns:
        The ``build:pull-request`` step.

    """
    return new_step(STAGE, "Land the Task in develop through its own pull request")


async def _adds_nothing(run: StepRun, workspace: Workspace) -> bool:
    """Tell whether the integration branch already holds everything the Task's branch would add.

    Returns:
        True when merging the branch changes no file.

    """
    onto: str = f"origin/{workspace.default_branch}"
    merged: CommandResult = await run.tools.command(
        ["git", "merge-tree", "--write-tree", onto, "HEAD"],
        stage=STAGE,
        cwd=workspace.tree,
        check=False,
    )
    current: str = (await run.tools.git(workspace.tree, ["rev-parse", f"{onto}^{{tree}}"], stage=STAGE)).stdout.strip()
    return merged.exit == 0 and merged.stdout.split("\n", 1)[0].strip() == current


async def _standing(run: StepRun, workspace: Workspace) -> str | None:
    """Find the open or merged pull request of the Task's branch into the integration branch.

    Returns:
        Its URL, or None when there is none, or only closed ones.

    """
    rows: list[dict[str, JsonValue]] = await build_release.github(
        run.tools,
        build_release.repository_of(run),
        run.step["script"],
        [
            "list",
            *("--head", workspace.branch, "--base", workspace.default_branch),
            *("--state", "all", "--json", "url,state"),
        ],
    )
    found: dict[str, str] = {str(row["state"]): str(row["url"]) for row in rows}
    return found.get(build_release.OPEN) or found.get(build_release.MERGED)


async def pull_request(run: StepRun) -> Completion:
    """Open the Task's pull request, or continue with the one that already stands.

    Args:
        run: The ``build:pull-request`` step.

    Returns:
        The pull request and the wait for its merge; or, when the branch adds nothing to the
        integration branch, the outcome ``nothing-to-merge`` and the same wait, which records it.

    """
    workspace: Workspace = workspace_of(run)
    standing: str | None = await _standing(run, workspace)
    if standing is not None:
        return _wait_for({"url": standing})
    await run.tools.git(workspace.tree, ["fetch", "origin"], stage=STAGE)
    if await _adds_nothing(run, workspace):
        return _wait_for({"nothingToMerge": True})
    return _wait_for({"url": await _opened(run, workspace)})


def _wait_for(recorded: dict[str, JsonValue]) -> Completion:
    waiting_step: NewStep = new_step(MERGE_WAIT_STAGE, "Continue once the Task's pull request has merged into develop")
    return Completion(artifacts=(value_artifact(PULL_REQUEST, recorded),), add=(StepGroup((waiting_step,)),))


async def _opened(run: StepRun, workspace: Workspace) -> str:
    """Open the Task's pull request with the project's command.

    Whatever the command's exit status, GitHub decides whether the pull request exists, so a command
    that failed after opening it never leads to a second one. A pull request opened with auto-merge
    not armed (exit 3) or with no shepherd started (exit 4) is recorded as a tooling finding.

    Returns:
        Its URL.

    Raises:
        StepError: GitHub has no open or merged pull request of the branch.

    """
    remote: str = f"origin/{workspace.branch}"
    known: CommandResult = await run.tools.command(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}"],
        stage=STAGE,
        cwd=workspace.tree,
        check=False,
    )
    if known.exit == 0:
        await run.tools.git(workspace.tree, ["merge", "--ff-only", remote], stage=STAGE)
    bead: dict[str, JsonValue] = argument_object(run, "bead")
    title: str = f"feat(build): {run.bead} {check_type(bead.get('title') or run.bead, str)}"
    body: str = f"Builds Task {run.bead} on its own branch {workspace.branch}, cut from {workspace.default_branch}."
    opened: CommandResult = await run.tools.command(
        [
            check_type(run.context.args["prCommand"], str),
            *("--title", title, "--body", body, "--base", workspace.default_branch),
        ],
        stage=STAGE,
        cwd=workspace.tree,
        time_limit=build_release.PULL_REQUEST_SECONDS,
        check=False,
    )
    standing: str | None = await _standing(run, workspace)
    if standing is None:
        printed: str = (opened.stdout + opened.stderr).strip()
        reason: str = (
            f"the pull request command exited {opened.exit} and {workspace.branch} has no pull request: {printed}"
        )
        raise StepError(STAGE, OTHER_CAUSE, (reason,))
    unattended: str | None = build_release.UNATTENDED.get(opened.exit)
    if unattended is not None:
        await build_carried.record_tooling(
            run,
            "the pull request command",
            f"{unattended}: {opened.stderr.strip()}",
            (standing,),
        )
    return standing


def _closes(run: StepRun) -> list[str]:
    """List the Task pull requests the journal records as closed without merging.

    Returns:
        Their URLs, oldest first.

    """
    return [
        check_type(artifact["value"], str)
        for done in step_journal.steps_in_order(run.journal())
        if done.get("script") == MERGE_WAIT_STAGE and done["status"] == "done"
        for artifact in done["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == CLOSED
    ]


async def merge_wait(run: StepRun) -> Completion:
    """Record how the Task landed in the integration branch, then remove its worktree and branches.

    Args:
        run: The ``build:merge-wait`` step; :func:`waiting` runs before it, so GitHub no longer
            reports the pull request open.

    Returns:
        The merge commit, or the outcome ``nothing-to-merge``, and for a release Task its release;
        or a new ``build:pull-request`` when the pull request was closed unmerged the first time.

    Raises:
        StepError: The pull request was closed unmerged again, or its merge commit is not on the
            integration branch's first-parent history.

    """
    recorded: dict[str, JsonValue] = json_object(latest(run, PULL_REQUEST))
    url: JsonValue = recorded.get("url")
    if not isinstance(url, str):
        return await _landed(run, value_artifact(OUTCOME, NOTHING_TO_MERGE))
    repository: Path = build_release.repository_of(run)
    pull: dict[str, JsonValue] = await build_release.viewed(run.tools, repository, url, MERGE_WAIT_STAGE)
    if pull["state"] != build_release.MERGED:
        if len(_closes(run)) >= REOPENS:
            reason: str = f"{url} was closed without merging after it was opened again once; whoever closed it decides"
            raise StepError(MERGE_WAIT_STAGE, OTHER_CAUSE, (reason, str(pull["state"])))
        again: NewStep = new_step(STAGE, "Open the Task's closed pull request again")
        return Completion(artifacts=(value_artifact(CLOSED, url),), add=(StepGroup((again,)),))
    base: str = check_type(latest(run, "defaultBranch"), str)
    merge: str = str(json_object(pull.get("mergeCommit") or {}).get("oid") or "")
    await run.tools.git(repository, ["fetch", "origin"], stage=MERGE_WAIT_STAGE)
    history: frozenset[str] = await release_proof.first_parents(run.tools, repository, base, MERGE_WAIT_STAGE)
    if pull["baseRefName"] != base or COMMIT.fullmatch(merge) is None or merge not in history:
        reason = f"{url} merged as {merge!r} into {pull['baseRefName']}, which is not on {base}'s history"
        raise StepError(MERGE_WAIT_STAGE, OTHER_CAUSE, (reason,))
    return await _landed(run, value_artifact(OUTCOME, MERGED), value_artifact(MERGE_COMMIT, merge))


async def _landed(run: StepRun, *recorded: ValueArtifact) -> Completion:
    """Remove the Task worktree and its branches, and plan a release Task's release.

    Returns:
        The landing records, what could not be removed, and the release's first step for a release Task.

    """
    left: list[str] = await _removed(run)
    following: tuple[NewStep, ...] = (build_release.first_step(),) if build_release.package_of(run.context) else ()
    return Completion(
        artifacts=(*recorded, *((value_artifact(CLEANUP, list(left)),) if left else ())),
        add=(StepGroup(following),) if following else (),
    )


async def _removed(run: StepRun) -> list[str]:
    """Remove the Task worktree with its local and remote branch.

    A merged pull request's worktree is removed by ``gitutils cleanup-merged-pr``, which skips a
    worktree ``ops/shepherd-prs.sh --cleanup`` already removed. A branch with nothing to merge has no
    pull request: its worktree and local branch are removed, and its remote branch when it was pushed.

    Returns:
        What could not be removed, one line each; empty when nothing remains.

    """
    workspace: Workspace = workspace_of(run)
    repository: Path = build_release.repository_of(run)
    if not workspace.tree.is_dir():
        return []
    url: JsonValue = json_object(latest(run, PULL_REQUEST)).get("url")
    if isinstance(url, str):
        cleaned: dict[str, JsonValue] = await git_operation(
            run.tools,
            MERGE_WAIT_STAGE,
            ["cleanup-merged-pr", "--worktree", str(workspace.tree)],
        )
        return [str(failure) for failure in check_type(cleaned.get("failures") or [], list[JsonValue])]
    commands: list[list[str]] = [
        ["worktree", "remove", "--force", str(workspace.tree)],
        ["branch", "-D", workspace.branch],
    ]
    pushed: CommandResult = await run.tools.command(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{workspace.branch}"],
        stage=MERGE_WAIT_STAGE,
        cwd=repository,
        check=False,
    )
    if pushed.exit == 0:
        commands.append(["push", "origin", "--delete", workspace.branch])
    failures: list[str | None] = [await _failed(run.tools, repository, arguments) for arguments in commands]
    return [failure for failure in failures if failure is not None]


async def _failed(tools: Tools, repository: Path, arguments: list[str]) -> str | None:
    """Run one git command in the repository.

    Returns:
        Why it failed, or None when it succeeded.

    """
    done: CommandResult = await tools.command(["git", *arguments], stage=MERGE_WAIT_STAGE, cwd=repository, check=False)
    if not done.exit:
        return None
    return f"git {' '.join(arguments)} exited {done.exit}: {done.stderr.strip()}"


def landed(journal: Journal) -> bool:
    """Tell whether a Task's journal records its landing in the integration branch.

    Returns:
        True when a done ``build:merge-wait`` step recorded :data:`OUTCOME`.

    """
    return any(
        done.get("script") == MERGE_WAIT_STAGE
        and done["status"] == "done"
        and any(artifact["name"] == OUTCOME for artifact in done["artifacts"])
        for done in step_journal.steps_in_order(journal)
    )


async def waiting(context: RunContext, journal: Journal) -> Handback | None:
    """Give the build slot back while the Task's pull request is open.

    Args:
        context: The dispatch context.
        journal: The journal.

    Returns:
        ``again`` with reason ``pull-request``, or None when the build goes on.

    """
    wait: build_release.OpenWait = build_release.OpenWait(MERGE_WAIT_STAGE, PULL_REQUEST, "pull request")
    return await build_release.open_wait(context, journal, wait)


HANDLERS: Final[dict[str, ScriptHandler]] = {STAGE: pull_request, MERGE_WAIT_STAGE: merge_wait}
"""The build script keys this module handles."""
