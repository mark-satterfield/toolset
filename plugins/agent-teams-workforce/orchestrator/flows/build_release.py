"""The build steps that release a package, inside the build of the release Task.

A Task whose ``releases_package`` names a package publishes it after its code is committed, and the
Task closes only on proof (``release_proof``). Its steps:

- ``build:release-branch``: a worktree of its own on ``release/<task>``, cut from the integration
  branch, which already holds the release Task's code and its producers' code: each merged through
  its own pull request before the release starts. The release branch carries only the version commit.
- ``build:release-version`` and ``build:release-version-checked``: one session applies the
  project's version rules; the script checks its result against the live registry and commits it.
- ``build:release-checks``: the package's test suite and the deterministic checks on that tree,
  once the missing work the release's sessions report is diagnosed.
- ``build:release-pull-request`` and ``build:release-merge-wait``: the pull request through the
  project's command. An open one gives the build slot back (:func:`waiting`).
- ``build:release-publish``: the merged revision is tested and published (``release_publish``).

When the published version lacks this release's code, because another release took the version
first, the steps run again as a further round on a branch of its own.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, NoReturn

import declaredtasks
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import (
    COMMIT,
    NETWORK_CAUSE,
    OTHER_CAUSE,
    PULL_REQUEST_STAGE,
    PackageRegistry,
)
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, ScriptHandler, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import (
    build_carried,
    build_checks,
    build_hooks,
    build_prerequisites,
    build_reported,
    gitrefs,
    release_proof,
)
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import (
    CONTRACTS,
    argument_object,
    artifact_document,
    build_rounds,
    count_in_dispatch,
    in_dispatch,
    new_step,
    workspace_of,
)
from orchestrator.flows.build_suite import SuiteResult, declared_task, run_suite
from orchestrator.flows.build_workspace import (
    HookConfigurationError,
    HookFailureError,
    Workspace,
    checkpoint,
    git_operation,
)

from atw.adapters.github import GitHubError  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.contracts import Handback  # isort: skip

if TYPE_CHECKING:
    from collections.abc import Mapping

    from atw.ports import PullRequestState

    from orchestrator.core.journal_steps import NewStep
    from orchestrator.core.models import RunContext
    from orchestrator.core.plan_contract import Journal, ValueArtifact
    from orchestrator.core.tools import CommandResult, Tools

BRANCH_STAGE: Final = "build:release-branch"
VERSION_STAGE: Final = "build:release-version"
VERSION_CHECKED_STAGE: Final = "build:release-version-checked"
CHECKS_STAGE: Final = build_reported.RELEASE_CHECKS
CORRECT_STAGE: Final = "build:release-correct"
CORRECT_WORK_STAGE: Final = "build:release-correct-work"
PULL_REQUEST_STEP: Final = "build:release-pull-request"
MERGE_WAIT_STAGE: Final = "build:release-merge-wait"
PUBLISH_STAGE: Final = "build:release-publish"

ROUND: Final = "releaseRound"
BASIS: Final = "releaseBasis"
"""The release branch's head before its version was set."""
VERSION_WORK: Final = "releaseVersionWork"
VERSION_PROBLEM: Final = "releaseVersionProblem"
VERSION: Final = "releaseVersion"
FAILURE: Final = "releaseCheckFailure"
SELECTION: Final = "releaseSelection"
CORRECTION: Final = "releaseCorrection"
HEAD: Final = "releaseHead"
PULL_REQUEST: Final = "releasePullRequest"
CLOSED: Final = "releasePullRequestClosed"
MERGE: Final = "releaseMerge"

TREE_PREFIX: Final = "release"
RELEASE_PREFIX: Final = "release/"
"""Names a release branch: ``release/<task>``, or ``release/<task>-<round>`` for a further round."""
VERSIONER: Final = "python-library-implementer"
LOCK: Final = "uv.lock"
INSTALL_TASK: Final = "install"
PULL_REQUEST_SECONDS: Final = 600.0
URL: Final = re.compile(r"https://github\.com/\S+/pull/\d+")
OPEN: Final = "OPEN"
MERGED: Final = "MERGED"


def package_of(context: RunContext) -> str:
    """Read the package a Task releases.

    Args:
        context: The dispatch context.

    Returns:
        The matrix id of the package, or an empty string when the Task releases none.

    """
    return check_type(json_object(context.args["bead"]).get("releasesPackage") or "", str)


