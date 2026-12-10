"""Git utilities for the workflow scripts: git facts and mechanical git steps, printed as one JSON object.

A workflow script runs this through relayrun.py (`run -- python3 gitutils.py ...`), so what it
prints reaches the script checked. Every command prints one JSON object on stdout and exits 0;
a command that cannot do its work prints `{"error": ...}` and exits 2. Nothing here judges
anything: each command runs fixed git commands and reports what git printed.

Commands:

    facts --path P [--repo R] [--base B] [--fetch-base] [--unset-base-upstream]
        The raw facts of the tree at P: whether it is a git tree, its toplevel, git-dir and
        git-common-dir (absolute), branch (`HEAD` when detached), head commit, whether it is
        dirty and how many status lines, its upstream, and whether it is a linked worktree.
        With R, the repository's own git-common-dir, whether P belongs to it, and the
        repository's default branch. With B, how many commits HEAD has that origin/B lacks
        (`--fetch-base` fetches origin B first; `--unset-base-upstream` unsets an upstream
        that is origin/B, so nothing pushes to the default branch).
    provision --repo R --branch B (--name N | --path P) [--from-origin]
        Reuse the worktree registered for branch B or at P, or cut one at P on B from
        origin/<default>. A worktree lives inside its own repository: P must be
        R/.worktrees/<name>, and a reused tree found anywhere else is moved to P. `--name N`
        places the tree at R/.worktrees/N, so a caller names the tree and never writes the
        path. `--from-origin` stands the tree on the existing remote branch origin/B (a pull
        request's head, for example) instead of cutting B from the default branch; it fails
        when origin/B does not exist. A reused tree is left as it is. Reports the tree, its
        branch, whether it was reused, the default branch, the git-common-dir and what was
        worked around (`blocked`).
    hash-files --tree T [FILE ...]
        The git blob hash of each FILE in T (`missing` when it is not a file), and
        `treeDigest`: the SHA-256 of HEAD, the status and the content of every changed or
        untracked file, which changes exactly when the work tree changes. Every file is hashed
        by one `git hash-object` call per batch of paths, with each path's own filters.
    snapshot --tree T
        `git add -A` then `git write-tree`: the tree id the work tree can be restored to.
    changed --tree T --since ID
        `git add -A`, then every path whose staged content differs from the tree ID.
    restore --tree T --to ID
        Put the work tree back at the tree ID, documentation excepted (.md, .mdx, .rst, .adoc,
        anything under docs/), and report whether only documentation now differs from it.
    cleanup-merged-pr --worktree W [--wait SECONDS]
        Clean up after the pull request of the linked worktree W. Reads W's branch and its
        main repository locally with git, and asks GitHub only for the state of the most
        recent pull request whose head is that branch (`gh pr list --head <branch> --state
        all`, in the repository); an OPEN one is read again after 2 minutes, the interval
        doubling to at most 15 minutes, until it is MERGED or CLOSED or SECONDS run out, so
        many waiting shepherds stay inside GitHub's hourly API budget. MERGED: W is removed
        (`git worktree remove --force`, since anything left in a merged PR's tree is a
        leftover), then `git worktree prune`, then the local branch is deleted (`git branch
        -D`, since a squash-merged branch is never an ancestor of main), then the GitHub
        branch when GitHub's delete-on-merge has not already removed it (`git push origin
        --delete`). CLOSED, still OPEN after the wait, no pull request, or a
        path that is not a linked worktree on a feature branch: nothing is deleted, and the
        notes say why. The primary working tree, main, the default branch and the branch
        the primary tree has checked out are never touched. Reports the state, what was
        removed, and every failure with git's exact message; it exits 0 whatever the PR's
        state, and 2 only when it could not run (gh missing, origin naming no GitHub
        repository, gh failing).
    sweep-merged --repo R [--branch B ...] [--fetch]
        Remove every local branch of R whose work is already on the default branch, with its
        worktree and its GitHub branch. A branch has landed when its most recent pull request
        is MERGED, when it has commits of its own whose content origin/<default> already holds
        (`git cherry` shows none missing, or merging it into origin/<default> changes no file:
        work landed as new commits), or when it has no commits of its own. It is kept when its
        pull request is OPEN, when it or origin/<branch> holds work the default branch lacks,
        or when its worktree has uncommitted changes. A worktree whose git index or HEAD
        changed in the last hour is kept too (a session may be working in it), except for the
        branches named with --branch, which are the caller's own. `--fetch` runs `git fetch
        origin --prune` first. The primary working tree, main, the default branch and the
        primary tree's branch are never touched. Reports, per branch, why it landed or was
        kept and what was removed.

Every git and gh command runs with a time limit: ATW_GIT_TIMEOUT seconds (default 120), cut to
what is left of `--deadline-seconds` when it is given before the command name. A command that
runs out of time is stopped with every process it started and fails the run with the end of
what it printed; what it changed is then unknown, so it is never repeated automatically, and a
later run rereads the state before it acts again. `cleanup-merged-pr --wait` counts the time
its reads take, not only its pauses, and stops waiting when the deadline leaves no more time.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Runs the resolved git executable with a separate argv and no shell.
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence
    from types import FrameType

DOC_SUFFIXES: Final[tuple[str, ...]] = (".md", ".mdx", ".rst", ".adoc")
WORKTREES_DIRNAME: Final[str] = ".worktrees"
POLL_FIRST_SECONDS: Final[int] = 120
POLL_MAX_SECONDS: Final[int] = 900
PR_ENDED: Final[frozenset[str]] = frozenset({"MERGED", "CLOSED"})
RECENT_SECONDS: Final[int] = 3600
LS_REMOTE_NO_MATCH: Final[int] = 2
GITHUB_URL: Final[re.Pattern[str]] = re.compile(r"github\.com[:/](?P<owner>[^/]+)/(?P<name>[^/]+?)(?:\.git)?/?$")
GIT_TIMEOUT_ENV: Final[str] = "ATW_GIT_TIMEOUT"
GIT_TIMEOUT_DEFAULT_SECONDS: Final[float] = 120.0
STOP_GRACE_SECONDS: Final[float] = 5.0
DIAGNOSTIC_CHARS: Final[int] = 2000
HASH_BATCH_PATHS: Final[int] = 512
ACTIVE_DEADLINE: Final[contextvars.ContextVar[float | None]] = contextvars.ContextVar(
    "gitutils_active_deadline",
    default=None,
)


class GitError(Exception):
    """A git command this script needs failed."""


class GitTimeoutError(GitError):
    """A git or gh command did not finish in time; what it changed is unknown."""


class TreeFacts(TypedDict):
    """The raw facts of one tree, and what the `facts` command adds to them."""

    path: str
    exists: bool
    isGitTree: bool
    toplevel: NotRequired[str]
    gitDir: NotRequired[str | None]
    gitCommonDir: NotRequired[str | None]
    isLinkedWorktree: NotRequired[bool]
    branch: NotRequired[str | None]
    head: NotRequired[str | None]
    dirty: NotRequired[bool]
    statusLines: NotRequired[int]
    upstream: NotRequired[str | None]
    upstreamIsBase: NotRequired[bool]
    base: NotRequired[str]
    aheadOfBase: NotRequired[int | None]
    repo: NotRequired[str]
    repoGitCommonDir: NotRequired[str | None]
    sameRepository: NotRequired[bool]
    defaultBranch: NotRequired[str | None]
    notes: NotRequired[list[str]]


class Worktree(TypedDict):
    """One worktree `git worktree list --porcelain` registers."""

    worktree: str
    branch: str | None


class ProvisionResult(TypedDict):
    """What the `provision` command established."""

    ok: bool
    worktree: str
    branch: str
    reused: bool
    defaultBranch: str
    gitCommonDir: str | None
    blocked: list[str]


class DigestState(TypedDict):
    """What the `hash-files` tree digest is computed over."""

    head: str | None
    status: list[str]
    content: dict[str, str]


class HashFilesResult(TypedDict):
    """The blob hashes and the work tree digest the `hash-files` command reports."""

    files: dict[str, str]
    treeDigest: str
    changedPaths: int


class SnapshotResult(TypedDict):
    """The tree id the `snapshot` command recorded."""

    tree: str


class ChangedResult(TypedDict):
    """The paths the `changed` command found differing from a snapshot."""

    changedFiles: list[str]


class RestoreResult(TypedDict):
    """Whether the `restore` command left only documentation differing from a snapshot."""

    restored: bool
    remaining: list[str]
    snapshot: str


class PullRequest(TypedDict):
    """A pull request's number, state and head commit, as gh reports them."""

    number: int
    state: str
    head: str


