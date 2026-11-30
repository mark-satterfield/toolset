"""Bring a finished producer Task's tested work into a dependent Task's worktree, and prove where it comes from.

A closed Task's commit is available at once to the Tasks of its repository that depend on it; its
Story need not close, merge or deploy. :func:`keep` gives each built Task's commit a local ref,
so it outlives its branch. :func:`bring_in` chooses how the commit arrives:

- already in the consumer's history: nothing is done;
- landed on the integration branch (as itself, or squashed by a merged pull request whose head
  holds it): ``origin/<integration branch>`` is merged;
- every commit it would bring is work of finished Tasks: the commit is merged;
- otherwise only the finished Tasks' commits are picked, oldest first. A commit that names an
  unfinished Task is never brought in.

A commit names its Tasks in ``Atw-Task`` trailers, else in its ``feat(build)`` subject. A commit
that names none is finished only when every Task of the producer's Story is closed. After each
producer the result is read back: a newly reachable commit that is not finished fails the step.
A conflict leaves the merge or pick in progress; nothing is aborted or discarded.
:func:`resolve` concludes it once its files are resolved.

A Story's deployment brings another Story's deployed commit in by the same rules
(``deploy_integration``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from typeguard import check_type

from orchestrator.core.handback_contract import NETWORK_CAUSE, OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.flows.build_tree import TASK_TRAILER, git_directory, unmerged
from orchestrator.flows.build_workspace import classify_tooling_paths, hook_commit

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:integrate"
TASK_REFS: Final = "refs/atw/tasks/"
RELEASE_PREFIX: Final = "release/"
"""Begins the name of every branch a release Task merges its release from."""
SUBJECT: Final = re.compile(r"^feat\(build\): (?:checkpoint )?(\S+)")
PICKED: Final = re.compile(r"^\(cherry picked from commit ([0-9a-f]{40})\)$", re.MULTILINE)
RECORD: Final = "%H%x1f%P%x1f%s%x1f%B%x1e"
MARKER: Final = re.compile(rb"^(<{7} |>{7} |\|{7} )", re.MULTILINE)

type Method = Literal["none", "ancestor", "develop", "merge", "finished-only"]


@dataclass(frozen=True, slots=True)
class Producer:
    """A closed producer Task in the consumer's repository, and the commit that holds its work."""

    task: str
    story: str
    commit: str
    story_done: bool
    """Whether every Task of its Story is closed, which finishes the Story's commits that name no Task."""


@dataclass(frozen=True, slots=True)
class Consumer:
    """The work that needs its producers, where it is, and how its producers' Tasks are judged finished."""

    task: str
    """The dependent Task, or the Story being deployed."""
    subject: str
    """Begins the message of each merge into its branch; the producer's name follows."""
    tree: Path
    base: str
    """The integration branch's name."""
    is_closed: Callable[[str], bool]
    """Whether a Task is closed, or is the Task being released."""


@dataclass(frozen=True, slots=True)
class Commit:
    """One commit and the Tasks it names."""

    sha: str
    parents: tuple[str, ...]
    tasks: tuple[str, ...]
    message: str


@dataclass(frozen=True, slots=True)
class Integrated:
    """How one producer's work reached the consumer's branch."""

    task: str
    commit: str
    method: Method
    tasks: tuple[str, ...]
    """The Tasks whose commits it brought in."""
    head: str


class IntegrationConflictError(Exception):
    """Work brought in conflicts with the branch; the operation is left in progress."""

    def __init__(self, what: str, paths: Sequence[str]) -> None:
        """Name the work and the unmerged paths."""
        super().__init__(f"{what} conflicts in {', '.join(paths)}")
        self.paths: tuple[str, ...] = tuple(paths)


class IntegrationRefusedError(StepError):
    """Git refused a merge or a pick before starting it, for example because uncommitted changes are in its way."""


def _git(tools: Tools, tree: Path, *arguments: str) -> str:
    return tools.git(tree, list(arguments), stage=STAGE).stdout.strip()


def _attempt(tools: Tools, tree: Path, *arguments: str) -> CommandResult:
    return tools.command(["git", *arguments], stage=STAGE, cwd=tree, check=False)