def first_step(number: int = 1) -> NewStep:
    """Plan one round of a release.

    Args:
        number: The round, from 1.

    Returns:
        Its first step; each step plans the next.

    """
    purpose: str = "Release the package this Task's finished work belongs to"
    return new_step(BRANCH_STAGE, purpose, {"round": number})


def repository_of(run: StepRun) -> Path:
    """Read the library's repository, where git and GitHub are asked about a release.

    Returns:
        The primary clone's folder; a release's own worktree can be gone once its pull request merged.

    """
    return Path(check_type(argument_object(run, "bead")["repoPath"], str))


def commands_of(run: StepRun, tree: Path) -> tuple[str, str]:
    """Name the publish command and the test command of the package a tree holds, from its Taskfile.

    Args:
        run: The release step.
        tree: The code being released.

    Returns:
        ``task publish``, and ``task test``, else the suite command the build resolved.

    Raises:
        StepError: The Taskfile declares no ``publish`` task, or no test command is known.

    """
    stage: str = run.step["script"]
    try:
        declared: frozenset[str] = declaredtasks.declared_tasks(tree)
    except declaredtasks.TaskfileError as error:
        raise StepError(stage, OTHER_CAUSE, (str(error),)) from error
    if declaredtasks.PUBLISH not in declared:
        reason: str = f"{tree}: its Taskfile declares no `{declaredtasks.PUBLISH}` task, so it publishes no package"
        raise StepError(stage, OTHER_CAUSE, (reason,))
    resolved: JsonValue = latest(run, "suiteCommand")
    test: str = f"task {declaredtasks.TEST}" if declaredtasks.TEST in declared else str(resolved or "")
    if not test:
        reason = f"{tree}: its Taskfile declares no `{declaredtasks.TEST}` task and the build resolved no suite command"
        raise StepError(stage, OTHER_CAUSE, (reason,))
    return f"task {declaredtasks.PUBLISH}", test


async def tested(run: StepRun, tree: Path, test: str, folder: Path) -> dict[str, JsonValue] | None:
    """Install what a tree declares and run the package's test suite in it.

    Args:
        run: The step.
        tree: The tree.
        test: The suite command.
        folder: Where the evidence goes.

    Returns:
        The first command that failed, as a suite result, or None when both passed.

    """
    install: str | None = declared_task(tree, INSTALL_TASK)
    commands: list[str] = [*([install] if install is not None else []), test]
    for index, command in enumerate(commands):
        result: SuiteResult = await run_suite(
            run.tools,
            tree,
            command,
            folder / f"command-{index}.json",
            run.step["script"],
        )
        if result.exit_code:
            return result.document()
    return None


async def _provision(run: StepRun, number: int) -> Workspace:
    """Create or reuse one round's worktree and branch, cut from the integration branch.

    Returns:
        The worktree.

    Raises:
        StepError: The worktree is not on its release branch, or the integration branch is not the default one.

    """
    repository: Path = repository_of(run)
    stage: str = run.step["script"]
    name: str = str(run.bead) if number == 1 else f"{run.bead}-{number}"
    branch: str = f"{RELEASE_PREFIX}{name}"
    await run.tools.git(repository, ["fetch", "origin"], stage=stage)
    planned: dict[str, JsonValue] = await git_operation(
        run.tools,
        stage,
        [
            "provision",
            *("--repo", str(repository)),
            *("--branch", branch),
            *("--name", f"{TREE_PREFIX}-{name}-{repository.name}"),
        ],
    )
    base: str = check_type(latest(run, "defaultBranch"), str)
    if planned.get("ok") is not True or planned.get("branch") != branch or planned.get("defaultBranch") != base:
        raise StepError(stage, OTHER_CAUSE, (f"the release worktree is not on {branch} from {base}: {planned}",))
    return Workspace(Path(check_type(planned["worktree"], str)), branch, base)


async def branch(run: StepRun) -> Completion:
    """Open one round's release worktree, and make it the one every later step and session uses.

    It is recorded as a value, never as a directory: it is removed once its pull request merges.

    Args:
        run: The ``build:release-branch`` step; its ``round`` names the branch.

    Returns:
        The release worktree, its head before the version is set, and the version step.

    """
    number: int = check_type(run.params().get("round", 1), int)
    workspace: Workspace = await _provision(run, number)
    basis: str = (await run.tools.git(workspace.tree, ["rev-parse", "HEAD"], stage=BRANCH_STAGE)).stdout.strip()
    return Completion(
        artifacts=(
            value_artifact("worktree", str(workspace.tree)),
            value_artifact("branch", workspace.branch),
            value_artifact("defaultBranch", workspace.default_branch),
            value_artifact(ROUND, number),
            value_artifact(BASIS, basis),
        ),
        add=(StepGroup((new_step(VERSION_STAGE, "Choose the version this release publishes"),)),),
    )


