"""Publish a release's exact merged revision, and prove what the published version holds.

``build:release-publish`` tests the merged commit in one detached worktree and runs the stack's
publish command in another, because a publish command needs a clean tree and installing and testing
can leave files behind. It checks the receipt the command writes and then proves the release
(``release_proof``). The publish command keeps its own lock, version and hash checks, and running
it again on the same commit uploads nothing new, so a stopped step runs again safely. Only a proof
completes the release. Without one, a further round starts from the integration branch as it is
now; the same outcome on the same version, commit and tag holds the Task instead. Tests that fail
on the merged commit end the round the same way, since running them again on that commit has no
reason to pass. A publish command that fails for the network or its sign-in fails the step with
cause ``network``, which clears with time; any other failure of it holds the Task with a finding
that names the repository's publish task.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Final, NoReturn

from typeguard import TypeCheckError, check_type

from orchestrator.core.handback_contract import NETWORK_CAUSE, OTHER_CAUSE, PackageRegistry, PackageRelease
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import Completion, ScriptHandler, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_hooks, build_release, release_proof
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.build_workspace import git_operation

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.handback_contract import Hold
    from orchestrator.core.plan_contract import ValueArtifact
    from orchestrator.core.tools import CommandResult

STAGE: Final = build_release.PUBLISH_STAGE
COMMIT_VARIABLE: Final = "SKILLSPOKE_PUBLISH_COMMIT"
RECEIPT_VARIABLE: Final = "SKILLSPOKE_PUBLICATION_RECEIPT"
"""The interface of a repository's publish command: the commit it publishes and the receipt it writes."""
UNPROVED: Final = "releaseUnproved"
"""Why the last round's publication proved nothing: its reason, version, commit and tag."""
CLEANUP: Final = "releaseCleanup"
"""What of the release's worktrees and branches was left, one line each; nothing depends on it."""
PUBLISH_SECONDS: Final = 1800.0
TEST_PREFIX: Final = "publish-test"
TREE_PREFIX: Final = "publish"
WORKTREES: Final = ".worktrees"
RECEIPT_TEXT: Final = ("checkedCommit", "package", "version", "domain", "domainOwner", "repository")
TRANSIENT_SIGNS: Final = (
    "could not resolve host",
    "name or service not known",
    "temporary failure in name resolution",
    "connection reset",
    "connection refused",
    "connection timed out",
    "read timed out",
    "network is unreachable",
    "503 service unavailable",
    "502 bad gateway",
    "expiredtoken",
    "token has expired",
    "unable to locate credentials",
    "sso session",
    "401 unauthorized",
)
"""What a publish command's lower-cased output says when the network or its sign-in failed, not the command."""


def _detached(run: StepRun, prefix: str, commit: str) -> Path:
    """Name one of the step's detached worktrees of a commit.

    Returns:
        Its path; it need not exist.

    """
    return build_release.repository_of(run) / WORKTREES / f"{prefix}-{run.bead}-{commit}"


async def _checked_out(run: StepRun, prefix: str, commit: str) -> Path:
    """Check the exact merged commit out, detached, in a worktree of its own.

    Returns:
        The worktree.

    Raises:
        StepError: The commit is not on the integration branch's first-parent history, or the
            worktree does not hold exactly it.

    """
    repository: Path = build_release.repository_of(run)
    base: str = check_type(latest(run, "defaultBranch"), str)
    await run.tools.git(repository, ["fetch", "origin"], stage=STAGE)
    if commit not in await release_proof.first_parents(run.tools, repository, base, STAGE):
        raise StepError(STAGE, OTHER_CAUSE, (f"{commit} is not on the first-parent history of origin/{base}",))
    tree: Path = _detached(run, prefix, commit)
    if not (await asyncio.to_thread(tree.exists)):
        await run.tools.git(repository, ["worktree", "add", "--detach", str(tree), commit], stage=STAGE)
    held: str = (await run.tools.git(tree, ["rev-parse", "HEAD"], stage=STAGE)).stdout.strip()
    named: str = (await run.tools.git(tree, ["rev-parse", "--abbrev-ref", "HEAD"], stage=STAGE)).stdout.strip()
    if held != commit or named != "HEAD":
        raise StepError(STAGE, OTHER_CAUSE, (f"{tree} does not hold exactly the merged commit {commit}",))
    return tree