def is_ancestor(tools: Tools, tree: Path, commit: str, of: str) -> bool:
    """Tell whether one commit is another or an ancestor of it.

    Returns:
        True when it is.

    Raises:
        StepError: Git could not compare them.

    """
    compared: CommandResult = _attempt(tools, tree, "merge-base", "--is-ancestor", commit, of)
    if compared.exit not in {0, 1}:
        raise StepError(STAGE, OTHER_CAUSE, (f"cannot compare {commit} with {of}: {compared.stderr.strip()}",))
    return compared.exit == 0


def keep(tools: Tools, tree: Path, task: str, commit: str) -> None:
    """Give a Task's recorded commit its own local ref; the ref is never pushed.

    ``StepError`` propagates when the ref cannot be set, so the Task does not close without it.
    """
    _git(tools, tree, "update-ref", f"{TASK_REFS}{task}", commit)


def kept(tools: Tools, tree: Path, task: str) -> str | None:
    """Read the commit :func:`keep` recorded for a Task.

    Returns:
        The commit, or None when it has none.

    """
    found: str = _attempt(tools, tree, "rev-parse", "--verify", "--quiet", f"{TASK_REFS}{task}^{{commit}}").stdout
    return found.strip() or None


def attributed(message: str) -> tuple[str, ...]:
    """Name the Tasks whose work a commit is.

    Args:
        message: The whole commit message.

    Returns:
        The Tasks of its ``Atw-Task`` trailers, else the bead its ``feat(build)`` subject names;
        empty when it names none.

    """
    trailers: list[str] = re.findall(rf"^{TASK_TRAILER}: (\S+)$", message, re.MULTILINE)
    if trailers:
        return tuple(dict.fromkeys(trailers))
    subject: re.Match[str] | None = SUBJECT.match(message)
    return () if subject is None else (subject.group(1),)


def commits(tools: Tools, tree: Path, wanted: str, *excluded: str) -> list[Commit]:
    """List the commits one commit reaches and the excluded ones do not, parents before children.

    Returns:
        The commits, merge commits included.

    """
    listed: str = _git(
        tools,
        tree,
        "log",
        "--topo-order",
        "--reverse",
        f"--format={RECORD}",
        wanted,
        "--not",
        *excluded,
    )
    rows: list[list[str]] = [row.strip("\n").split("\x1f") for row in listed.split("\x1e") if row.strip()]
    return [Commit(row[0], tuple(row[1].split()), attributed(row[3]), row[3]) for row in rows]