def version(run: StepRun) -> Completion:
    """Have one session apply the project's version rules in the release worktree.

    Args:
        run: The ``build:release-version`` step; ``problem`` is what the last check found.

    Returns:
        The session and the step that checks and commits its result.

    """
    found: JsonValue = run.params().get("problem")
    correction: str = "" if found is None else f" Your last result was refused: {found}. Correct it. "
    return reasoned(
        run,
        VERSIONER,
        OutputContract(CONTRACTS / "build-release-version.schema.json", VERSION_WORK),
        "Set the version this package is released at, in the release worktree, by the project's library version "
        "rules (the repository's AGENTS.md). Read every version the registry of the publish command holds, with "
        f"its status, now; those reads are the only use of the registry.{correction} Keep a pending version the "
        "integration branch already declares only as those rules allow. Change only the version in pyproject.toml "
        f"and, when the repository commits one, regenerate {LOCK} with `uv lock` without upgrading anything. State "
        "a problem and change nothing when the rules say to report instead of choosing. Publish, commit and tag "
        "nothing",
        followups=(new_step(VERSION_CHECKED_STAGE, "Check the version against the registry and commit it"),),
    )


def _toml(text: str) -> dict[str, object]:
    return dict(tomllib.loads(text)) if text else {}


def _without_version(text: str) -> dict[str, object]:
    """Parse a ``pyproject.toml`` without its version.

    Returns:
        The document with ``project.version`` removed.

    """
    document: dict[str, object] = _toml(text)
    project: object = document.get("project")
    kept = {key: value for key, value in project.items() if key != "version"} if isinstance(project, dict) else {}
    return {**document, "project": kept}


def _resolved(text: str) -> dict[str, set[str]]:
    """Read the versions a lock file resolves each package to.

    Returns:
        Package -> its versions.

    """
    rows: list[dict[str, object]] = check_type(_toml(text).get("package", []), list[dict[str, object]])
    found: dict[str, set[str]] = {}
    for row in rows:
        found.setdefault(release_proof.normalized(str(row.get("name"))), set()).add(str(row.get("version")))
    return found


async def _at(run: StepRun, commit: str, path: str) -> str:
    shown: CommandResult = await run.tools.command(
        ["git", "show", f"{commit}:{path}"],
        stage=run.step["script"],
        cwd=workspace_of(run).tree,
        check=False,
    )
    return "" if shown.exit else shown.stdout


async def _edit_problem(run: StepRun, distribution: str, chosen: str) -> str | None:
    """Check that the session changed nothing but the version and its own entry in the lock file.

    Returns:
        What is wrong, or None.

    """
    tree: Path = workspace_of(run).tree
    basis: str = check_type(latest(run, BASIS), str)
    committed: str = (
        await run.tools.git(
            tree,
            ["diff", "--name-only", "-z", basis, "HEAD"],
            stage=VERSION_CHECKED_STAGE,
        )
    ).stdout
    changed: set[str] = {path for path in committed.split("\0") if path} | set(
        await gitrefs.product_paths(run.tools, tree),
    )
    other: list[str] = sorted(changed - {release_proof.PYPROJECT, LOCK})
    if other:
        return f"only {release_proof.PYPROJECT} and {LOCK} may change, not {', '.join(other)}"
    text: str = (tree / release_proof.PYPROJECT).read_text(encoding="utf-8")
    if _without_version(text) != _without_version(await _at(run, basis, release_proof.PYPROJECT)):
        return f"{release_proof.PYPROJECT} may change only in its version"
    if release_proof.declared(text) != release_proof.Declared(release_proof.normalized(distribution), chosen):
        return f"{release_proof.PYPROJECT} does not declare {distribution} {chosen}"
    before: dict[str, set[str]] = _resolved(await _at(run, basis, LOCK))
    after: dict[str, set[str]] = _resolved((tree / LOCK).read_text(encoding="utf-8")) if LOCK in changed else before
    moved: list[str] = sorted(
        name for name in before if name != release_proof.normalized(distribution) and after.get(name) != before[name]
    )
    return f"{LOCK} changed other packages: {', '.join(moved)}" if moved else None


