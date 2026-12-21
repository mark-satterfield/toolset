"""The ports a flow and its steps reach the outside world through: bd, git, claude, cdk, AWS, GitHub.

The item process builds one :class:`StepContext` from the environment (:func:`live_ports`) and
hands it to the flow in its ``RunContext``; every step reads it as ``StepRun.ports``. A step never
builds an adapter of its own, so a test replaces every outside system by passing fakes here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import portfolio_bootstrap  # ruff: ignore[unused-import] - Imported for its sys.path setup.

# isort: split
# portfolio_bootstrap puts lib/ and the pipeline-contracts scripts directory on sys.path; these imports follow it.
from atw import env
from atw.adapters.aws import AwsCli
from atw.adapters.bd import BdCli
from atw.adapters.cdk import CdkCli
from atw.adapters.claude import ClaudeCli
from atw.adapters.git import GitCli
from atw.adapters.github import GitHubCli
from driver_surface_types import TERMINATE_GRACE

if TYPE_CHECKING:
    from atw.ports import Aws, Beads, Cdk, ClaudeSessions, Git, GitHub


@dataclass(frozen=True)
class StepContext:
    """One port per outside system."""

    beads: Beads
    git: Git
    claude: ClaudeSessions
    cdk: Cdk
    aws: Aws
    github: GitHub


def live_ports(control: Path | None = None) -> StepContext:
    """Build the real adapters.

    Args:
        control: The repository whose beads database is the central one; None for
            ``ATW_CONTROL_REPO``, else the working directory.

    Returns:
        The ports over ``bd``, ``git``, ``claude``, ``npx aws-cdk@latest``, ``aws`` and ``gh``.

    """
    central: str | None = env.get(env.Var.CONTROL_REPO)
    repository: Path | None = control if control is not None else (Path(central) if central else None)
    return StepContext(
        beads=BdCli(cwd=repository),
        git=GitCli(),
        claude=ClaudeCli(grace=TERMINATE_GRACE),
        cdk=CdkCli(),
        aws=AwsCli(),
        github=GitHubCli(pr_command=env.get(env.Var.PR_COMMAND)),
    )
