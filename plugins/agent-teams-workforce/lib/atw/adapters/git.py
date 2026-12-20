"""``GitCli``: the :class:`atw.ports.Git` adapter over ``git``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.command import CommandResult, run_command

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

GIT: Final = "git"


class GitError(RuntimeError):
    """A git command failed; the message holds its command line, exit code and stderr."""


async def _git(executable: str, cwd: Path, arguments: Sequence[str], *, commit: bool = False) -> str:
    variable: env.Var = env.Var.GIT_COMMIT_TIMEOUT if commit else env.Var.GIT_TIMEOUT
    result: CommandResult = await run_command([executable, *arguments], time_limit=env.seconds(variable), cwd=cwd)
    if not result.ok:
        message: str = f"git {' '.join(arguments)} in {cwd} exited {result.returncode}: {result.stderr.strip()}"
        raise GitError(message)
    return result.stdout.strip()


@dataclass(frozen=True)
class GitCli:
    """Run git in a repository or worktree."""

    executable: str = GIT

    async def worktree_add(self, repo: Path, path: Path, branch: str, base: str) -> None:
        """Add a worktree on a new branch from ``base``."""
        await _git(self.executable, repo, ["worktree", "add", "-b", branch, str(path), base])

    async def worktree_remove(self, repo: Path, path: Path) -> None:
        """Remove a worktree."""
        await _git(self.executable, repo, ["worktree", "remove", str(path)])

    async def commit(self, worktree: Path, message: str) -> str:
        """Commit every change in the worktree.

        Returns:
            The new commit id.

        """
        await _git(self.executable, worktree, ["add", "--all"])
        await _git(self.executable, worktree, ["commit", "--message", message], commit=True)
        return await _git(self.executable, worktree, ["rev-parse", "HEAD"])

    async def push(self, worktree: Path, branch: str) -> None:
        """Push a branch to origin, setting its upstream."""
        await _git(self.executable, worktree, ["push", "--set-upstream", "origin", branch], commit=True)

    async def unpushed_commits(self, worktree: Path) -> list[str]:
        """List the commits of the worktree's branch missing from every origin branch.

        Returns:
            The commit ids, newest first.

        """
        output: str = await _git(self.executable, worktree, ["rev-list", "HEAD", "--not", "--remotes=origin"])
        return output.split()

    async def head(self, repo: Path, ref: str) -> str:
        """Resolve a ref.

        Returns:
            The commit id.

        """
        return await _git(self.executable, repo, ["rev-parse", ref])