async def _number_problem(run: StepRun, chosen: str, pending: str, held: dict[str, str]) -> str | None:
    """Check a version's number against the versions the registry holds and the remote's tags.

    Args:
        run: The step.
        chosen: The version the release declares.
        pending: The version declared before the session.
        held: Every version the registry holds and its status; all are numeric.

    Returns:
        What is wrong, or None.

    """
    key, earlier = release_proof.version_key(chosen), release_proof.version_key(pending)
    if key is None:
        return f"{chosen} is not major.minor.patch"
    allocated: tuple[int, int, int] = max(
        (found for name in held if (found := release_proof.version_key(name)) is not None),
        default=(-1, -1, -1),
    )
    if key <= allocated:
        return f"{chosen} is not above every version the registry holds: {held}"
    tags: dict[str, str] = await release_proof.remote_tags(run.tools, repository_of(run), VERSION_CHECKED_STAGE)
    if held and earlier is not None and earlier > allocated and pending not in tags and key != earlier:
        return f"{pending} is already pending above every version the registry holds and must be kept"
    if chosen in tags:
        return f"the remote already has the tag {release_proof.TAG.format(version=chosen)}"
    return None


def _message(run: StepRun, subject: str) -> str:
    return f"{subject}\n\n{gitrefs.TASK_TRAILER}: {run.bead}"


async def version_checked(run: StepRun) -> Completion:
    """Check the chosen version against the live registry and the project's files, and commit it.

    Args:
        run: The ``build:release-version-checked`` step.

    Returns:
        The committed version and the checks; or the session again, for a result refused for the
        first time in this dispatch and for a problem reported in an earlier one. A problem reported
        in this dispatch, and a result refused again, fail the attempt; no version is ever guessed.

    """
    work: dict[str, JsonValue] = artifact_document(run, VERSION_WORK)
    stated: str = str(work["problem"] or "")
    if stated and not count_in_dispatch(run, VERSION_STAGE, VERSION_WORK):
        return await _version_again(run, f"an earlier dispatch reported this, so read the registry again: {stated}")
    if stated:
        await _cannot_release(run, stated)
    distribution, chosen = check_type(work["distribution"], str), check_type(work["version"], str)
    registry: PackageRegistry = check_type(work["registry"], PackageRegistry)
    held: dict[str, str] = await release_proof.version_statuses(
        run.tools,
        registry,
        distribution,
        VERSION_CHECKED_STAGE,
    )
    unsupported: list[str] = [found for found in held if release_proof.version_key(found) is None]
    if unsupported:
        await _cannot_release(run, f"the registry holds unsupported versions: {unsupported}")
    before: str = await _at(run, check_type(latest(run, BASIS), str), release_proof.PYPROJECT)
    pending: release_proof.Declared | None = release_proof.declared(before)
    problem: str | None = await _edit_problem(run, distribution, chosen) or await _number_problem(
        run,
        chosen,
        pending.version if pending is not None else "",
        held,
    )
    if problem is not None:
        return await _version_again(run, problem)
    subject: str = f"chore(release): {run.bead} {distribution} {chosen}"
    try:
        commit: str = await checkpoint(run.tools, workspace_of(run), _message(run, subject))
    except HookConfigurationError as blocked:
        await build_hooks.configuration_failed(run, blocked)
    except HookFailureError as failure:
        return await build_hooks.correction(run, failure)
    recorded: dict[str, JsonValue] = {
        "distribution": release_proof.normalized(distribution),
        "version": chosen,
        "registry": json_object(registry),
        "commit": commit,
    }
    checks: NewStep = new_step(CHECKS_STAGE, "Test exactly what this release merges")
    return Completion(artifacts=(value_artifact(VERSION, recorded),), add=(StepGroup((checks,)),))


async def _cannot_release(run: StepRun, reason: str, *evidence: str) -> NoReturn:
    """Fail the release's attempt with a ``release-held`` finding."""
    cause: StepError = StepError(run.step["script"], OTHER_CAUSE, (reason, *evidence))
    await build_hooks.fail_with_finding(run, "release-held", cause, f"{run.bead} cannot release its package: {reason}")


