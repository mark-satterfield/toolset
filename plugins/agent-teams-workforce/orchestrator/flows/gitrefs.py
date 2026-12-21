"""Small git facts the build reads in a worktree: commit ancestry, uncommitted product paths and the Task trailer."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.flows.build_workspace import ToolingPaths, classify_tooling_paths

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:worktree"
TASK_TRAILER: Final = "Atw-Task"
"""The commit trailer that names the Task a build commit belongs to."""


async def is_ancestor(tools: Tools, tree: Path, commit: str, of: str) -> bool:
    """Tell whether one commit is another or an ancestor of it.

    Returns:
        True when it is.

    Raises:
        StepError: Git could not compare them.

    """
    compared: CommandResult = await tools.command(
        ["git", "merge-base", "--is-ancestor", commit, of],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    if compared.exit not in {0, 1}:
        raise StepError(STAGE, OTHER_CAUSE, (f"cannot compare {commit} with {of}: {compared.stderr.strip()}",))
    return compared.exit == 0


async def product_paths(tools: Tools, tree: Path) -> tuple[str, ...]:
    """List a worktree's uncommitted product paths.

    Returns:
        The paths.

    Raises:
        StepError: The checkpoint refuses to say who owns a path.

    """
    changed: ToolingPaths = await classify_tooling_paths(tools, tree)
    if changed.refused:
        raise StepError(STAGE, OTHER_CAUSE, changed.refused)
    return changed.product