class CleanupResult(TypedDict):
    """What the `cleanup-merged-pr` command found and removed."""

    worktree: str
    repo: str | None
    branch: str | None
    pr: int | None
    state: str | None
    waitedSeconds: int
    removedWorktree: str | None
    deletedBranch: str | None
    deletedRemote: str | None
    notes: list[str]
    failures: list[str]


class SweptBranch(TypedDict):
    """One local branch the `sweep-merged` command judged, and what it removed."""

    branch: str
    worktree: str | None
    pr: int | None
    prState: str | None
    prHead: str | None
    ownCommits: int | None
    landed: str | None
    kept: str | None
    removedWorktree: bool
    deletedBranch: bool
    deletedRemote: bool
    failures: list[str]


class SweepResult(TypedDict):
    """What the `sweep-merged` command found and removed in one repository."""

    repo: str
    defaultBranch: str
    branches: list[SweptBranch]
    notes: list[str]


class ErrorResult(TypedDict):
    """The payload a command that could not do its work prints."""

    error: str
    command: str


type CommandResult = (
    TreeFacts
    | ProvisionResult
    | HashFilesResult
    | SnapshotResult
    | ChangedResult
    | RestoreResult
    | CleanupResult
    | SweepResult
)


def failure_message(tree: str, argv: Sequence[str], done: subprocess.CompletedProcess[str]) -> str:
    """Describe a git command that exited non-zero.

    Args:
        tree: The directory git ran in.
        argv: The git arguments.
        done: The completed process.

    Returns:
        The message, naming the command, the tree, the exit status and what git printed.

    """
    detail: str = (done.stderr or done.stdout).strip()
    return f"git {' '.join(argv)} in {tree} exited {done.returncode}: {detail}"


@contextlib.contextmanager
def deadline_scope(seconds: float) -> Generator[None]:
    """Bound every git and gh command started inside the block by a monotonic deadline.

    A deadline already in force is kept when it is earlier, so a caller's budget is never extended.

    Args:
        seconds: How long from now the commands may run in total.

    Yields:
        Nothing; the deadline holds until the block ends.

    Raises:
        ValueError: When seconds is not positive and finite.

    """
    if not 0 < seconds < math.inf:
        message: str = f"a deadline must be positive and finite seconds, got {seconds}"
        raise ValueError(message)
    expires: float = time.monotonic() + seconds
    current: float | None = ACTIVE_DEADLINE.get()
    token: contextvars.Token[float | None] = ACTIVE_DEADLINE.set(expires if current is None else min(current, expires))
    try:
        yield
    finally:
        ACTIVE_DEADLINE.reset(token)


def remaining_seconds() -> float | None:
    """Return the seconds left of the deadline in force, or None when there is none.

    Returns:
        The seconds left (zero or less once it has passed), or None.

    """
    expires: float | None = ACTIVE_DEADLINE.get()
    return None if expires is None else expires - time.monotonic()


def configured_timeout() -> float:
    """Return the per-command time limit ATW_GIT_TIMEOUT sets.

    Returns:
        The limit in seconds.

    Raises:
        GitError: When the variable is not a positive, finite number.

    """
    raw: str = os.environ.get(GIT_TIMEOUT_ENV, str(GIT_TIMEOUT_DEFAULT_SECONDS))
    try:
        limit: float = float(raw)
    except ValueError as exc:
        message: str = f"{GIT_TIMEOUT_ENV} must be a number of seconds, got {raw!r}"
        raise GitError(message) from exc
    if not 0 < limit < math.inf:
        message = f"{GIT_TIMEOUT_ENV} must be positive and finite, got {raw!r}"
        raise GitError(message)
    return limit


def command_timeout(shown: str) -> float:
    """Return the time limit for one command: the configured limit, cut to the deadline in force.

    Args:
        shown: The command as reported.

    Returns:
        The limit in seconds.

    Raises:
        GitTimeoutError: When the deadline passed before the command started; it is not run.

    """
    limit: float = configured_timeout()
    left: float | None = remaining_seconds()
    if left is None:
        return limit
    if left <= 0:
        message: str = f"the deadline passed before {shown} started; it was not run"
        raise GitTimeoutError(message)
    return min(limit, left)


def signal_shared_group() -> None:
    """Send SIGTERM to this process's own group, which a caller gave it, without stopping this process.

    The caller that made the group keeps its own authority to kill all of it.
    """
    previous: Callable[[int, FrameType | None], object] | int | None = signal.signal(
        signal.SIGTERM,
        signal.SIG_IGN,
    )
    try:
        os.killpg(os.getpgrp(), signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)


def terminate_children(process: subprocess.Popen[str], *, own_group: bool) -> None:
    """Ask a child and everything it started to stop.

    Args:
        process: The child.
        own_group: Whether the child leads a process group of its own.

    """
    if own_group:
        os.killpg(process.pid, signal.SIGTERM)
        return
    if threading.current_thread() is threading.main_thread():
        signal_shared_group()
        return
    process.terminate()


def stop_process(process: subprocess.Popen[str], *, own_group: bool) -> None:
    """Stop a child that is still running, with the processes it started, then reap it.

    SIGTERM first; SIGKILL after STOP_GRACE_SECONDS. When the child leads its own group, whatever is left
    of that group is then killed too, so nothing it started keeps running or holds its pipes. A child that
    already exited is left alone.

    Args:
        process: The child.
        own_group: Whether the child leads a process group of its own.

    """
    if process.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        terminate_children(process, own_group=own_group)
    try:
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        process.wait()
    if own_group:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def separate_group() -> bool:
    """Whether a child gets a process group of its own.

    When a caller started this process as the leader of its own group, children stay in that group,
    so the caller's group kill also stops them. Otherwise each child gets its own group, so this process
    can stop everything the child started.

    Returns:
        True when the child gets its own group.

    """
    return os.getpgrp() != os.getpid()