async def _version_again(run: StepRun, problem: str) -> Completion:
    """Give a refused version back to its session once in a dispatch; refused again, the attempt fails.

    Returns:
        The refusal and the version step again.

    """
    if count_in_dispatch(run, VERSION_CHECKED_STAGE, VERSION_PROBLEM):
        await _cannot_release(run, problem)
    again: NewStep = new_step(VERSION_STAGE, "Correct the refused release version", {"problem": problem})
    return Completion(artifacts=(value_artifact(VERSION_PROBLEM, problem),), add=(StepGroup((again,)),))


async def checks(run: StepRun) -> Completion:
    """Commit any correction, then run the package's suite and the deterministic checks on the release tree.

    Args:
        run: The ``build:release-checks`` step.

    Returns:
        The tested head and the pull-request step; the diagnosis of missing work a session
        reported, before anything is tested; or, for a failure, the implementation lead's
        selection while the failures shrink (:func:`_correct_once`).

    """
    workspace: Workspace = workspace_of(run)
    try:
        message: str = _message(run, f"fix(release): {run.bead} passes its checks on the release branch")
        head: str = await checkpoint(run.tools, workspace, message)
    except HookConfigurationError as blocked:
        await build_hooks.configuration_failed(run, blocked)
    except HookFailureError as hooks:
        return await build_hooks.correction(run, hooks)
    missing: Completion | None = await build_prerequisites.reported(run, build_reported.RELEASE_CHECKS)
    if missing is not None:
        return missing
    folder: Path = run.context.work / "build" / str(run.step["id"])
    failure: dict[str, JsonValue] | None = await tested(
        run,
        workspace.tree,
        commands_of(run, workspace.tree)[1],
        folder,
    )
    ran: build_checks.Checks | None = (
        await build_checks.run_checks(run, build_checks.RELEASE_STAGE) if failure is None else None
    )
    failed: dict[str, JsonValue] | None = failure if ran is None else ran.failure
    if failed is not None:
        return await _correct_once(run, failed)
    recorded = (value_artifact(HEAD, head), *(ran.artifacts() if ran is not None else ()))
    following: NewStep = new_step(PULL_REQUEST_STEP, "Merge the tested release into the integration branch")
    return Completion(artifacts=recorded, add=(StepGroup((following,)),))


def _problems(failed: JsonValue) -> set[str]:
    """Name the problems of a failing release check: each failing test of its command, else the command.

    Returns:
        One line per problem.

    """
    found: dict[str, JsonValue] = failed if isinstance(failed, dict) else {}
    tests: list[JsonValue] = check_type(found.get("failing", []), list[JsonValue])
    named: set[str] = {f"{found.get('command')}: {json.dumps(test, sort_keys=True)}" for test in tests}
    return named or {f"{found.get('command')}: exit {found.get('exitCode')}"}


async def _correct_once(run: StepRun, failed: dict[str, JsonValue]) -> Completion:
    """Hand failing release checks to the implementers while their failures shrink; otherwise they hold the Task.

    A further correction runs while the problems of the failing check are fewer than, and among,
    those of the failure the last correction was handed, up to ``build_rounds()`` corrections in
    a dispatch.

    Returns:
        The failure and the implementation lead's selection.

    """
    corrected: int = count_in_dispatch(run, CHECKS_STAGE, SELECTION)
    if corrected and (not _problems(failed) < _problems(latest(run, FAILURE)) or corrected >= build_rounds()):
        await _cannot_release(run, f"`{failed['command']}` still fails after a correction", str(failed["evidence"]))
    planned: Completion = reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", SELECTION),
        f"`{failed['command']}` fails on the release branch, where this Task's finished work meets the integration "
        f"branch (evidence {failed['evidence']}). Each part passed on its own branch. Select the specialists whose "
        "specialty covers the failure, and at least one",
        followups=(new_step(CORRECT_STAGE, "Plan the selected corrections and the release checks again"),),
    )
    return Completion(artifacts=(value_artifact(FAILURE, failed), *planned.artifacts), add=planned.add)


async def correct(run: StepRun) -> Completion:
    """Plan one correction per selected specialist, then the release checks again.

    Args:
        run: The ``build:release-correct`` step.

    Returns:
        The corrections and the checks; the checks alone when an earlier dispatch selected no one.

    """
    agents: list[str] = check_type(artifact_document(run, SELECTION)["agents"], list[str])
    if not agents and not count_in_dispatch(run, CHECKS_STAGE, SELECTION):
        return Completion(add=(StepGroup((new_step(CHECKS_STAGE, "Run the release checks again"),)),))
    if not agents:
        await _cannot_release(
            run,
            "no specialist was selected to correct its failing checks",
            str(latest(run, SELECTION)),
        )
    work = tuple(
        new_step(CORRECT_WORK_STAGE, f"Correct the release checks with {agent}", {"implementer": agent})
        for agent in agents
    )
    return Completion(add=(StepGroup((*work, new_step(CHECKS_STAGE, "Run the corrected release checks"))),))


