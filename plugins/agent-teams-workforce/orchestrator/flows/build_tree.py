"""Keep one Task at a time in a Story's worktree, and one Task's uncommitted work out of another's commit.

A dispatch holds the worktree's lock (:class:`WorktreeLock`) from before its first step that uses
the tree until its process ends. Under the lock :func:`enter` settles whose uncommitted work the
tree holds. The owner record (``atw-owner.json`` in the worktree's git directory) names the Tasks
that own it; only this module writes it. When another Task owns uncommitted product changes, they
are parked: saved exactly as a commit under ``refs/atw/parked/<owners>``, read back, and only then
taken out of the tree. When a parked Task comes back, its changes are put back uncommitted and
their ref is removed only after they apply. Where they conflict with the commits made since, the
applied record (``atw-unparked.json``) says they were put back, and the resolution stands; a parked
change the resolution did not keep is kept under ``refs/atw/set-aside/<task>/`` before the parked
ref goes. Tooling changes the checkpoint preserves stay where they are, and a path whose ownership
the checkpoint refuses is never parked: it raises.
"""

from __future__ import annotations

import fcntl
import json
import tempfile
import uuid
from pathlib import Path
from typing import IO, TYPE_CHECKING, Final, Self

from typeguard import check_type

from orchestrator.core.handback_contract import CONTENTION_CAUSE, OTHER_CAUSE
from orchestrator.core.io import write_json
from orchestrator.core.models import StepError
from orchestrator.flows.build_workspace import ToolingPaths, Workspace, classify_tooling_paths

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:worktree"
LOCK_FILE: Final = "atw-worktree.lock"
OWNER_FILE: Final = "atw-owner.json"
APPLIED_FILE: Final = "atw-unparked.json"
"""Names the parked commit a conflicted put-back applied, so its resolution is never applied over again."""
PARKED: Final = "refs/atw/parked/"
SET_ASIDE: Final = "refs/atw/set-aside/"
"""Keeps work a build took out of its worktree and does not put back: a resolution it cannot use, or a refactor."""
OWNER_SEPARATOR: Final = "+"
"""Joins the owners in a parked ref's name, when one tree holds the inseparable work of several Tasks."""
TASK_TRAILER: Final = "Atw-Task"


def git_directory(tools: Tools, tree: Path) -> Path:
    """Find a worktree's own git directory.

    Returns:
        The absolute directory.

    """
    return Path(tools.git(tree, ["rev-parse", "--absolute-git-dir"], stage=STAGE).stdout.strip())