def timeout_message(shown: str, limit: float, printed: str) -> str:
    """Describe a command that ran out of time, with the end of what it printed.

    Args:
        shown: The command as reported.
        limit: The time limit it had.
        printed: What it printed before it was stopped.

    Returns:
        The message.

    """
    tail: str = printed.strip()[-DIAGNOSTIC_CHARS:]
    return (
        f"{shown} did not finish within {limit:.0f}s and was stopped with the processes it started; what it"
        f" changed is unknown, so it is not repeated: reread the state before acting again. Last output: {tail}"
    )


def drain_stopped(process: subprocess.Popen[str]) -> str:
    """Collect what a stopped child printed, waiting at most STOP_GRACE_SECONDS, and close its pipes.

    A process the child started can outlive it and keep a pipe open; the wait is bounded so that process
    cannot hold this one, and whatever it would still print is dropped.

    Args:
        process: The child, already reaped.

    Returns:
        Its standard error, or its standard output when that is empty; empty when the drain ran out of time.

    """
    try:
        partial_out, partial_err = process.communicate(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        return ""
    return partial_err or partial_out


def run_bounded(argv: list[str], cwd: str | None, shown: str) -> subprocess.CompletedProcess[str]:
    """Run one command with the time limit command_timeout gives, stopping it and its children on timeout.

    An interruption (for example KeyboardInterrupt) stops the command the same way before it propagates.

    Args:
        argv: The resolved executable and its arguments.
        cwd: The directory it runs in, or None for this process's.
        shown: The command as reported.

    Returns:
        The completed process, text mode, whatever its exit status.

    Raises:
        GitTimeoutError: When the command ran out of time.

    """
    limit: float = command_timeout(shown)
    own_group: bool = separate_group()
    process: subprocess.Popen[str] = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - Resolved executable and separate argv; shell disabled.
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        process_group=0 if own_group else None,
    )
    try:
        stdout, stderr = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired as exc:
        stop_process(process, own_group=own_group)
        raise GitTimeoutError(timeout_message(shown, limit, drain_stopped(process))) from exc
    finally:
        stop_process(process, own_group=own_group)
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def git(tree: str, *argv: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run one git command in a tree, within the time limit command_timeout gives.

    Args:
        tree: The directory git runs in (`git -C`).
        *argv: The git arguments.
        check: Raise GitError on a non-zero exit.

    Returns:
        The completed process, text mode.

    Raises:
        GitError: When git is not on PATH, when check is set and git exits non-zero, or when git ran out of
            time (GitTimeoutError, whatever check is: a timeout is never an answer).

    """
    executable: str | None = shutil.which("git")
    if executable is None:
        missing: str = "the git executable is not on PATH"
        raise GitError(missing)
    shown: str = f"git {' '.join(argv)} in {tree}"
    done: subprocess.CompletedProcess[str] = run_bounded([executable, "-C", tree, *argv], None, shown)
    if check and done.returncode != 0:
        raise GitError(failure_message(tree, argv, done))
    return done


def out(tree: str, *argv: str) -> str | None:
    """Return the stripped stdout of a git command, or None when it fails.

    Args:
        tree: The directory git runs in.
        *argv: The git arguments.

    Returns:
        The output, or None.

    """
    done: subprocess.CompletedProcess[str] = git(tree, *argv, check=False)
    return done.stdout.strip() if done.returncode == 0 else None


def is_doc(path: str) -> bool:
    """Whether a path is documentation, which a restore leaves alone.

    Args:
        path: A repository-relative path.

    Returns:
        True for a documentation path.

    """
    return path.lower().endswith(DOC_SUFFIXES) or path.startswith("docs/") or "/docs/" in path


def absolute(tree: str, value: str | None) -> str | None:
    """Make a git path absolute against the tree.

    Args:
        tree: The tree git printed it for.
        value: The path git printed.

    Returns:
        The real absolute path, or None.

    """
    if not value:
        return None
    joined: str = value if Path(value).is_absolute() else str(Path(tree) / value)
    return os.path.realpath(joined)


def main_repository(tree: str) -> Path:
    """Find the main repository folder of a tree: the folder holding its git-common-dir.

    A repository's name, and so its type, is this folder's name, never a worktree folder's name. Git's
    GitError reaches the caller when the tree is not inside a git working tree.

    Args:
        tree: Any path inside the main clone or one of its worktrees.

    Returns:
        The main repository folder.

    """
    common: str = git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return Path(common).parent


def default_branch(repo: str) -> str | None:
    """Find the repository's default branch: origin/HEAD, else main, else master.

    Args:
        repo: The repository.

    Returns:
        The branch name, or None.

    """
    head: str | None = out(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head:
        return head.removeprefix("origin/")
    for name in ("main", "master"):
        for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
            if out(repo, "rev-parse", "--verify", "--quiet", ref):
                return name
    return None


def status_lines(tree: str) -> list[str]:
    """Return the `git status --porcelain` lines of a tree.

    Args:
        tree: The tree.

    Returns:
        The lines.

    Raises:
        GitError: When git status fails.

    """
    argv: tuple[str, ...] = ("status", "--porcelain")
    done: subprocess.CompletedProcess[str] = git(tree, *argv, check=False)
    if done.returncode != 0:
        raise GitError(failure_message(tree, argv, done))
    return [line for line in done.stdout.splitlines() if line.strip()]


def tree_facts(path: str) -> TreeFacts:
    """Read the raw facts of one tree.

    Args:
        path: The tree.

    Returns:
        The facts; `isGitTree` false when git does not know the path.

    """
    if not Path(path).is_dir():
        return {"path": path, "exists": False, "isGitTree": False}
    top: str | None = out(path, "rev-parse", "--show-toplevel")
    if top is None:
        return {"path": path, "exists": True, "isGitTree": False}
    git_dir: str | None = absolute(path, out(path, "rev-parse", "--git-dir"))
    common: str | None = absolute(path, out(path, "rev-parse", "--git-common-dir"))
    lines: list[str] = status_lines(path)
    return {
        "path": path,
        "exists": True,
        "isGitTree": True,
        "toplevel": os.path.realpath(top),
        "gitDir": git_dir,
        "gitCommonDir": common,
        "isLinkedWorktree": bool(git_dir and common and git_dir != common),
        "branch": out(path, "rev-parse", "--abbrev-ref", "HEAD"),
        "head": out(path, "rev-parse", "HEAD"),
        "dirty": bool(lines),
        "statusLines": len(lines),
        "upstream": out(
            path,
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            "@{u}",
        ),
    }


def cmd_facts(args: argparse.Namespace) -> TreeFacts:
    """Run the `facts` command.

    Args:
        args: The parsed arguments.

    Returns:
        The facts.

    """
    notes: list[str] = []
    path: str = args.path
    base: str = args.base
    repo: str = args.repo
    if base and args.fetch_base and Path(path).is_dir():
        fetched: subprocess.CompletedProcess[str] = git(path, "fetch", "origin", base, check=False)
        if fetched.returncode != 0:
            notes.append(
                f"git fetch origin {base} failed: {fetched.stderr.strip()}",
            )
    facts: TreeFacts = tree_facts(path)
    if base and facts.get("isGitTree"):
        base_ref: str = f"origin/{base}"
        facts["upstreamIsBase"] = facts.get("upstream") == base_ref
        if facts["upstreamIsBase"] and args.unset_base_upstream:
            git(path, "branch", "--unset-upstream")
            notes.append(f"the branch tracked {base_ref}; its upstream was unset")
            facts["upstream"] = None
        ahead: str | None = out(path, "rev-list", "--count", f"{base_ref}..HEAD")
        facts["base"] = base
        facts["aheadOfBase"] = int(ahead) if ahead is not None and ahead.isdigit() else None
    if repo:
        repo_common: str | None = absolute(
            repo,
            out(repo, "rev-parse", "--git-common-dir"),
        )
        facts["repo"] = repo
        facts["repoGitCommonDir"] = repo_common
        facts["sameRepository"] = bool(
            repo_common and repo_common == facts.get("gitCommonDir"),
        )
        facts["defaultBranch"] = default_branch(repo) if repo_common else None
    facts["notes"] = notes
    return facts


def registered_worktrees(repo: str) -> list[Worktree]:
    """List the worktrees `git worktree list --porcelain` registers.

    Args:
        repo: The repository.

    Returns:
        One {worktree, branch} per registered tree (branch without refs/heads/, or None).

    """
    trees: list[Worktree] = []
    for block in git(repo, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        worktree: str | None = None
        branch: str | None = None
        for line in block.splitlines():
            if line.startswith("worktree "):
                worktree = line[len("worktree ") :]
            elif line.startswith("branch "):
                branch = line[len("branch ") :].removeprefix("refs/heads/")
        if worktree:
            trees.append({"worktree": worktree, "branch": branch})
    return trees


def cut_worktree(
    repo: str,
    branch: str,
    path: str,
    default: str,
    blocked: list[str],
) -> None:
    """Fetch, fast-forward the main tree when it is safe, and add the worktree.

    Args:
        repo: The repository.
        branch: The feature branch.
        path: Where the worktree goes.
        default: The default branch.
        blocked: Where to note what was worked around.

    Raises:
        GitError: When the worktree cannot be added.

    """
    fetched: subprocess.CompletedProcess[str] = git(repo, "fetch", "origin", default, check=False)
    if fetched.returncode != 0:
        blocked.append(f"git fetch origin {default} failed: {fetched.stderr.strip()}")
    origin_ref: str = f"origin/{default}"
    has_origin: str | None = out(
        repo,
        "rev-parse",
        "--verify",
        "--quiet",
        f"refs/remotes/{origin_ref}",
    )
    if has_origin and out(repo, "rev-parse", "--abbrev-ref", "HEAD") == default:
        behind: str | None = out(repo, "rev-list", "--count", f"HEAD..{origin_ref}")
        if not status_lines(repo) and behind and behind.isdigit() and int(behind) > 0:
            merged: subprocess.CompletedProcess[str] = git(repo, "merge", "--ff-only", origin_ref, check=False)
            if merged.returncode != 0:
                blocked.append(
                    f"the main tree could not fast-forward: {merged.stderr.strip()}",
                )
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    add: tuple[str, ...]
    if out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"):
        add = ("worktree", "add", path, branch)
    else:
        start: str = origin_ref if has_origin else default
        if not has_origin:
            blocked.append(
                f"{origin_ref} does not exist; the branch was cut from the local {default}",
            )
        add = ("worktree", "add", "--no-track", "-b", branch, path, start)
    added: subprocess.CompletedProcess[str] = git(repo, *add, check=False)
    if added.returncode != 0:
        raise GitError(failure_message(repo, add, added))


def checkout_from_origin(repo: str, branch: str, path: str, blocked: list[str]) -> None:
    """Fetch origin/<branch> and add the worktree on that existing remote branch.

    A local branch of that name is checked out as it is, and a difference from origin is
    noted; otherwise the local branch is created from origin/<branch>, tracking it.

    Args:
        repo: The repository.
        branch: The remote branch, for example a pull request's head.
        path: Where the worktree goes.
        blocked: Where to note what was worked around.

    Raises:
        GitError: When origin/<branch> cannot be fetched or the worktree cannot be added.

    """
    fetched: subprocess.CompletedProcess[str] = git(repo, "fetch", "origin", branch, check=False)
    remote_ref: str = f"origin/{branch}"
    remote_head: str | None = out(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote_ref}")
    if not remote_head:
        msg: str = f"{remote_ref} does not exist: git fetch origin {branch} said {fetched.stderr.strip()!r}"
        raise GitError(msg)
    if fetched.returncode != 0:
        blocked.append(f"git fetch origin {branch} failed; using the {remote_ref} already fetched")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    add: tuple[str, ...]
    local_head: str | None = out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if local_head:
        add = ("worktree", "add", path, branch)
        if local_head != remote_head:
            blocked.append(f"the local {branch} ({local_head[:12]}) differs from {remote_ref} ({remote_head[:12]})")
    else:
        add = ("worktree", "add", "--track", "-b", branch, path, remote_ref)
    added: subprocess.CompletedProcess[str] = git(repo, *add, check=False)
    if added.returncode != 0:
        raise GitError(failure_message(repo, add, added))


def planned_path(repo: str, name: str | None, path: str | None) -> str:
    """Return where the worktree belongs: R/.worktrees/<name>, from --name or --path.

    Args:
        repo: The repository.
        name: The tree's name under R/.worktrees, or None when a path is given.
        path: The tree's full path, or None when a name is given.

    Returns:
        The path.

    Raises:
        GitError: When the name is not one path component, or the path is not R/.worktrees/<name>.

    """
    home: Path = Path(repo).resolve() / WORKTREES_DIRNAME
    if name is not None:
        if name in {"", ".", ".."} or Path(name).name != name:
            msg: str = f"--name {name!r} is not a single directory name"
            raise GitError(msg)
        return str(home / name)
    planned: str = path or ""
    if Path(planned).resolve().parent != home:
        msg = f"{planned} is not {home}/<name>; a worktree lives inside its own repository"
        raise GitError(msg)
    return planned


def require_default_branch(repo: str) -> str:
    """Return the repository's default branch, which provisioning cannot do without.

    Args:
        repo: The repository.

    Returns:
        The branch name.

    Raises:
        GitError: When the repository has no origin/HEAD, main or master.

    """
    default: str | None = default_branch(repo)
    if not default:
        msg: str = f"{repo} has no origin/HEAD, main or master to find its default branch by"
        raise GitError(msg)
    return default


def reuse_worktree(repo: str, branch: str, path: str, home: Path, blocked: list[str]) -> str | None:
    """Find the worktree registered for the branch or at the path, moving it under home.

    Args:
        repo: The repository.
        branch: The feature branch.
        path: Where the worktree belongs.
        home: The repository's worktrees directory.
        blocked: Where to note what was worked around.

    Returns:
        The reused tree (the path when it was moved there), or None when none is registered.

    """
    planned: str = os.path.realpath(path)
    reused_tree: str | None = next(
        (
            t["worktree"]
            for t in registered_worktrees(repo)
            if t["branch"] == branch or os.path.realpath(t["worktree"]) == planned
        ),
        None,
    )
    if reused_tree and Path(reused_tree).resolve().parent != home:
        moved: subprocess.CompletedProcess[str] = git(repo, "worktree", "move", reused_tree, path, check=False)
        if moved.returncode == 0:
            return path
        blocked.append(
            f"{reused_tree} could not be moved to {path}: {moved.stderr.strip()}",
        )
    return reused_tree


def share_hooks(repo: str, tree: str) -> None:
    """Make commits in a linked worktree run the primary tree's commit hooks.

    A relative `core.hooksPath` (for example `.beads/hooks`) is taken from the root of the tree a
    commit runs in, and an ignored hook folder does not exist in a linked worktree, so git would run
    no hook there. The worktree's own configuration then names the primary tree's hook folder by
    its absolute path; the primary tree's configuration is left as it is.

    Args:
        repo: The primary tree.
        tree: The linked worktree.

    A git failure here raises the GitError that `git` raises.

    """
    hooks_argv: tuple[str, ...] = ("rev-parse", "--path-format=absolute", "--git-path", "hooks")
    primary_hooks: str = git(repo, *hooks_argv).stdout.strip()
    if git(tree, *hooks_argv).stdout.strip() == primary_hooks:
        return
    git(repo, "config", "extensions.worktreeConfig", "true")
    git(tree, "config", "--worktree", "core.hooksPath", primary_hooks)


def cmd_provision(args: argparse.Namespace) -> ProvisionResult:
    """Run the `provision` command.

    Args:
        args: The parsed arguments.

    Returns:
        What was established.

    """
    repo: str = args.repo
    branch: str = args.branch
    path: str = planned_path(repo, args.name, args.path)
    blocked: list[str] = []
    home: Path = Path(repo).resolve() / WORKTREES_DIRNAME
    default: str = require_default_branch(repo)
    reused_tree: str | None = reuse_worktree(repo, branch, path, home, blocked)
    tree: str = reused_tree or path
    if not reused_tree and args.from_origin:
        checkout_from_origin(repo, branch, path, blocked)
    elif not reused_tree:
        cut_worktree(repo, branch, path, default, blocked)
    share_hooks(repo, tree)
    facts: TreeFacts = tree_facts(tree)
    on: str = facts.get("branch") or ""
    ok: bool = bool(facts.get("isGitTree")) and on not in {"", "HEAD", default}
    if not ok:
        blocked.append(
            f"the tree {tree} is on {on or 'no branch'!r}, not a feature branch",
        )
    return {
        "ok": ok,
        "worktree": os.path.realpath(tree) if Path(tree).is_dir() else tree,
        "branch": on,
        "reused": reused_tree is not None,
        "defaultBranch": default,
        "gitCommonDir": facts.get("gitCommonDir"),
        "blocked": blocked,
    }


def hash_batch(tree: str, paths: Sequence[str]) -> dict[str, str]:
    """Return the git blob hash of each file in one `git hash-object` call, each with its path's filters.

    Args:
        tree: The tree.
        paths: Existing files, relative to the tree.

    Returns:
        The hash of each path.

    Raises:
        GitError: When git fails or prints a different number of hashes than paths.

    """
    printed: list[str] = git(tree, "hash-object", "--", *paths).stdout.split()
    if len(printed) != len(paths):
        message: str = f"git hash-object in {tree} printed {len(printed)} hashes for {len(paths)} paths"
        raise GitError(message)
    return dict(zip(paths, printed, strict=True))


def blob_hashes(tree: str, paths: Iterable[str]) -> dict[str, str]:
    """Return the git blob hash of each path, or `missing` when it is not a file, hashing each path once.

    Args:
        tree: The tree.
        paths: Paths relative to the tree; repeats are hashed once.

    Returns:
        The hash, or "missing", of each distinct path.

    """
    distinct: list[str] = sorted(set(paths))
    present: list[str] = [rel for rel in distinct if (Path(tree) / rel).is_file()]
    batches: list[list[str]] = [
        present[start : start + HASH_BATCH_PATHS] for start in range(0, len(present), HASH_BATCH_PATHS)
    ]
    hashes: dict[str, str] = dict.fromkeys(distinct, "missing")
    hashes.update(pair for batch in batches for pair in hash_batch(tree, batch).items())
    return hashes


def cmd_hash_files(args: argparse.Namespace) -> HashFilesResult:
    """Run the `hash-files` command.

    Args:
        args: The parsed arguments.

    Returns:
        The hashes and the tree digest.

    """
    tree: str = args.tree
    names: list[str] = args.files
    raw: str = git(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    entries: list[str] = [e for e in raw.split("\0") if e]
    changed: set[str] = set()
    origin_next: bool = False
    for e in entries:
        if origin_next:
            origin_next = False
            continue
        changed.add(e[3:])
        origin_next = e[:1] in {"R", "C"}
    hashes: dict[str, str] = blob_hashes(tree, [*names, *changed])
    files: dict[str, str] = {f: hashes[f] for f in names}
    state: DigestState = {
        "head": out(tree, "rev-parse", "HEAD"),
        "status": entries,
        "content": {p: hashes[p] for p in sorted(changed)},
    }
    digest: str = hashlib.sha256(
        json.dumps(state, sort_keys=True).encode("utf-8"),
    ).hexdigest()
    return {"files": files, "treeDigest": digest, "changedPaths": len(changed)}


def cmd_snapshot(args: argparse.Namespace) -> SnapshotResult:
    """Run the `snapshot` command.

    Args:
        args: The parsed arguments.

    Returns:
        The tree id.

    """
    tree: str = args.tree
    git(tree, "add", "-A")
    return {"tree": git(tree, "write-tree").stdout.strip()}


def differing(tree: str, snapshot: str) -> list[tuple[str, str]]:
    """List the (status, path) pairs where the staged tree differs from a snapshot.

    Args:
        tree: The tree.
        snapshot: The snapshot tree id.

    Returns:
        The pairs.

    """
    git(tree, "add", "-A")
    text: str = git(
        tree,
        "diff",
        "--cached",
        "--no-renames",
        "--name-status",
        snapshot,
    ).stdout
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        status, _, path = line.partition("\t")
        if path:
            pairs.append((status.strip(), path))
    return pairs


def cmd_changed(args: argparse.Namespace) -> ChangedResult:
    """Run the `changed` command.

    Args:
        args: The parsed arguments.

    Returns:
        The paths that differ from the snapshot.

    """
    tree: str = args.tree
    since: str = args.since
    return {"changedFiles": sorted({p for _, p in differing(tree, since)})}


def cmd_restore(args: argparse.Namespace) -> RestoreResult:
    """Run the `restore` command.

    Args:
        args: The parsed arguments.

    Returns:
        Whether only documentation now differs from the snapshot, and what still does.

    """
    tree: str = args.tree
    snapshot: str = args.to
    for status, path in differing(tree, snapshot):
        if is_doc(path):
            continue
        if status == "A":
            git(tree, "rm", "-f", "-q", "--", path)
        else:
            git(
                tree,
                "restore",
                f"--source={snapshot}",
                "--staged",
                "--worktree",
                "--",
                path,
            )
    remaining: list[str] = [p for _, p in differing(tree, snapshot) if not is_doc(p)]
    return {"restored": not remaining, "remaining": remaining, "snapshot": snapshot}


def pr_number(pr: PullRequest) -> int:
    """Return a pull request's number, which orders pull requests by recency.

    Args:
        pr: The pull request.

    Returns:
        Its number.

    """
    return pr["number"]


def gh_head_pr(repo: str, branch: str) -> PullRequest | None:
    """Read the most recent pull request whose head is the branch, with gh, in the repository.

    Args:
        repo: The main repository, whose origin is the pull request's GitHub repository.
        branch: The head branch.

    Returns:
        The number and state of the most recent such pull request, or None when there is none.

    Raises:
        GitError: When gh is not on PATH, origin names no GitHub repository, gh fails or runs out of time.

    """
    executable: str | None = shutil.which("gh")
    if executable is None:
        missing: str = "the gh executable is not on PATH"
        raise GitError(missing)
    slug: str = github_slug(repo)
    shown: str = f"gh pr list --head {branch} --state all --repo {slug}"
    argv: list[str] = [executable, "pr", "list", "--head", branch, "--state", "all", "--repo", slug]
    argv += ["--json", "number,state,headRefOid", "--limit", "100"]
    done: subprocess.CompletedProcess[str] = run_bounded(argv, repo, shown)
    if done.returncode != 0:
        msg: str = f"{shown} exited {done.returncode}: {(done.stderr or done.stdout).strip()}"
        raise GitError(msg)
    try:
        listed: list[dict[str, object]] = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        msg = f"{shown} printed no JSON: {exc}"
        raise GitError(msg) from exc
    prs: list[PullRequest] = [
        {
            "number": int(str(p.get("number", 0))),
            "state": str(p.get("state", "")),
            "head": str(p.get("headRefOid", "")),
        }
        for p in listed
    ]
    return max(prs, key=pr_number, default=None)


def github_slug(repo: str) -> str:
    """Return the OWNER/REPO that the repository's origin names on GitHub.

    Args:
        repo: The repository.

    Returns:
        OWNER/REPO.

    Raises:
        GitError: When origin is missing or names no GitHub repository.

    """
    url: str = git(repo, "remote", "get-url", "origin").stdout.strip()
    match: re.Match[str] | None = GITHUB_URL.search(url)
    if match is None:
        msg: str = f"origin of {repo} is {url!r}, which names no GitHub repository"
        raise GitError(msg)
    return f"{match.group('owner')}/{match.group('name')}"


def wait_limit(wait: int) -> float:
    """Return how long a pull request may be waited for: the wait asked for, cut to the deadline in force.

    Under a deadline, one full per-command limit (configured_timeout) is held back from the wait, so the
    last read still has its own time to answer instead of starting with the deadline already spent.

    Args:
        wait: The seconds asked for.

    Returns:
        The seconds that may be waited, never negative.

    """
    left: float | None = remaining_seconds()
    if left is None:
        return float(wait)
    return max(0.0, min(float(wait), left - configured_timeout()))


def await_pr_end(repo: str, branch: str, wait: int) -> tuple[PullRequest | None, int]:
    """Read the branch's pull request until it is MERGED or CLOSED, or the wait runs out.

    The first poll comes after POLL_FIRST_SECONDS and each later interval doubles up to POLL_MAX_SECONDS;
    the last poll lands on the end of the wait. The wait is measured on the monotonic clock, so the time
    each read takes counts against it, and it never runs past the deadline in force. A read that fails while
    wait remains is retried at the next poll (a read changes nothing); the last read must succeed.

    Args:
        repo: The main repository.
        branch: The head branch.
        wait: How many seconds an OPEN pull request is waited for (0 reads once).

    Returns:
        The last pull request read (None when the branch has none) and the whole seconds waited.

    Raises:
        GitError: When the last read fails.

    """
    started: float = time.monotonic()
    limit: float = wait_limit(wait)
    interval: int = POLL_FIRST_SECONDS
    while True:
        try:
            current: PullRequest | None = gh_head_pr(repo, branch)
        except GitError:
            if time.monotonic() - started >= limit:
                raise
        else:
            if current is None or current["state"] in PR_ENDED or time.monotonic() - started >= limit:
                return current, int(time.monotonic() - started)
        time.sleep(max(0.0, min(float(interval), limit - (time.monotonic() - started))))
        interval = min(interval * 2, POLL_MAX_SECONDS)


def protected_branches(repo: str, trees: list[Worktree]) -> set[str]:
    """Return the branches a cleanup never touches: main, the default branch, the primary tree's branch.

    Args:
        repo: The main repository.
        trees: Its registered worktrees, the primary tree first.

    Returns:
        The branch names.

    """
    names: set[str] = {"main"}
    default: str | None = default_branch(repo)
    if default:
        names.add(default)
    primary: str | None = trees[0]["branch"] if trees else None
    if primary:
        names.add(primary)
    return names


def linked_worktree(worktree: str, result: CleanupResult) -> tuple[str, str] | None:
    """Read the worktree's branch and main repository locally, or say why it is not cleaned up.

    Args:
        worktree: The path given.
        result: Where the reason is recorded when the path is not a linked worktree on a branch.

    Returns:
        (main repository, branch), or None.

    """
    facts: TreeFacts = tree_facts(worktree)
    if not facts.get("isLinkedWorktree", False):
        result["notes"].append(f"{worktree} is not a linked worktree; nothing deleted")
        return None
    trees: list[Worktree] = registered_worktrees(worktree)
    repo: str = trees[0]["worktree"]
    branch: str = facts.get("branch") or ""
    result["repo"] = repo
    result["branch"] = branch or None
    if branch in {"", "HEAD"} or branch in protected_branches(repo, trees):
        named: str = branch or "no branch"
        result["notes"].append(
            f"{worktree} is on {named}, which is detached, main, the default branch or the primary tree's branch;"
            " nothing deleted",
        )
        return None
    return repo, branch


def clean_merged(repo: str, worktree: str, branch: str, result: CleanupResult) -> None:
    """Remove a merged pull request's worktree, prune, delete its local branch with -D, then its GitHub branch.

    A squash-merged branch is never an ancestor of main, so -D; anything left in the tree is a leftover,
    so --force. The branch is kept when the worktree could not be removed, since git refuses to delete
    a checked-out branch. The GitHub branch is deleted only when GitHub still has it (delete-on-merge
    usually removed it already).

    Args:
        repo: The main repository.
        worktree: The pull request's worktree.
        branch: The pull request's head branch.
        result: Where what was removed or failed is recorded.

    """
    removal: tuple[str, ...] = ("worktree", "remove", "--force", worktree)
    removed: subprocess.CompletedProcess[str] = git(repo, *removal, check=False)
    if removed.returncode == 0:
        result["removedWorktree"] = worktree
    else:
        result["failures"].append(failure_message(repo, removal, removed))
    pruned: subprocess.CompletedProcess[str] = git(repo, "worktree", "prune", check=False)
    if pruned.returncode != 0:
        result["failures"].append(failure_message(repo, ("worktree", "prune"), pruned))
    if removed.returncode != 0:
        result["notes"].append(f"the branch {branch} was kept because its worktree was not removed")
        return
    deleted: subprocess.CompletedProcess[str] = git(repo, "branch", "-D", branch, check=False)
    if deleted.returncode != 0:
        result["failures"].append(failure_message(repo, ("branch", "-D", branch), deleted))
        return
    result["deletedBranch"] = branch
    delete_remote_branch(repo, branch, result)


def delete_remote_branch(repo: str, branch: str, result: CleanupResult) -> None:
    """Delete the GitHub branch of a merged pull request when GitHub still has it.

    `git ls-remote --exit-code` exits 2 when origin has no such branch, which is the usual case after
    GitHub's delete-on-merge.

    Args:
        repo: The main repository.
        branch: The pull request's head branch.
        result: Where what was removed or failed is recorded.

    """
    lookup: tuple[str, ...] = ("ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}")
    listed: subprocess.CompletedProcess[str] = git(repo, *lookup, check=False)
    if listed.returncode == LS_REMOTE_NO_MATCH:
        result["notes"].append(f"GitHub had already deleted the branch {branch}")
        return
    if listed.returncode != 0:
        result["failures"].append(failure_message(repo, lookup, listed))
        return
    push: tuple[str, ...] = ("push", "origin", "--delete", branch)
    pushed: subprocess.CompletedProcess[str] = git(repo, *push, check=False)
    if pushed.returncode != 0:
        result["failures"].append(failure_message(repo, push, pushed))
        return
    result["deletedRemote"] = branch


def cmd_cleanup_merged_pr(args: argparse.Namespace) -> CleanupResult:
    """Run the `cleanup-merged-pr` command.

    Args:
        args: The parsed arguments.

    Returns:
        The pull request's state and what was removed, or why nothing was.

    Raises:
        GitError: When --wait is negative.

    """
    worktree: str = os.path.realpath(args.worktree)
    wait: int = args.wait
    if wait < 0:
        msg: str = f"--wait must not be negative, got {wait}"
        raise GitError(msg)
    result: CleanupResult = {
        "worktree": worktree,
        "repo": None,
        "branch": None,
        "pr": None,
        "state": None,
        "waitedSeconds": 0,
        "removedWorktree": None,
        "deletedBranch": None,
        "deletedRemote": None,
        "notes": [],
        "failures": [],
    }
    found: tuple[str, str] | None = linked_worktree(worktree, result)
    if found is None:
        return result
    repo, branch = found
    current, result["waitedSeconds"] = await_pr_end(repo, branch, wait)
    if current is None:
        result["notes"].append(f"no pull request has {branch} as its head; nothing deleted")
        return result
    result["pr"] = current["number"]
    result["state"] = current["state"]
    if current["state"] == "MERGED" and not merged_head_holds(repo, branch, current):
        result["notes"].append(
            f"{branch} has commits after pull request #{current['number']}'s head that the default branch lacks;"
            " nothing deleted",
        )
    elif current["state"] == "MERGED":
        clean_merged(repo, worktree, branch, result)
    else:
        result["notes"].append(f"pull request #{current['number']} is {current['state']}; nothing deleted")
    return result


def merged_head_holds(repo: str, ref: str, pr: PullRequest) -> bool:
    """Whether a merged pull request carried everything on the ref.

    True when the ref is the pull request's head commit or an ancestor of it, or when the default
    branch holds the ref's content anyway; False when the ref has commits made after the head.

    Args:
        repo: The repository.
        ref: The branch, or origin/<branch>.
        pr: The merged pull request whose head is that branch.

    Returns:
        True when deleting the ref loses nothing.

    """
    head: str = pr["head"]
    tip: str | None = out(repo, "rev-parse", "--verify", "--quiet", ref)
    if tip is None or tip == head:
        return True
    if head and git(repo, "merge-base", "--is-ancestor", tip, head, check=False).returncode == 0:
        return True
    base: str | None = default_branch(repo)
    return base is not None and content_landed(repo, f"origin/{base}", ref)


def content_landed(repo: str, base_ref: str, ref: str) -> bool:
    """Whether the default branch already holds every change a ref makes, however it got there.

    `git cherry` finds commits applied as the same patch; a merge of the ref into the base that
    changes no file finds work squashed or landed as new commits.

    Args:
        repo: The repository.
        base_ref: The default branch's remote ref (origin/<default>).
        ref: The branch ref.

    Returns:
        True when nothing in the ref is missing from the base.

    """
    cherry: str | None = out(repo, "cherry", base_ref, ref)
    if cherry is not None and not any(line.startswith("+") for line in cherry.splitlines()):
        return True
    merged: subprocess.CompletedProcess[str] = git(repo, "merge-tree", "--write-tree", base_ref, ref, check=False)
    if merged.returncode != 0:
        return False
    lines: list[str] = merged.stdout.splitlines()
    return bool(lines) and lines[0].strip() == out(repo, "rev-parse", f"{base_ref}^{{tree}}")


def recently_active(worktree: str) -> bool:
    """Whether the worktree's git index or HEAD changed within RECENT_SECONDS.

    Args:
        worktree: The linked worktree.

    Returns:
        True when a session may be working in it.

    """
    git_dir: str | None = absolute(worktree, out(worktree, "rev-parse", "--git-dir"))
    if git_dir is None:
        return False
    stamps: list[float] = [
        (Path(git_dir) / name).stat().st_mtime for name in ("index", "HEAD") if (Path(git_dir) / name).exists()
    ]
    return bool(stamps) and time.time() - max(stamps) < RECENT_SECONDS


def landing(repo: str, base_ref: str, entry: SweptBranch) -> str | None:
    """Decide whether a branch has landed, recording the evidence on the entry.

    Args:
        repo: The repository.
        base_ref: origin/<default>.
        entry: The branch being judged; its pr, prState, ownCommits and kept are filled in.

    Returns:
        How it landed (pr-merged, content-on-default, no-own-commits), or None when it is kept.

    """
    branch: str = entry["branch"]
    try:
        pr: PullRequest | None = gh_head_pr(repo, branch)
    except GitError as exc:
        entry["failures"].append(str(exc))
        pr = None
    if pr is not None:
        entry["pr"] = pr["number"]
        entry["prState"] = pr["state"]
        entry["prHead"] = pr["head"]
    own: str | None = out(repo, "rev-list", "--count", f"{base_ref}..{branch}")
    entry["ownCommits"] = int(own) if own is not None and own.isdigit() else None
    if pr is not None and pr["state"] == "OPEN":
        entry["kept"] = f"pull request #{pr['number']} is OPEN"
        return None
    if pr is not None and pr["state"] == "MERGED":
        if merged_head_holds(repo, branch, pr):
            return "pr-merged"
        entry["kept"] = f"it has commits after pull request #{pr['number']}'s head that {base_ref} lacks"
        return None
    if entry["ownCommits"] == 0:
        return "no-own-commits"
    if content_landed(repo, base_ref, branch):
        return "content-on-default"
    entry["kept"] = f"{entry['ownCommits']} commit(s) hold work {base_ref} lacks"
    return None


def remote_holds_work(repo: str, base_ref: str, branch: str) -> bool:
    """Whether origin/<branch> exists and holds work the default branch lacks.

    Args:
        repo: The repository.
        base_ref: origin/<default>.
        branch: The branch.

    Returns:
        True when deleting the GitHub branch would lose work.

    """
    remote: str = f"refs/remotes/origin/{branch}"
    if out(repo, "rev-parse", "--verify", "--quiet", remote) is None:
        return False
    ahead: str | None = out(repo, "rev-list", "--count", f"{base_ref}..{remote}")
    return ahead not in {None, "0"} and not content_landed(repo, base_ref, remote)


def remove_landed(repo: str, entry: SweptBranch, *, own: bool) -> None:
    """Remove a landed branch's worktree, local branch and GitHub branch, or record why it is kept.

    Args:
        repo: The repository.
        entry: The landed branch; what was removed or kept is recorded on it.
        own: The caller named the branch, so a recently active worktree is still removed.

    """
    branch: str = entry["branch"]
    tree: str | None = entry["worktree"]
    if tree and Path(tree).is_dir():
        # Before git status, which rewrites the index and so its timestamp.
        if not own and recently_active(tree):
            entry["kept"] = f"its worktree {tree} changed in the last {RECENT_SECONDS // 60} minutes"
            return
        if status_lines(tree):
            entry["kept"] = f"its worktree {tree} has uncommitted changes"
            return
        removal: tuple[str, ...] = ("worktree", "remove", "--force", tree)
        removed: subprocess.CompletedProcess[str] = git(repo, *removal, check=False)
        if removed.returncode != 0:
            entry["failures"].append(failure_message(repo, removal, removed))
            return
        entry["removedWorktree"] = True
    git(repo, "worktree", "prune", check=False)
    deleted: subprocess.CompletedProcess[str] = git(repo, "branch", "-D", branch, check=False)
    if deleted.returncode != 0:
        entry["failures"].append(failure_message(repo, ("branch", "-D", branch), deleted))
        return
    entry["deletedBranch"] = True
    if out(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") is None:
        return
    push: tuple[str, ...] = ("push", "origin", "--delete", branch)
    pushed: subprocess.CompletedProcess[str] = git(repo, *push, check=False)
    if pushed.returncode == 0:
        entry["deletedRemote"] = True
    else:
        entry["failures"].append(failure_message(repo, push, pushed))


def cmd_sweep_merged(args: argparse.Namespace) -> SweepResult:
    """Run the `sweep-merged` command.

    Args:
        args: The parsed arguments.

    Returns:
        Every branch judged, why it landed or was kept, and what was removed.

    """
    repo: str = registered_worktrees(os.path.realpath(args.repo))[0]["worktree"]
    default: str = require_default_branch(repo)
    base_ref: str = f"origin/{default}"
    result: SweepResult = {"repo": repo, "defaultBranch": default, "branches": [], "notes": []}
    if args.fetch:
        fetched: subprocess.CompletedProcess[str] = git(repo, "fetch", "origin", "--prune", check=False)
        if fetched.returncode != 0:
            result["notes"].append(failure_message(repo, ("fetch", "origin", "--prune"), fetched))
    trees: list[Worktree] = registered_worktrees(repo)
    protected: set[str] = protected_branches(repo, trees)
    tree_of: dict[str, str] = {t["branch"]: t["worktree"] for t in trees if t["branch"]}
    named: list[str] = args.branch or []
    listed: str = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout
    for branch in named or listed.split():
        if branch in protected:
            result["notes"].append(f"{branch} is main, the default branch or the primary tree's branch; untouched")
            continue
        entry: SweptBranch = {
            "branch": branch,
            "worktree": tree_of.get(branch),
            "pr": None,
            "prState": None,
            "prHead": None,
            "ownCommits": None,
            "landed": None,
            "kept": None,
            "removedWorktree": False,
            "deletedBranch": False,
            "deletedRemote": False,
            "failures": [],
        }
        result["branches"].append(entry)
        entry["landed"] = landing(repo, base_ref, entry)
        if entry["landed"] is None:
            continue
        if remote_holds_work(repo, base_ref, branch) and not (
            entry["landed"] == "pr-merged"
            and merged_head_holds(
                repo,
                f"origin/{branch}",
                {"number": entry["pr"] or 0, "state": "MERGED", "head": entry["prHead"] or ""},
            )
        ):
            entry["kept"] = f"origin/{branch} holds work {base_ref} lacks"
            continue
        remove_landed(repo, entry, own=branch in named)
    git(repo, "worktree", "prune", check=False)
    return result


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--deadline-seconds",
        type=float,
        default=None,
        help="the most seconds every git and gh command of this run may take together",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    facts: argparse.ArgumentParser = sub.add_parser("facts", help="the raw git facts of a tree")
    facts.add_argument("--path", required=True)
    facts.add_argument("--repo", default="")
    facts.add_argument("--base", default="")
    facts.add_argument("--fetch-base", action="store_true")
    facts.add_argument("--unset-base-upstream", action="store_true")
    prov: argparse.ArgumentParser = sub.add_parser("provision", help="reuse or cut the worktree for a branch")
    prov.add_argument("--repo", required=True)
    prov.add_argument("--branch", required=True)
    where = prov.add_mutually_exclusive_group(required=True)
    where.add_argument("--name", help="the tree's directory name under <repo>/.worktrees")
    where.add_argument("--path", help="the tree's full path, which must be <repo>/.worktrees/<name>")
    prov.add_argument("--from-origin", action="store_true", help="stand the tree on the existing origin/<branch>")
    hashes: argparse.ArgumentParser = sub.add_parser("hash-files", help="blob hashes and the work tree digest")
    hashes.add_argument("--tree", required=True)
    hashes.add_argument("files", nargs="*")
    snap: argparse.ArgumentParser = sub.add_parser("snapshot", help="record the work tree as a tree id")
    snap.add_argument("--tree", required=True)
    chg: argparse.ArgumentParser = sub.add_parser("changed", help="the paths that differ from a tree id")
    chg.add_argument("--tree", required=True)
    chg.add_argument("--since", required=True)
    rest: argparse.ArgumentParser = sub.add_parser("restore", help="put the work tree back at a tree id")
    rest.add_argument("--tree", required=True)
    rest.add_argument("--to", required=True)
    clean: argparse.ArgumentParser = sub.add_parser("cleanup-merged-pr", help="remove a merged pull request's worktree")
    clean.add_argument("--worktree", required=True, help="the pull request's linked worktree")
    clean.add_argument("--wait", type=int, default=0, help="seconds to wait for an OPEN pull request to end")
    sweep: argparse.ArgumentParser = sub.add_parser("sweep-merged", help="remove branches whose work has landed")
    sweep.add_argument("--repo", required=True, help="the repository, or any of its worktrees")
    sweep.add_argument("--branch", action="append", help="judge only this branch (repeatable): the caller's own")
    sweep.add_argument("--fetch", action="store_true", help="git fetch origin --prune first")
    return parser


COMMANDS: Final[dict[str, Callable[[argparse.Namespace], CommandResult]]] = {
    "facts": cmd_facts,
    "provision": cmd_provision,
    "hash-files": cmd_hash_files,
    "snapshot": cmd_snapshot,
    "changed": cmd_changed,
    "restore": cmd_restore,
    "cleanup-merged-pr": cmd_cleanup_merged_pr,
    "sweep-merged": cmd_sweep_merged,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point: prints one JSON object.

    Args:
        argv: The command line, or None for `sys.argv`.

    Returns:
        0 when the command did its work, 2 when it could not.

    """
    args: argparse.Namespace = build_parser().parse_args(argv)
    command: str = args.command
    deadline: float | None = args.deadline_seconds
    try:
        scope: contextlib.AbstractContextManager[None] = (
            contextlib.nullcontext() if deadline is None else deadline_scope(deadline)
        )
        with scope:
            result: CommandResult = COMMANDS[command](args)
    except (GitError, OSError, ValueError) as exc:
        failure: ErrorResult = {"error": str(exc), "command": command}
        sys.stdout.write(json.dumps(failure) + "\n")
        return 2
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