def correct_work(run: StepRun) -> Completion:
    """Start one specialist's correction of the failing release checks.

    Args:
        run: The ``build:release-correct-work`` step.

    Returns:
        Its session.

    """
    return reasoned(
        run,
        check_type(run.params()["implementer"], str),
        OutputContract(CONTRACTS / "build-implementation.schema.json", CORRECTION),
        f"Make the latest {FAILURE} pass in the release worktree with the smallest change that keeps the required "
        "behaviour of the released work and of the integration branch. Change no version, and commit nothing",
    )


async def _pulls(run: StepRun, head: str) -> list[dict[str, JsonValue]]:
    """Read every pull request of a release branch into the integration branch from GitHub.

    Returns:
        Its pull requests; one cannot be opened twice, because this is read first.

    """
    base: str = check_type(latest(run, "defaultBranch"), str)
    return await github(
        run.tools,
        repository_of(run),
        run.step["script"],
        ["list", "--head", head, "--base", base, "--state", "all", "--json", "url,state"],
    )


async def github(tools: Tools, cwd: Path, stage: str, arguments: list[str]) -> list[dict[str, JsonValue]]:
    """Read pull requests from GitHub.

    Returns:
        The objects GitHub reports.

    Raises:
        StepError: GitHub could not be read; it is transient, never an answer.

    """
    read: CommandResult = await tools.command(["gh", "pr", *arguments], stage=stage, cwd=cwd, check=False)
    if read.exit:
        raise StepError(stage, NETWORK_CAUSE, (f"GitHub could not be read: {read.stderr.strip()}",))
    found: object = json.loads(read.stdout)
    return [json_object(row) for row in (found if isinstance(found, list) else [found])]


async def _standing(run: StepRun, head: str) -> str | None:
    """Find the open or merged pull request of a release branch.

    Returns:
        Its URL, or None when there is none, or only closed ones.

    """
    found: dict[str, str] = {str(row["state"]): str(row["url"]) for row in await _pulls(run, head)}
    return found.get(OPEN) or found.get(MERGED)


async def _adds_nothing(run: StepRun, workspace: Workspace) -> bool:
    """Tell whether the integration branch already holds everything the release branch would add.

    Returns:
        True when merging it changes no file.

    """
    onto: str = f"origin/{workspace.default_branch}"
    merged: CommandResult = await run.tools.command(
        ["git", "merge-tree", "--write-tree", onto, "HEAD"],
        stage=PULL_REQUEST_STEP,
        cwd=workspace.tree,
        check=False,
    )
    current: str = (
        await run.tools.git(
            workspace.tree,
            ["rev-parse", f"{onto}^{{tree}}"],
            stage=PULL_REQUEST_STEP,
        )
    ).stdout.strip()
    return merged.exit == 0 and merged.stdout.split("\n", 1)[0].strip() == current


def _closed_in_dispatch(run: StepRun) -> bool:
    return any(
        artifact["name"] == CLOSED
        for found in step_journal.steps_in_order(run.journal())
        if found.get("script") == MERGE_WAIT_STAGE and found["status"] == "done" and in_dispatch(run, found)
        for artifact in found["artifacts"]
    )


async def pull_request(run: StepRun) -> Completion:
    """Open the release's pull request, or continue with the one that already stands.

    A pull request that was closed without merging in this dispatch fails the step; the next
    dispatch opens a new one from the same branch.

    Args:
        run: The ``build:release-pull-request`` step.

    Returns:
        The pull request and the wait for its merge; or, when there is nothing left to merge, the
        integration branch's present commit, which holds the release, and its publication.

    Raises:
        StepError: The pull request was closed, or could not be opened.

    """
    head: str = check_type(latest(run, "branch"), str)
    standing: str | None = await _standing(run, head)
    if standing is not None:
        return _wait_for(standing)
    if _closed_in_dispatch(run):
        reason: str = f"{latest(run, CLOSED)} was closed without merging; the next dispatch opens a new one"
        raise StepError(PULL_REQUEST_STEP, OTHER_CAUSE, (reason,))
    workspace: Workspace = await _provision(run, check_type(latest(run, ROUND), int))
    if await _adds_nothing(run, workspace):
        onto: str = f"origin/{workspace.default_branch}"
        merge: str = (await run.tools.git(workspace.tree, ["rev-parse", onto], stage=PULL_REQUEST_STEP)).stdout.strip()
        return _publish(merge, value_artifact(PULL_REQUEST, {"noPullRequest": True}))
    return _wait_for(await _opened(run, workspace, head))