def is_ancestor(tools: Tools, tree: Path, commit: str, of: str) -> bool:
    """Tell whether one commit is another or an ancestor of it.

    Returns:
        True when it is.

    Raises:
        StepError: Git could not compare them.

    """
    compared: CommandResult = tools.command(
        ["git", "merge-base", "--is-ancestor", commit, of],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    if compared.exit not in {0, 1}:
        raise StepError(STAGE, OTHER_CAUSE, (f"cannot compare {commit} with {of}: {compared.stderr.strip()}",))
    return compared.exit == 0


class WorktreeLock:
    """The exclusive use of one worktree by this process, released when the process ends."""

    def __init__(self) -> None:
        """Hold no worktree yet."""
        self._handle: IO[str] | None = None

    @property
    def held(self) -> bool:
        """Whether this process holds its worktree."""
        return self._handle is not None

    def take(self, tools: Tools, tree: Path) -> Self:
        """Take the worktree without waiting.

        Returns:
            This lock.

        Raises:
            StepError: Another process is using the worktree; it is transient, never the Task's failure.

        """
        path: Path = git_directory(tools, tree) / LOCK_FILE
        handle: IO[str] = path.open("a", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            handle.close()
            raise StepError(STAGE, CONTENTION_CAUSE, (f"another process is using the worktree {tree}",)) from error
        self._handle = handle
        return self

    def release(self) -> None:
        """Give the worktree back before the process ends."""
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def owners(tools: Tools, tree: Path) -> tuple[str, ...]:
    """Read the Tasks that own a worktree's uncommitted work.

    Returns:
        The Task ids; empty when no Task is recorded.

    """
    record: Path = git_directory(tools, tree) / OWNER_FILE
    if not record.is_file():
        return ()
    stored: object = json.loads(record.read_text(encoding="utf-8"))
    return tuple(check_type(check_type(stored, dict[str, list[str]])["tasks"], list[str]))


def record_owners(tools: Tools, tree: Path, tasks: Sequence[str]) -> None:
    """Record the Tasks that own a worktree's uncommitted work; no Task removes the record."""
    record: Path = git_directory(tools, tree) / OWNER_FILE
    if tasks:
        write_json(record, {"tasks": list(tasks)})
        return
    record.unlink(missing_ok=True)


def product_paths(tools: Tools, tree: Path) -> tuple[str, ...]:
    """List a worktree's uncommitted product paths.

    Returns:
        The paths.

    Raises:
        StepError: The checkpoint refuses to say who owns a path.

    """
    changed: ToolingPaths = classify_tooling_paths(tools, tree)
    if changed.refused:
        raise StepError(STAGE, OTHER_CAUSE, changed.refused)
    return changed.product


def saved_tree(tools: Tools, tree: Path, paths: Sequence[str]) -> str:
    """Write HEAD with the given paths as they are in the worktree, through an index of its own.

    Each call's index is its own file, so a reader without the worktree's lock never disturbs a save.

    Returns:
        The tree id.

    """
    with tempfile.TemporaryDirectory() as folder:
        index: Path = Path(folder) / "index"

        def git(*arguments: str) -> CommandResult:
            return tools.command(["env", f"GIT_INDEX_FILE={index}", "git", *arguments], stage=STAGE, cwd=tree)

        git("read-tree", "HEAD")
        git("update-index", "--add", "--remove", "--replace", "--", *paths)
        return git("write-tree").stdout.strip()


def _existing(tools: Tools, tree: Path, ref: str) -> str:
    found: CommandResult = tools.command(
        ["git", "rev-parse", "--verify", "--quiet", ref],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    return found.stdout.strip()


def park(tools: Tools, tree: Path, tasks: Sequence[str]) -> str | None:
    """Save the owners' uncommitted product work under their ref, then take exactly that work out of the tree.

    A run that stopped after the save and before the tree was cleared is finished: the ref stands
    on this HEAD and holds every path still uncommitted exactly as the tree does.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds.
        tasks: The Tasks that own the work.

    Returns:
        The ref, or None when the tree holds no uncommitted product work.

    Raises:
        StepError: The ref already holds other work, or what it holds is not what the tree holds.
            Nothing in the tree was changed.

    """
    paths: tuple[str, ...] = product_paths(tools, tree)
    if not paths:
        return None
    ref: str = PARKED + OWNER_SEPARATOR.join(tasks)
    if _existing(tools, tree, ref):
        if not _holds(tools, tree, ref, paths):
            raise StepError(STAGE, OTHER_CAUSE, (f"{ref} already holds other work; nothing was changed in {tree}",))
        _take_out(tools, tree, paths)
        return ref
    trailers: str = "\n".join(f"{TASK_TRAILER}: {task}" for task in tasks)
    _save_and_take_out(tools, tree, ref, f"Uncommitted work of {', '.join(tasks)}\n\n{trailers}", paths)
    return ref


def _save_and_take_out(tools: Tools, tree: Path, ref: str, message: str, paths: Sequence[str]) -> None:
    """Save paths under a new ref, read it back, and only then take them out of the tree.

    Raises:
        StepError: The ref does not hold what the tree holds; nothing in the tree was changed.

    """
    saved: str = saved_tree(tools, tree, paths)
    commit: str = tools.git(tree, ["commit-tree", saved, "-p", "HEAD", "-m", message], stage=STAGE).stdout.strip()
    tools.git(tree, ["update-ref", ref, commit, ""], stage=STAGE)
    if not _holds(tools, tree, ref, paths):
        raise StepError(STAGE, OTHER_CAUSE, (f"{ref} does not hold what {tree} holds; nothing was changed in it",))
    _take_out(tools, tree, paths)


def set_aside(tools: Tools, tree: Path, task: str, reason: str, keep: Callable[[str], bool] = lambda _: False) -> str:
    """Take the uncommitted product work out of a worktree and keep it under a ref of its own.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds, with no unmerged path.
        task: The Task whose build set it aside.
        reason: Why, for the saved commit's message.
        keep: Whether a path stays in the worktree.

    Returns:
        The ref, or an empty string when there was nothing to take out.

    """
    paths: list[str] = [path for path in product_paths(tools, tree) if not keep(path)]
    if not paths:
        return ""
    ref: str = f"{SET_ASIDE}{task}/{uuid.uuid4().hex}"
    _save_and_take_out(tools, tree, ref, f"Set aside by {task}: {reason}", paths)
    return ref


def set_aside_paths(tools: Tools, tree: Path, paths: Sequence[str], reason: str) -> str:
    """Take uncommitted paths out of a worktree and keep them under a ref of their own.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds, with no unmerged path.
        paths: The uncommitted paths to take out.
        reason: Why, for the saved commit's message.

    Returns:
        The ref, or an empty string when there was nothing to take out.

    """
    if not paths:
        return ""
    ref: str = f"{SET_ASIDE}tooling/{uuid.uuid4().hex}"
    _save_and_take_out(tools, tree, ref, f"Set aside: {reason}", paths)
    return ref


def _holds(tools: Tools, tree: Path, ref: str, paths: Sequence[str]) -> bool:
    """Tell whether a parked ref stands on HEAD and holds the given paths exactly as the tree does.

    Returns:
        True when taking those paths out of the tree loses nothing.

    """
    if _existing(tools, tree, f"{ref}^") != _existing(tools, tree, "HEAD"):
        return False
    literal: list[str] = [f":(literal){path}" for path in paths]
    differs: CommandResult = tools.command(
        ["git", "diff", "--quiet", "--no-ext-diff", saved_tree(tools, tree, paths), ref, "--", *literal],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    return differs.exit == 0


def _take_out(tools: Tools, tree: Path, paths: Sequence[str]) -> None:
    """Return exactly the given parked paths to their state in HEAD."""
    literal: list[str] = [f":(literal){path}" for path in paths]
    listed: str = tools.git(tree, ["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *paths], stage=STAGE).stdout
    tracked: set[str] = {name for name in listed.split("\0") if name}
    added: list[str] = [path for path in paths if path not in tracked]
    if added:
        tools.git(tree, ["update-index", "--force-remove", "--", *added], stage=STAGE)
        for path in added:
            (tree / path).unlink(missing_ok=True)
    kept: list[str] = [pathspec for pathspec, path in zip(literal, paths, strict=True) if path in tracked]
    if kept:
        tools.git(tree, ["restore", "--source=HEAD", "--staged", "--worktree", "--", *kept], stage=STAGE)


def parked_ref(tools: Tools, tree: Path, task: str) -> str | None:
    """Find the ref that holds a Task's parked work.

    Returns:
        The ref, or None when the Task has none.

    """
    listed: str = tools.git(tree, ["for-each-ref", "--format=%(refname)", PARKED], stage=STAGE).stdout
    return next(
        (ref for ref in listed.splitlines() if task in ref.removeprefix(PARKED).split(OWNER_SEPARATOR)),
        None,
    )


def unmerged(tools: Tools, tree: Path) -> list[str]:
    """List the paths a worktree's index holds as unmerged.

    Returns:
        The paths.

    """
    listed: str = tools.git(tree, ["diff", "--name-only", "--diff-filter=U", "-z"], stage=STAGE).stdout
    return sorted({path for path in listed.split("\0") if path})


def unpark(tools: Tools, tree: Path, task: str) -> list[str]:
    """Put a Task's parked work back into its worktree, uncommitted.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds, with no uncommitted product work.
        task: The Task.

    Returns:
        The paths in conflict, left unmerged with the ref kept; empty when there was nothing to put
        back or all of it applied, and the ref is removed.

    Raises:
        StepError: Git could not apply the work for another reason than a conflict.

    """
    ref: str | None = parked_ref(tools, tree, task)
    if ref is None:
        return []
    commit: str = _existing(tools, tree, ref)
    applied: CommandResult = tools.command(
        ["git", "cherry-pick", "--no-commit", commit],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    conflicts: list[str] = unmerged(tools, tree)
    if conflicts:
        write_json(git_directory(tools, tree) / APPLIED_FILE, {"commit": commit})
        return conflicts
    if applied.exit:
        raise StepError(STAGE, OTHER_CAUSE, (f"{ref} could not be put back: {applied.stderr.strip()[-2000:]}",))
    finish_unpark(tools, tree, ref)
    return []


def _applied(tools: Tools, tree: Path, ref: str) -> bool:
    """Tell whether a conflicted put-back of a parked ref's commit already happened in the tree.

    Returns:
        True when the applied record names the commit the ref holds.

    """
    record: Path = git_directory(tools, tree) / APPLIED_FILE
    if not record.is_file():
        return False
    stored: object = json.loads(record.read_text(encoding="utf-8"))
    return check_type(stored, dict[str, str]).get("commit") == _existing(tools, tree, ref)


def finish_unpark(tools: Tools, tree: Path, ref: str) -> None:
    """Leave restored work uncommitted and unstaged, then remove its ref and the applied record."""
    commit: str = _existing(tools, tree, ref)
    listed: str = tools.git(
        tree,
        ["diff-tree", "-r", "-z", "--name-only", "--no-commit-id", commit],
        stage=STAGE,
    ).stdout
    paths: list[str] = [f":(literal){path}" for path in listed.split("\0") if path]
    if paths:
        tools.git(tree, ["reset", "--quiet", "HEAD", "--", *paths], stage=STAGE)
    tools.git(tree, ["update-ref", "-d", ref, commit], stage=STAGE)
    (git_directory(tools, tree) / APPLIED_FILE).unlink(missing_ok=True)


def enter(tools: Tools, workspace: Workspace, task: str) -> list[str]:
    """Settle a worktree's uncommitted work for the Task that now uses it.

    Uncommitted work no Task owns becomes this Task's. Another Task's is parked. This Task's own
    parked work is put back, with every other owner of it.

    Args:
        tools: The command boundary.
        workspace: The Story's worktree, whose lock the caller holds.
        task: The Task.

    Returns:
        The paths in conflict when this Task's parked work could not be put back cleanly.

    """
    tree: Path = workspace.tree
    current: tuple[str, ...] = owners(tools, tree)
    if task in current:
        return _resume_unpark(tools, tree, task)
    if current:
        park(tools, tree, current)
    ref: str | None = parked_ref(tools, tree, task)
    back: list[str] = [task] if ref is None else ref.removeprefix(PARKED).split(OWNER_SEPARATOR)
    record_owners(tools, tree, back)
    return unpark(tools, tree, task)


def parked_paths(tools: Tools, tree: Path, ref: str) -> set[str]:
    """List the paths a parked ref changes.

    Returns:
        The paths.

    """
    listed: str = tools.git(tree, ["diff-tree", "-r", "-z", "--name-only", "--no-commit-id", ref], stage=STAGE).stdout
    return {path for path in listed.split("\0") if path}


def _resume_unpark(tools: Tools, tree: Path, task: str) -> list[str]:
    """Finish putting a Task's parked work back after a run stopped on the way or a conflict was resolved.

    Returns:
        The paths still in conflict; empty when nothing was left to do or it is done.

    """
    ref: str | None = parked_ref(tools, tree, task)
    if ref is None:
        return []
    conflicts: list[str] = unmerged(tools, tree)
    if conflicts:
        return conflicts
    present: set[str] = set(product_paths(tools, tree))
    if not present and not _applied(tools, tree, ref):
        return unpark(tools, tree, task)
    _complete(tools, tree, task, ref, present)
    finish_unpark(tools, tree, ref)
    return []


def _complete(tools: Tools, tree: Path, task: str, ref: str, present: set[str]) -> None:
    """Bring every parked change the tree lacks back into it, or keep it where a resolution replaced it.

    A parked path the tree holds as HEAD does, where HEAD differs from the parked commit, is one of
    two cases. Where the commits made since parking left the path as the parked commit's parent has
    it, putting the work back changed it cleanly, so the change is missing: it is put back from the
    ref. Where those commits changed it too, putting the work back conflicted there and its
    resolution kept the committed side: the resolution stands, and the parked commit is kept under
    ``refs/atw/set-aside/<task>/`` so no change of it is lost when its parked ref goes.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds, with no unmerged path.
        task: The Task whose work is parked.
        ref: Its parked ref.
        present: The uncommitted product paths of the tree.

    """
    missing: list[str] = [f":(literal){path}" for path in sorted(parked_paths(tools, tree, ref) - present)]
    if not missing:
        return
    differing: list[str] = _names(tools, tree, "HEAD", ref, missing)
    if not differing:
        return
    literal: list[str] = [f":(literal){path}" for path in differing]
    moved: set[str] = set(_names(tools, tree, f"{ref}^", "HEAD", literal))
    untouched: list[str] = [f":(literal){path}" for path in differing if path not in moved]
    if untouched:
        tools.git(tree, ["restore", f"--source={ref}", "--staged", "--worktree", "--", *untouched], stage=STAGE)
    if moved:
        commit: str = _existing(tools, tree, ref)
        tools.git(tree, ["update-ref", f"{SET_ASIDE}{task}/{uuid.uuid4().hex}", commit, ""], stage=STAGE)


def _names(tools: Tools, tree: Path, before: str, after: str, pathspecs: Sequence[str]) -> list[str]:
    """List the given paths that differ between two commits.

    Returns:
        The paths.

    """
    listed: str = tools.git(
        tree,
        ["diff", "--name-only", "-z", "--no-renames", before, after, "--", *pathspecs],
        stage=STAGE,
    ).stdout
    return sorted({path for path in listed.split("\0") if path})
