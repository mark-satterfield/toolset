"""Bring a finished producer Task's tested work into a dependent Task's worktree, and prove where it comes from.

A closed Task's commit is available at once to the Tasks of its repository that depend on it; its
Story need not close, merge or deploy. :func:`keep` gives each built Task's commit a local ref,
so it outlives its branch. :func:`bring_in` chooses how the commit arrives:

- already in the consumer's history: nothing is done;
- landed on the integration branch (as itself, or squashed by a merged pull request whose head
  holds it): ``origin/<integration branch>`` is merged;
- every commit it would bring is work of finished Tasks: the commit is merged;
- otherwise only the finished Tasks' commits are picked, oldest first. A commit that names an
  unfinished Task is never brought in. A finished merge commit is picked whole when its tree holds
  more than git's own merge of its parents, so the resolution its Task tested arrives with it.

A commit names its Tasks in ``Atw-Task`` trailers, else in its ``feat(build)`` subject. A commit
that names none is finished only when every Task of the producer's Story is closed. Work of a
producer in a commit that also names an open Task cannot be brought in yet: :func:`shared_with`
names that Task, and the consumer waits for it. After each producer the result is read back: a
newly reachable commit that is not finished fails the step.

A conflict that a rule decides is settled in code (``conflict_rules``). Any other leaves the merge
or pick in progress; nothing is aborted or discarded. :func:`resolve` concludes it once its files
are resolved, and :func:`unfinished_lines` finds unfinished work in a resolution before that.

A Story's deployment brings another Story's deployed commit in by the same rules
(``deploy_integration``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, Literal

from typeguard import check_type

from orchestrator.core.handback_contract import NETWORK_CAUSE, OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.flows import conflict_rules
from orchestrator.flows.build_tree import TASK_TRAILER, git_directory, is_ancestor, set_aside_paths, unmerged
from orchestrator.flows.build_workspace import classify_tooling_paths, hook_commit

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:integrate"
IN_PROGRESS: Final = "the operation in progress"
"""The work an unconcluded merge or pick is, as a conflict names it."""
UNMERGED_NOTES: Final = ("its paths are still unmerged",)
MARKED_NOTES: Final = ("they still hold conflict markers",)
TASK_REFS: Final = "refs/atw/tasks/"
RELEASE_PREFIX: Final = "release/"
"""Begins the name of every branch a release Task merges its release from."""
SUBJECT: Final = re.compile(r"^feat\(build\): (?:checkpoint )?(\S+)")
PICKED: Final = re.compile(r"^\(cherry picked from commit ([0-9a-f]{40})\)$", re.MULTILINE)
RECORD: Final = "%H%x1f%P%x1f%s%x1f%B%x1e"
MARKER: Final = re.compile(rb"^(<{7} |>{7} |\|{7} )", re.MULTILINE)

PICK_HEAD: Final = "CHERRY_PICK_HEAD"
MERGE_PARENTS: Final = 2
SIGNIFICANT: Final = 12
"""The shortest line, without its indentation, that says whose work it is; shorter ones are in any code."""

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


class IntegrationConflictError(StepError):
    """Work brought in conflicts with the branch; the operation is left in progress.

    It is a failure of the item where nothing resolves it; a step that hands conflicts to the
    resolving specialist catches it first.
    """

    def __init__(self, what: str, paths: Sequence[str], notes: Sequence[str] = ()) -> None:
        """Name the work, the unmerged paths and why a rule could not settle one."""
        message: str = "; ".join((f"{what} conflicts in {', '.join(paths)}", *notes))
        super().__init__(STAGE, OTHER_CAUSE, (message, *paths))
        self.message: str = message
        self.paths: tuple[str, ...] = tuple(paths)

    def __str__(self) -> str:
        """Return the work and its conflicting paths, as the resolving specialist is told them.

        Returns:
            The message.

        """
        return self.message


class IntegrationRefusedError(StepError):
    """Git refused a merge or a pick before starting it, for example because uncommitted changes are in its way."""


def _git(tools: Tools, tree: Path, *arguments: str) -> str:
    return tools.git(tree, list(arguments), stage=STAGE).stdout.strip()


def _attempt(tools: Tools, tree: Path, *arguments: str) -> CommandResult:
    return tools.command(["git", *arguments], stage=STAGE, cwd=tree, check=False)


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


def attributed_commit(tools: Tools, tree: Path, task: str, story: str, base: str) -> str | None:
    """Find a Task's newest commit on its Story's branch, for a Task no ref or journal records a commit of.

    Args:
        tools: The command boundary.
        tree: Any worktree of the repository.
        task: The Task.
        story: Its Story.
        base: The integration branch's name.

    Returns:
        The commit, or None when no branch of the Story holds one that the integration branch lacks.

    """
    branches: list[str] = [f"refs/heads/story/{story}", f"refs/remotes/origin/story/{story}"]
    known: list[str] = [
        branch for branch in branches if not _attempt(tools, tree, "show-ref", "--verify", "--quiet", branch).exit
    ]
    found: list[str] = [
        commit.sha
        for branch in known
        for commit in reversed(commits(tools, tree, branch, f"origin/{base}"))
        if task in commit.tasks
    ]
    return found[0] if found else None


def shared_with(tools: Tools, consumer: Consumer, producer: Producer) -> tuple[str, ...]:
    """Name the open Tasks whose work shares a commit with a producer's work the consumer still lacks.

    Args:
        tools: The command boundary.
        consumer: The consumer; its worktree is freshly fetched.
        producer: The closed producer.

    Returns:
        The open Tasks; empty when nothing is shared or the consumer can already have the work.

    """
    wanted: list[Commit] = commits(tools, consumer.tree, producer.commit, "HEAD", f"origin/{consumer.base}")
    owners: set[str] = {task for commit in wanted if producer.task in commit.tasks for task in commit.tasks}
    waiting: tuple[str, ...] = tuple(sorted(task for task in owners if not consumer.is_closed(task)))
    return () if waiting and landed(tools, consumer.tree, producer, consumer.base) else waiting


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
    return any((directory / name).exists() for name in ("MERGE_HEAD", PICK_HEAD))


def conclude(tools: Tools, tree: Path) -> None:
    """Commit the merge or pick in progress, with no path unmerged, through the repository's hooks.

    A pick is committed even when its resolution changes nothing, so its commit is never picked again.

    Raises:
        IntegrationConflictError: A path is still unmerged; nothing was committed.

    ``HookRejectionError`` propagates with the operation still in progress.

    """
    paths: list[str] = unmerged(tools, tree)
    if paths:
        raise IntegrationConflictError(IN_PROGRESS, paths, UNMERGED_NOTES)
    source: str | None = picking(tools, tree)
    if source is None:
        hook_commit(tools, tree, ["commit", "--no-edit", "--cleanup=strip"])
        return
    body: str = _git(tools, tree, "log", "-1", "--format=%B", source)
    message: str = f"{body}\n\n(cherry picked from commit {source})"
    hook_commit(tools, tree, ["commit", "--allow-empty", "-m", message])


def picking(tools: Tools, tree: Path) -> str | None:
    """Read the commit whose pick waits to be concluded in a worktree.

    Returns:
        The commit, or None when no pick is in progress.

    """
    found: str = _attempt(tools, tree, "rev-parse", "--verify", "--quiet", f"{PICK_HEAD}^{{commit}}").stdout
    return found.strip() or None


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
        IntegrationConflictError: A path still holds a conflict marker; nothing was staged or committed.

    ``HookRejectionError`` propagates with the operation still in progress.

    """
    left: list[str] = unresolved(tools, tree)
    if left:
        raise IntegrationConflictError(IN_PROGRESS, left, MARKED_NOTES)
    stage_unmerged(tools, tree)
    edited: str = tools.git(tree, ["diff", "--name-only", "--no-ext-diff", "-z"], stage=STAGE).stdout
    added: str = tools.git(tree, ["ls-files", "--others", "--exclude-standard", "-z"], stage=STAGE).stdout
    changed: list[str] = sorted({path for path in f"{edited}\0{added}".split("\0") if path})
    _stage(tools, tree, classify_tooling_paths(tools, tree, changed).product)
    conclude(tools, tree)