def read_receipt(path: Path, commit: str, expected: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Check the receipt a publish command wrote for one commit.

    Args:
        path: The receipt.
        commit: The commit it was asked to publish.
        expected: The release's accepted version: its distribution and registry.

    Returns:
        The receipt. ``available`` says only that its version is published, never what it holds.

    Raises:
        StepError: The receipt is missing, malformed, or for another commit, package or registry.

    """
    try:
        receipt: dict[str, JsonValue] = json_object(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, TypeCheckError) as error:
        raise StepError(STAGE, OTHER_CAUSE, (f"the publication receipt cannot be read: {error}",)) from error
    registry: dict[str, JsonValue] = json_object(expected["registry"])
    texts: dict[str, JsonValue] = {name: receipt.get(name) for name in RECEIPT_TEXT}
    matches: tuple[bool, ...] = (
        all(isinstance(text, str) and bool(text.strip()) for text in texts.values()),
        texts["checkedCommit"] == commit,
        release_proof.normalized(str(texts["package"])) == expected["distribution"],
        all(texts[name] == registry[name] for name in ("domain", "domainOwner", "repository")),
        release_proof.version_key(str(texts["version"])) is not None,
        isinstance(receipt.get("available"), bool),
    )
    if not all(matches):
        reason: str = f"the publication receipt is not for {commit} of {expected}: {receipt}"
        raise StepError(STAGE, OTHER_CAUSE, (reason,))
    return receipt


async def _published(run: StepRun, tree: Path, commit: str, command: str) -> dict[str, JsonValue]:
    """Run the publish command on exactly one commit and read its receipt.

    Returns:
        The receipt.

    Raises:
        StepError: The network or the sign-in failed, with cause ``network``; the next dispatch
            runs the command again on the same commit.

    ``TaskHeldError`` propagates when the command itself failed: the Task is held with a finding
    that names the publish task, until the integration branch or the publish worktree changes.

    """
    path: Path = run.context.work / "build" / str(run.step["id"]) / "receipt.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    (await asyncio.to_thread(path.unlink, missing_ok=True))
    done: CommandResult = await run.tools.command(
        [
            "env",
            f"{COMMIT_VARIABLE}={commit}",
            f"{RECEIPT_VARIABLE}={(await asyncio.to_thread(path.resolve))}",
            *("/bin/sh", "-c", command),
        ],
        stage=STAGE,
        cwd=tree,
        time_limit=PUBLISH_SECONDS,
        check=False,
    )
    if done.exit:
        printed: str = (done.stdout + done.stderr).strip()
        failed: str = f"`{command}` exited {done.exit} on {commit}: {printed}"
        if any(sign in printed.lower() for sign in TRANSIENT_SIGNS):
            raise StepError(STAGE, NETWORK_CAUSE, (failed,))
        await _publish_held(run, tree, failed)
    return read_receipt(path, commit, json_object(latest(run, build_release.VERSION)))


async def _publish_held(run: StepRun, tree: Path, failed: str) -> NoReturn:
    """Hold the release whose publish command itself failed, naming the task that owns the fix.

    The command is the repository's publish task, so the hold lasts until the integration branch
    (where a correction of that task lands) or the publish worktree changes.

    """
    base: str = check_type(latest(run, "defaultBranch"), str)
    reason: str = f"the repository's publish task failed, so its Taskfile `publish` task needs correcting: {failed}"
    until: Hold = {"worktree": str(tree), "refs": [f"refs/remotes/origin/{base}"]}
    headline: str = f"{run.bead} cannot publish its package: {reason}"
    await build_hooks.hold(run, "release-held", StepError(STAGE, OTHER_CAUSE, (reason,)), headline, until)


def _record_failed_tests(run: StepRun, commit: str, failed: dict[str, JsonValue]) -> None:
    """Record that the merged commit's tests failed, beside the step's other evidence."""
    write_json(run.context.work / "build" / str(run.step["id"]) / f"tests-failed-{commit}.json", failed)


async def _another_round(run: StepRun, commit: str, facts: dict[str, JsonValue]) -> Completion:
    """Start a further round from the integration branch as it is now, unless the last round ended the same way.

    Returns:
        Why this round proved nothing, and the next round's first step. The same outcome on the
        same version, commit and tag holds the Task until the integration branch or a tag changes.

    """
    if latest(run, UNPROVED) == facts:
        base: str = check_type(latest(run, "defaultBranch"), str)
        reason: str = f"{run.bead} published nothing that holds its code, twice on the same inputs: {facts}"
        tree: Path = await _checked_out(run, TREE_PREFIX, commit)
        until: Hold = {"worktree": str(tree), "refs": [f"refs/remotes/origin/{base}", "refs/tags"]}
        await build_hooks.hold(run, "release-held", StepError(STAGE, OTHER_CAUSE, (reason,)), reason, until)
    number: int = check_type(latest(run, build_release.ROUND), int)
    return Completion(
        artifacts=(value_artifact(UNPROVED, facts), *await _cleaned(run, commit, number)),
        add=(StepGroup((build_release.first_step(number + 1),)),),
    )


async def publish(run: StepRun) -> Completion:
    """Test and publish exactly the merged commit, and complete the release only on proof.

    Args:
        run: The ``build:release-publish`` step.

    Returns:
        ``packageRelease``; or the further round that failing tests or a publication without proof starts.

    ``StepError`` propagates when the publish command failed for the network or its sign-in, or
    git, GitHub or CodeArtifact could not be read.

    """
    commit: str = check_type(latest(run, build_release.MERGE), str)
    checked: Path = await _checked_out(run, TEST_PREFIX, commit)
    command, test = build_release.commands_of(run, checked)
    failed: dict[str, JsonValue] | None = await build_release.tested(
        run,
        checked,
        test,
        run.context.work / "build" / str(run.step["id"]),
    )
    released: dict[str, JsonValue] = json_object(latest(run, build_release.VERSION))
    if failed is not None:
        _record_failed_tests(run, commit, failed)
        facts: dict[str, JsonValue] = {"reason": "tests", "version": released["version"], "commit": commit}
        return await _another_round(run, commit, facts)
    receipt: dict[str, JsonValue] = await _published(run, await _checked_out(run, TREE_PREFIX, commit), commit, command)
    wanted: release_proof.Wanted = release_proof.Wanted(
        package=build_release.package_of(run.context),
        distribution=check_type(released["distribution"], str),
        registry=check_type(released["registry"], PackageRegistry),
        commit=commit,
        base=check_type(latest(run, "defaultBranch"), str),
    )
    proof: PackageRelease | None = await release_proof.prove(run.tools, build_release.repository_of(run), wanted, STAGE)
    if proof is None:
        taken: str = check_type(receipt["version"], str)
        tags: dict[str, str] = await release_proof.remote_tags(run.tools, build_release.repository_of(run), STAGE)
        unproved: dict[str, JsonValue] = {
            "reason": "another release's version",
            "version": taken,
            "commit": commit,
            "tag": tags.get(taken),
        }
        return await _another_round(run, commit, unproved)
    release_proof.record(str(run.bead), proof)
    number: int = check_type(latest(run, build_release.ROUND), int)
    return Completion(
        artifacts=(
            value_artifact(release_proof.RELEASE, json_object(proof)),
            value_artifact("publicationReceipt", receipt),
            *await _cleaned(run, commit, number),
        ),
    )


async def _cleaned(run: StepRun, commit: str, number: int) -> tuple[ValueArtifact, ...]:
    """Remove this round's worktrees, and its branches once they hold nothing unmerged.

    The two detached worktrees hold a merged commit and what its commands generated, so they are
    removed with what they generated. The shepherd of a merged pull request removes the release
    worktree and its branches too, so what is already gone is no problem, and nothing here fails the step.

    Returns:
        What could not be removed, when anything could not.

    """
    repository: Path = build_release.repository_of(run)
    trees: list[Path] = [_detached(run, prefix, commit) for prefix in (TEST_PREFIX, TREE_PREFIX)]
    removals: list[CommandResult] = [
        await run.tools.command(
            ["git", "worktree", "remove", "--force", str(tree)],
            stage=STAGE,
            cwd=repository,
            check=False,
        )
        for tree in trees
        if tree.is_dir()
    ]
    left: list[JsonValue] = [removal.stderr.strip() for removal in removals if removal.exit]
    name: str = str(run.bead) if number == 1 else f"{run.bead}-{number}"
    release: Path = repository / WORKTREES / f"{build_release.TREE_PREFIX}-{name}-{repository.name}"
    if await asyncio.to_thread(release.is_dir):
        left.extend(await _release_removed(run, repository, release, f"{build_release.RELEASE_PREFIX}{name}"))
    return (value_artifact(CLEANUP, left),) if left else ()


async def _release_removed(run: StepRun, repository: Path, release: Path, branch: str) -> list[JsonValue]:
    """Remove one release worktree and its branches.

    ``gitutils`` removes them when their pull request merged and holds all of them. A release that
    needed no pull request has none: its branch adds nothing to the integration branch, and its
    checks committed every change, so only what its commands generated is left in its worktree.

    Returns:
        What could not be removed.

    """
    arguments: list[str] = ["cleanup-merged-pr", "--worktree", str(release), "--wait", "0"]
    try:
        result: dict[str, JsonValue] = await git_operation(run.tools, STAGE, arguments)
    except StepError as error:
        return [f"{release}: {error}"]
    if not (await asyncio.to_thread(release.is_dir)):
        return check_type(result["failures"], list[JsonValue])
    if result["pr"] is not None:
        return [f"{release}: {result['notes']} {result['failures']}"]
    commands: list[list[str]] = [
        ["worktree", "remove", "--force", str(release)],
        ["branch", "-D", branch],
    ]
    for removal in commands:
        done: CommandResult = await run.tools.command(["git", *removal], stage=STAGE, cwd=repository, check=False)
        if done.exit:
            return [f"{release}: {done.stderr.strip()}"]
    return []


HANDLERS: Final[dict[str, ScriptHandler]] = {STAGE: publish}
"""The build script keys this module handles."""