def _wait_for(url: str) -> Completion:
    waiting_step: NewStep = new_step(MERGE_WAIT_STAGE, "Continue once GitHub reports the release merged")
    return Completion(artifacts=(value_artifact(PULL_REQUEST, {"url": url}),), add=(StepGroup((waiting_step,)),))


def _publish(merge: str, *recorded: ValueArtifact) -> Completion:
    publishing: NewStep = new_step(PUBLISH_STAGE, "Publish exactly the merged revision and prove what it holds")
    return Completion(artifacts=(value_artifact(MERGE, merge), *recorded), add=(StepGroup((publishing,)),))


UNATTENDED: Final[dict[int, str]] = {
    3: "the pull request is open but GitHub auto-merge could not be armed, so it never merges on its own",
    4: "the pull request is open but its shepherd did not start, so nothing fixes its checks or reviews",
}
"""The pull request command's exit statuses for an open pull request that nothing moves on, and what each means."""


async def _opened(run: StepRun, workspace: Workspace, head: str) -> str:
    """Open the pull request with the project's command.

    Whatever the command's exit status, GitHub decides whether the pull request exists, so a
    command that failed after opening it never leads to a second one. A pull request opened with
    auto-merge not armed (exit 3) or with no shepherd started (exit 4) is recorded as a tooling
    finding, once per repository and cause.

    Returns:
        Its URL.

    Raises:
        StepError: GitHub has no open or merged pull request of the branch.

    """
    remote: str = f"origin/{head}"
    known: CommandResult = await run.tools.command(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}"],
        stage=PULL_REQUEST_STEP,
        cwd=workspace.tree,
        check=False,
    )
    if known.exit == 0:
        await run.tools.git(workspace.tree, ["merge", "--ff-only", remote], stage=PULL_REQUEST_STEP)
    released: dict[str, JsonValue] = json_object(latest(run, VERSION))
    title: str = f"chore(release): {released['distribution']} {released['version']} ({run.bead})"
    body: str = (
        f"Releases {released['distribution']} {released['version']} for {run.bead}: its work and the finished work "
        "it depends on. The merged commit is published by that Task's build."
    )
    opened: CommandResult = await run.tools.command(
        [
            check_type(run.context.args["prCommand"], str),
            *("--title", title, "--body", body, "--base", workspace.default_branch),
        ],
        stage=PULL_REQUEST_STEP,
        cwd=workspace.tree,
        time_limit=PULL_REQUEST_SECONDS,
        check=False,
    )
    standing: str | None = await _standing(run, head)
    if standing is None:
        printed: str = (opened.stdout + opened.stderr).strip()
        reason: str = f"the pull request command exited {opened.exit} and {head} has no pull request: {printed}"
        raise StepError(PULL_REQUEST_STEP, OTHER_CAUSE, (reason,))
    unattended: str | None = UNATTENDED.get(opened.exit)
    if unattended is not None:
        stated: str = opened.stderr.strip()
        await build_carried.record_tooling(run, "the pull request command", f"{unattended}: {stated}", (standing,))
    return standing


async def viewed(tools: Tools, cwd: Path, url: str, stage: str = MERGE_WAIT_STAGE) -> dict[str, JsonValue]:
    """Read one pull request's state, base, merge commit and number from GitHub.

    Returns:
        The fields GitHub reports.

    """
    fields: str = "state,baseRefName,mergeCommit,number"
    return (await github(tools, cwd, stage, ["view", url, "--json", fields]))[0]