def landed(tools: Tools, tree: Path, producer: Producer, base: str) -> bool:
    """Tell whether a producer's commit is on the integration branch, as itself or through a merged pull request.

    A closed Story or a missing branch proves nothing. A squashed pull request proves it when
    GitHub reports it merged into the integration branch, its merge commit is on that branch, and
    its head holds the producer's commit. The pull request is the producer's Story's, or a release's.

    Args:
        tools: The command boundary.
        tree: The consumer's worktree, freshly fetched.
        producer: The producer.
        base: The integration branch's name.

    Returns:
        True when it landed.

    Raises:
        StepError: GitHub could not be read; it is transient, never an answer.

    """
    if is_ancestor(tools, tree, producer.commit, f"origin/{base}"):
        return True
    read: CommandResult = tools.command(
        [
            "gh",
            "pr",
            "list",
            *("--base", base),
            *("--state", "merged"),
            *("--limit", "1000"),
            *("--json", "number,mergeCommit,headRefName"),
        ],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    if read.exit:
        reason: str = f"GitHub could not say whether {producer.commit} landed: {read.stderr.strip()}"
        raise StepError(STAGE, NETWORK_CAUSE, (reason,))
    merged: list[dict[str, object]] = check_type(json.loads(read.stdout), list[dict[str, object]])
    wanted: list[dict[str, object]] = [
        pull
        for pull in merged
        if (head := str(pull["headRefName"])) == f"story/{producer.story}" or head.startswith(RELEASE_PREFIX)
    ]
    return any(_carried(tools, tree, producer, base, pull) for pull in wanted)


def _carried(tools: Tools, tree: Path, producer: Producer, base: str, pull: dict[str, object]) -> bool:
    """Tell whether one merged pull request put a producer's commit on the integration branch.

    Returns:
        True when its merge commit is on that branch and its head holds the commit.

    """
    merge: object = pull.get("mergeCommit")
    oid: str = str(merge.get("oid") or "") if isinstance(merge, dict) else ""
    if not oid or not is_ancestor(tools, tree, oid, f"origin/{base}"):
        return False
    _git(tools, tree, "fetch", "--quiet", "origin", f"refs/pull/{pull['number']}/head")
    return is_ancestor(tools, tree, producer.commit, "FETCH_HEAD")


def _finished(commit: Commit, producer: Producer, is_closed: Callable[[str], bool]) -> bool:
    """Tell whether a commit is work of finished Tasks only.

    Returns:
        True when every Task it names is closed, or it names none and the producer's Story is done.

    """
    return all(is_closed(task) for task in commit.tasks) if commit.tasks else producer.story_done


def in_progress(tools: Tools, tree: Path) -> bool:
    """Tell whether a merge or a pick waits to be concluded in a worktree.

    Returns:
        True when one does.

    """
    directory: Path = git_directory(tools, tree)
    return any((directory / name).exists() for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD"))


def conclude(tools: Tools, tree: Path) -> None:
    """Commit the merge or pick in progress, with no path unmerged, through the repository's hooks.

    Raises:
        StepError: A path is still unmerged; nothing was committed.

    ``HookRejectionError`` propagates with the operation still in progress.

    """
    paths: list[str] = unmerged(tools, tree)
    if paths:
        raise StepError(STAGE, OTHER_CAUSE, ("the merge has unresolved paths", *paths))
    hook_commit(tools, tree, ["commit", "--no-edit", "--cleanup=strip"])


def unresolved(tools: Tools, tree: Path) -> list[str]:
    """Name the unmerged paths of a worktree that still hold a conflict marker.

    Returns:
        The paths.

    """
    return [path for path in unmerged(tools, tree) if marked(tree / path)]


def marked(path: Path) -> bool:
    """Tell whether a file holds a conflict marker.

    Returns:
        True when it does.

    """
    return path.is_file() and MARKER.search(path.read_bytes()) is not None


def resolve(tools: Tools, tree: Path) -> None:
    """Conclude the merge or pick in progress with its conflicts resolved and the product edits made for it.

    Args:
        tools: The command boundary.
        tree: The worktree; nothing but this operation and the work to resolve it changed its product files.

    Raises:
        StepError: A path still holds a conflict marker; nothing was staged or committed.

    ``HookRejectionError`` propagates with the operation still in progress.

    """
    left: list[str] = unresolved(tools, tree)
    if left:
        raise StepError(STAGE, OTHER_CAUSE, ("these paths still hold conflict markers", *left))
    _stage(tools, tree, unmerged(tools, tree))
    edited: str = tools.git(tree, ["diff", "--name-only", "--no-ext-diff", "-z"], stage=STAGE).stdout
    added: str = tools.git(tree, ["ls-files", "--others", "--exclude-standard", "-z"], stage=STAGE).stdout
    changed: list[str] = sorted({path for path in f"{edited}\0{added}".split("\0") if path})
    _stage(tools, tree, classify_tooling_paths(tools, tree, changed).product)
    conclude(tools, tree)


def _stage(tools: Tools, tree: Path, paths: Sequence[str]) -> None:
    if paths:
        _git(tools, tree, "add", "--all", "--", *[f":(literal){path}" for path in paths])


def merge(tools: Tools, tree: Path, target: str, message: str) -> None:
    """Merge one commit through the repository's hooks, left in progress on a conflict.

    Args:
        tools: The command boundary.
        tree: The worktree, with no merge or pick in progress.
        target: The commit or branch to merge; nothing is done when the branch already holds it.
        message: The merge commit's message.

    Raises:
        IntegrationConflictError: The merge conflicts.
        IntegrationRefusedError: Git refused the merge for another reason.

    ``HookRejectionError`` propagates with the merge in progress.

    """
    merged: CommandResult = _attempt(tools, tree, "merge", "--no-ff", "--no-commit", "-m", message, target)
    if not in_progress(tools, tree):
        if merged.exit:
            reason: str = f"merging {target}: {(merged.stdout + merged.stderr)[-2000:]}"
            raise IntegrationRefusedError(STAGE, OTHER_CAUSE, (reason,))
        return
    paths: list[str] = unmerged(tools, tree)
    if paths:
        what: str = f"{message} ({target})"
        raise IntegrationConflictError(what, paths)
    hook_commit(tools, tree, ["commit", "-m", message])


def _pick(tools: Tools, tree: Path, producer: Producer, commit: Commit) -> None:
    """Apply one finished commit's change, unless the branch already holds it.

    Raises:
        IntegrationConflictError: The change conflicts, or needs work that is not finished.
        IntegrationRefusedError: Git refused the pick for another reason.

    """
    picked: CommandResult = _attempt(tools, tree, "cherry-pick", "--no-commit", "-x", commit.sha)
    paths: list[str] = unmerged(tools, tree)
    if paths:
        _git(tools, tree, "update-ref", "CHERRY_PICK_HEAD", commit.sha)
        what: str = f"{producer.task} ({commit.sha})"
        raise IntegrationConflictError(what, paths)
    if picked.exit:
        reason: str = f"picking {commit.sha}: {(picked.stdout + picked.stderr)[-2000:]}"
        raise IntegrationRefusedError(STAGE, OTHER_CAUSE, (reason,))
    if not _attempt(tools, tree, "diff", "--cached", "--quiet").exit:
        return
    message: str = f"{commit.message.strip()}\n\n(cherry picked from commit {commit.sha})"
    hook_commit(tools, tree, ["commit", "-m", message])


def _pick_finished(
    tools: Tools,
    tree: Path,
    producer: Producer,
    wanted: Sequence[Commit],
    is_closed: Callable[[str], bool],
) -> tuple[str, ...]:
    """Pick every finished, non-merge commit that is not picked already, oldest first.

    Returns:
        The Tasks whose commits the branch now holds.

    """
    held: set[str] = set(PICKED.findall(_git(tools, tree, "log", "--format=%B", "HEAD")))
    finished: list[Commit] = [
        commit for commit in wanted if len(commit.parents) == 1 and _finished(commit, producer, is_closed)
    ]
    for commit in finished:
        if commit.sha not in held:
            _pick(tools, tree, producer, commit)
    return tuple(dict.fromkeys(task for commit in finished for task in commit.tasks))


def bring_in(tools: Tools, consumer: Consumer, producer: Producer) -> Integrated:
    """Bring one finished producer's work into the consumer's branch, whose product changes are committed or parked.

    Running it again after it succeeded does nothing. After a conflict is resolved and concluded,
    running it again continues with what is left.

    Args:
        tools: The command boundary.
        consumer: The consumer; its worktree is freshly fetched, with no merge or pick in progress.
        producer: The closed producer, or the Story whose deployed commit is brought in.

    Returns:
        What was brought in and how.

    Raises:
        StepError: A commit that is not finished became reachable, or git or GitHub failed.

    ``IntegrationConflictError`` propagates with the operation in progress.

    """
    tree: Path = consumer.tree
    base: str = consumer.base
    start: str = _git(tools, tree, "rev-parse", "HEAD")
    wanted: list[Commit] = commits(tools, tree, producer.commit, "HEAD", f"origin/{base}")
    method: Method = "ancestor"
    brought: tuple[str, ...] = ()
    message: str = f"{consumer.subject} {producer.task}"
    if is_ancestor(tools, tree, producer.commit, "HEAD"):
        return Integrated(producer.task, producer.commit, method, brought, start)
    if landed(tools, tree, producer, base):
        method = "develop"
        merge(tools, tree, f"origin/{base}", message)
    elif all(_finished(commit, producer, consumer.is_closed) for commit in wanted):
        method, brought = "merge", tuple(dict.fromkeys(task for commit in wanted for task in commit.tasks))
        merge(tools, tree, producer.commit, message)
    else:
        method = "finished-only"
        brought = _pick_finished(tools, tree, producer, wanted, consumer.is_closed)
    unfinished: list[str] = [
        commit.sha
        for commit in commits(tools, tree, "HEAD", start, f"origin/{base}")
        if commit.tasks != (consumer.task,)
        and commit.message.strip() != message
        and not _finished(commit, producer, consumer.is_closed)
    ]
    if unfinished:
        raise StepError(STAGE, OTHER_CAUSE, (f"{producer.task} brought in unfinished work", *unfinished))
    return Integrated(producer.task, producer.commit, method, brought, _git(tools, tree, "rev-parse", "HEAD"))