def stage_unmerged(tools: Tools, tree: Path) -> None:
    """Stage every unmerged path of a worktree as the worktree holds it."""
    _stage(tools, tree, unmerged(tools, tree))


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
        IntegrationRefusedError: Git refused the merge for another reason than a conflict.

    With the merge in progress, ``IntegrationConflictError`` propagates when it conflicts and
    ``HookRejectionError`` when the hooks reject it. An uncommitted tooling edit the checkpoint
    preserves (``AGENTS.md`` and the like) that the merged side also changes would make git refuse
    the merge, and no Story commit can ever carry it, so it is set aside first
    (``_set_aside_tooling``) and the merged side's text, which the fleet's syncs write, comes in.

    """
    _set_aside_tooling(tools, tree, target)
    merged: CommandResult = _attempt(tools, tree, "merge", "--no-ff", "--no-commit", "-m", message, target)
    if not in_progress(tools, tree):
        if merged.exit:
            reason: str = f"merging {target}: {(merged.stdout + merged.stderr)[-2000:]}"
            raise IntegrationRefusedError(STAGE, OTHER_CAUSE, (reason,))
        return
    _settle(tools, tree, f"{message} ({target})")
    hook_commit(tools, tree, ["commit", "-m", message])


def _set_aside_tooling(tools: Tools, tree: Path, target: str) -> str:
    """Keep under a ref the uncommitted tooling edits a merge of ``target`` would overwrite.

    Returns:
        The ref that holds them (``refs/atw/set-aside/tooling/...``), or an empty string when none stood in the way.

    """
    preserved: tuple[str, ...] = classify_tooling_paths(tools, tree).preserved
    if not preserved:
        return ""
    listed: str = tools.git(tree, ["diff", "--name-only", "-z", f"HEAD...{target}"], stage=STAGE).stdout
    incoming: set[str] = {path for path in listed.split("\0") if path}
    return set_aside_paths(
        tools,
        tree,
        [path for path in preserved if path in incoming],
        f"uncommitted tooling edits that merging {target} changes",
    )


def _settle(tools: Tools, tree: Path, what: str) -> None:
    """Settle the conflicts a rule decides.

    Raises:
        IntegrationConflictError: A path still conflicts.

    """
    if not unmerged(tools, tree):
        return
    notes: list[str] = conflict_rules.settle(tools, tree)
    paths: list[str] = unmerged(tools, tree)
    if paths:
        raise IntegrationConflictError(what, paths, notes)


def _pick(tools: Tools, tree: Path, producer: Producer, commit: Commit) -> None:
    """Apply one finished commit's change, a merge commit's against its first parent, unless the branch holds it.

    With the pick in progress, ``IntegrationConflictError`` propagates when the change conflicts or
    needs work that is not finished, and ``HookRejectionError`` when the hooks reject it.

    Raises:
        IntegrationRefusedError: Git refused the pick for another reason.

    """
    against: list[str] = ["-m", "1"] if len(commit.parents) == MERGE_PARENTS else []
    picked: CommandResult = _attempt(tools, tree, "cherry-pick", "--no-commit", *against, commit.sha)
    conflicts: list[str] = unmerged(tools, tree)
    if conflicts:
        _git(tools, tree, "update-ref", PICK_HEAD, commit.sha)
        _settle(tools, tree, f"{producer.task} ({commit.sha})")
        conclude(tools, tree)
        return
    if picked.exit:
        reason: str = f"picking {commit.sha}: {(picked.stdout + picked.stderr)[-2000:]}"
        raise IntegrationRefusedError(STAGE, OTHER_CAUSE, (reason,))
    if not _attempt(tools, tree, "diff", "--cached", "--quiet").exit:
        return
    _git(tools, tree, "update-ref", PICK_HEAD, commit.sha)
    conclude(tools, tree)


def _resolves(tools: Tools, tree: Path, commit: Commit) -> bool:
    """Tell whether a merge commit holds more than git's own merge of its two parents.

    Returns:
        True when git's merge conflicts or gives another tree.

    Raises:
        StepError: Git could not merge them.

    """
    if len(commit.parents) != MERGE_PARENTS:
        return False
    merged: CommandResult = _attempt(tools, tree, "merge-tree", "--write-tree", *commit.parents)
    if merged.exit not in {0, 1}:
        raise StepError(STAGE, OTHER_CAUSE, (f"cannot merge the parents of {commit.sha}: {merged.stderr.strip()}",))
    return bool(merged.exit) or merged.stdout.strip() != _git(tools, tree, "rev-parse", f"{commit.sha}^{{tree}}")


def _whole_merges(
    tools: Tools,
    consumer: Consumer,
    producer: Producer,
    wanted: Sequence[Commit],
) -> dict[str, set[str]]:
    """Find the finished merge commits to pick whole: the ones with a resolution whose merged side is finished.

    Returns:
        Each merge commit and the commits of its merged side, which arrive with it.

    """
    tree: Path = consumer.tree
    found: dict[str, set[str]] = {}
    for commit in wanted:
        if _finished(commit, producer, consumer.is_closed) and _resolves(tools, tree, commit):
            onto, side = commit.parents
            merged: list[Commit] = commits(tools, tree, side, onto, f"origin/{consumer.base}")
            whole: bool = all(_finished(part, producer, consumer.is_closed) for part in merged)
            found.update({commit.sha: {part.sha for part in merged}} if whole else {})
    return found


def _pick_finished(
    tools: Tools,
    consumer: Consumer,
    producer: Producer,
    wanted: Sequence[Commit],
) -> tuple[str, ...]:
    """Pick every finished commit that is not picked already, oldest first.

    A merge commit is picked only whole (:func:`_whole_merges`): its merged side, which can be the
    integration branch, arrives with it and is not picked again.

    Returns:
        The Tasks whose commits the branch now holds.

    """
    tree: Path = consumer.tree
    whole: dict[str, set[str]] = _whole_merges(tools, consumer, producer, wanted)
    covered: set[str] = {sha for side in whole.values() for sha in side}
    finished: list[Commit] = [commit for commit in wanted if _finished(commit, producer, consumer.is_closed)]
    chosen: list[Commit] = [
        commit
        for commit in finished
        if commit.sha in whole or (len(commit.parents) < MERGE_PARENTS and commit.sha not in covered)
    ]
    held: set[str] = set(PICKED.findall(_git(tools, tree, "log", "--format=%B", "HEAD")))
    for commit in chosen:
        if commit.sha not in held:
            _pick(tools, tree, producer, commit)
    return tuple(dict.fromkeys(task for commit in finished for task in commit.tasks))


@dataclass(frozen=True, slots=True)
class UnfinishedLine:
    """A line in a resolution that only unfinished work adds."""

    path: str
    text: str
    tasks: tuple[str, ...]
    """The Tasks the commit that adds it names; empty when it names none."""


def left_out(tools: Tools, tree: Path, base: str, is_finished: Callable[[Commit], bool]) -> list[Commit]:
    """List the unfinished commits the pick in progress leaves out.

    Args:
        tools: The command boundary.
        tree: The worktree.
        base: The integration branch's name.
        is_finished: Whether a commit is finished Tasks' work.

    Returns:
        The commits behind the picked one that are not finished; empty when no pick is in progress.

    """
    source: str | None = picking(tools, tree)
    if source is None:
        return []
    behind: list[Commit] = commits(tools, tree, source, "HEAD", f"origin/{base}")
    return [commit for commit in behind if commit.sha != source and not is_finished(commit)]


def _added(diff: str) -> list[tuple[str, str]]:
    """Read the significant lines a diff adds, outside the files a rule merges.

    Returns:
        The path and the line without its indentation, in order.

    """
    found: list[tuple[str, str]] = []
    path: str = ""
    previous: str = ""
    for line in diff.splitlines():
        if line.startswith("+++ ") and previous.startswith("--- "):
            path = line.removeprefix("+++ ").removeprefix("b/")
        elif line.startswith("+"):
            found.append((path, line[1:].strip()))
        previous = line
    ruled: set[str] = {conflict_rules.LEDGER}
    return [
        (path, text)
        for path, text in found
        if len(text) >= SIGNIFICANT and path not in ruled and PurePosixPath(path).name != conflict_rules.LOCK
    ]


def unfinished_lines(tools: Tools, tree: Path, unfinished: Sequence[Commit]) -> list[UnfinishedLine]:
    """Find lines of unfinished work in the resolution of the pick in progress.

    A picked file can hold unfinished commits' lines around the picked change, so a resolution can
    carry them in. A line counts when the resolution adds it, an unfinished commit behind the
    picked one adds it, and neither the picked commit nor the files at HEAD hold it. Lines shorter
    than :data:`SIGNIFICANT` and the files a rule merges do not count.

    Args:
        tools: The command boundary.
        tree: The worktree, with the resolution in its files.
        unfinished: What the pick leaves out (:func:`left_out`).

    Returns:
        The lines; empty when no pick is in progress.

    """
    source: str | None = picking(tools, tree)
    if source is None or not unfinished:
        return []
    options: tuple[str, ...] = ("--unified=0", "--no-ext-diff", "--no-color", "--no-renames")
    owned: dict[str, tuple[str, ...]] = {
        text: commit.tasks
        for commit in unfinished
        for _, text in _added(_git(tools, tree, "show", "--format=", "--remerge-diff", *options, commit.sha))
    }
    own: set[str] = {text for _, text in _added(_git(tools, tree, "diff", *options, f"{source}^1", source))}
    written: list[tuple[str, str]] = _added(_git(tools, tree, "diff", *options, "HEAD"))
    new: str = tools.git(tree, ["ls-files", "--others", "--exclude-standard", "-z"], stage=STAGE).stdout
    for path in classify_tooling_paths(tools, tree, [name for name in new.split("\0") if name]).product:
        text: str = (tree / path).read_bytes().decode("utf-8", errors="replace")
        written.extend(_added("\n".join(("--- ", f"+++ b/{path}", *(f"+{line}" for line in text.splitlines())))))
    paths: list[str] = sorted({path for path, text in written if text in owned and text not in own})
    held: set[str] = {
        line.strip() for path in paths for line in _attempt(tools, tree, "show", f"HEAD:{path}").stdout.splitlines()
    }
    return [
        UnfinishedLine(path, text, owned[text])
        for path, text in dict.fromkeys(written)
        if text in owned and text not in own and text not in held
    ]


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
        brought = _pick_finished(tools, consumer, producer, wanted)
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