async def merge_wait(run: StepRun) -> Completion:
    """Read the merged pull request's commit, and check it is on the integration branch and holds the release.

    Args:
        run: The ``build:release-merge-wait`` step; :func:`waiting` runs before it, so GitHub no
            longer reports the pull request open.

    Returns:
        The merge commit and its publication; a new pull request when this one was closed; or a
        further round when the merged pull request lacked part of the release.

    Raises:
        StepError: GitHub reports no usable merge commit, or it is not on the integration branch.

    """
    url: str = check_type(json_object(latest(run, PULL_REQUEST))["url"], str)
    repository: Path = repository_of(run)
    pull: dict[str, JsonValue] = await viewed(run.tools, repository, url)
    base: str = check_type(latest(run, "defaultBranch"), str)
    if pull["state"] != MERGED:
        again: NewStep = new_step(PULL_REQUEST_STEP, "Open the closed release pull request again")
        return Completion(artifacts=(value_artifact(CLOSED, url),), add=(StepGroup((again,)),))
    merge: str = str((json_object(pull.get("mergeCommit") or {})).get("oid") or "")
    await run.tools.git(repository, ["fetch", "origin"], stage=MERGE_WAIT_STAGE)
    history: frozenset[str] = await release_proof.first_parents(run.tools, repository, base, MERGE_WAIT_STAGE)
    if pull["baseRefName"] != base or COMMIT.fullmatch(merge) is None or merge not in history:
        reason: str = f"{url} merged as {merge!r} into {pull['baseRefName']}, which is not on {base}'s history"
        raise StepError(MERGE_WAIT_STAGE, OTHER_CAUSE, (reason,))
    await run.tools.git(
        repository,
        ["fetch", "--quiet", "origin", f"refs/pull/{pull['number']}/head"],
        stage=MERGE_WAIT_STAGE,
    )
    whole: bool = await gitrefs.is_ancestor(
        run.tools,
        repository,
        check_type(latest(run, HEAD), str),
        "FETCH_HEAD",
    )
    if whole:
        return _publish(merge)
    following: NewStep = first_step(check_type(latest(run, ROUND), int) + 1)
    return Completion(artifacts=(value_artifact(MERGE, merge),), add=(StepGroup((following,)),))


async def waiting(context: RunContext, journal: Journal) -> Handback | None:
    """Give the build slot back while the release's pull request is open.

    Args:
        context: The dispatch context.
        journal: The journal.

    Returns:
        ``again`` with reason ``pull-request``, or None when the build goes on.

    """
    return await open_wait(context, journal, OpenWait(MERGE_WAIT_STAGE, PULL_REQUEST, "release pull request"))


class OpenWait(NamedTuple):
    """Which merge wait of the build an open pull request holds, and what the headline calls it."""

    stage: str
    """The merge-wait step that waits for it."""
    artifact: str
    """The value artifact that records ``{ url }`` of the pull request."""
    what: str
    """How the headline names the pull request."""


async def open_wait(context: RunContext, journal: Journal, wait: OpenWait) -> Handback | None:
    """Give the build slot back while the journal's next step waits for a pull request GitHub reports open.

    The state is read through the dispatch's ``GitHub`` port.

    Args:
        context: The dispatch context.
        journal: The journal.
        wait: The merge-wait step and the artifact that records the pull request.

    Returns:
        ``again`` with reason ``pull-request`` and the pull request's URL, or None when the build goes on.

    Raises:
        StepError: GitHub could not be read (cause ``network``, transient).

    """
    following = step_journal.next_step(journal)
    if following is None or following.get("script") != wait.stage:
        return None
    held: list[JsonValue] = [
        artifact["value"]
        for done in step_journal.steps_in_order(journal)
        if done["status"] == "done"
        for artifact in done["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == wait.artifact
    ]
    url: JsonValue = json_object(held[-1]).get("url") if held else None
    if not isinstance(url, str):
        return None
    try:
        states: Mapping[str, PullRequestState] = await context.ports.github.pull_request_states([url])
    except GitHubError as error:
        raise StepError(wait.stage, NETWORK_CAUSE, (f"GitHub could not be read: {error}",)) from error
    if states[url] != "open":
        return None
    return Handback(
        outcome="again",
        stage=PULL_REQUEST_STAGE,
        message=f"{context.bead} waits for its {wait.what} {url} to merge",
        reason="pull-request",
        prUrl=url,
    )


HANDLERS: Final[dict[str, ScriptHandler]] = {
    BRANCH_STAGE: branch,
    VERSION_STAGE: version,
    VERSION_CHECKED_STAGE: version_checked,
    CHECKS_STAGE: checks,
    CORRECT_STAGE: correct,
    CORRECT_WORK_STAGE: correct_work,
    PULL_REQUEST_STEP: pull_request,
    MERGE_WAIT_STAGE: merge_wait,
}
"""The build script keys this module handles; ``release_publish`` handles the publication."""
