"""``retire_bead``: the one function that deletes a bead and the files that exist only for it.

It removes the bead's worktree (``<repo>/.worktrees/<id>-<repo name>``) when its branch has no
commit missing from origin, removes the bead's work directory when the bead is an Epic, then runs
``bd delete --force``. A worktree with unpushed commits is kept and named in a WARNING.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

from atw import env

if TYPE_CHECKING:
    from atw.beads.model import Bead
    from atw.ports import Beads, Git

REPO_KEY: Final = "repoPath"
WORKTREES_DIR: Final = ".worktrees"
EPIC: Final = "epic"

_log: Final = logging.getLogger(__name__)


def worktree_path(bead: Bead) -> Path | None:
    """Return where the bead's worktree lives, or None when the bead names no repository.

    Args:
        bead: The bead.

    Returns:
        The worktree's path.

    """
    repo: str = bead.meta(REPO_KEY)
    if not repo:
        return None
    return Path(repo) / WORKTREES_DIR / f"{bead.id}-{Path(repo).name}"


async def _remove_worktree(git: Git, bead: Bead) -> None:
    path: Path | None = worktree_path(bead)
    if path is None:
        return
    exists: bool = await asyncio.get_running_loop().run_in_executor(None, path.exists)
    if not exists:
        return
    unpushed: list[str] = await git.unpushed_commits(path)
    if unpushed:
        _log.warning("kept the worktree %s of %s: %d commits are not on origin", path, bead.id, len(unpushed))
        return
    await git.worktree_remove(Path(bead.meta(REPO_KEY)), path)


async def retire_bead(beads: Beads, git: Git, bead_id: str) -> None:
    """Delete a bead with its worktree and, for an Epic, its work directory.

    Args:
        beads: The beads port.
        git: The git port.
        bead_id: The bead to delete.

    """
    bead: Bead = await beads.show(bead_id)
    await _remove_worktree(git, bead)
    if bead.type == EPIC:
        work: Path = env.path(env.Var.WORK_ROOT) / bead.id
        await asyncio.get_running_loop().run_in_executor(None, shutil.rmtree, work, True)
    await beads.delete(bead_id)
