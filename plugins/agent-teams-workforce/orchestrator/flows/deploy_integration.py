"""Put into a Story's branch what its deployment to AWS must not remove.

A deployment of a repository replaces its stacks with the ones the deployed branch defines, so a
branch that lacks a resource removes it. Before each synth the driver runs this command. It merges
the integration branch, then brings in the commit every other open Story of the repository last
deployed and has not merged, by the rules a Task's producers follow
(``build_integration.bring_in``): only finished Tasks' work arrives, and nothing is discarded.

It prints one JSON object. ``ok`` is false, with ``problem``, when a merge or pick conflicts, git
refuses it, or the repository's commit hooks reject it; the deploy fix resolves that in place and
the next run continues from there. Any other failure exits 1.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph

from orchestrator.core.handback_contract import COMMIT
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import Tools
from orchestrator.flows import build_integrate, build_integration, build_tree
from orchestrator.flows.build_workspace import HookRejectionError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from orchestrator.core.io import JsonValue

STAGE: Final = "deploy:synth"
SEPARATOR: Final = "="
EXIT_FAILED: Final = 1


@dataclass(frozen=True, slots=True)
class Deployed:
    """The commit another Story of the repository last deployed to AWS."""

    story: str
    commit: str


@dataclass(frozen=True, slots=True)
class Deployment:
    """The Story about to be deployed."""

    story: str
    tree: Path
    base: str
    """The integration branch's name."""
    lock: build_tree.WorktreeLock
    """The worktree's lock, which keeps every other process out of it while this object exists."""


def include(
    tools: Tools,
    deployment: Deployment,
    deployed: Sequence[Deployed],
    graph: beadgraph.Graph,
) -> list[build_integration.Integrated]:
    """Merge the integration branch and every other open Story's deployed commit into a Story's branch.

    Running it again after it succeeded does nothing, and after a conflict is resolved it continues
    with what is left. A closed Story's work is on the integration branch, so it is skipped.

    Args:
        tools: The command boundary.
        deployment: The Story about to be deployed; the caller holds its repository's deploy lock.
        deployed: What each Story of the repository last deployed.
        graph: The tracker graph.

    Returns:
        How each other Story's commit reached the branch.

    Raises:
        IntegrationConflictError: An operation already in progress still conflicts.

    ``StepError`` propagates when git or GitHub fails, and, with the operation left as it is:
    ``IntegrationConflictError``, ``IntegrationRefusedError`` and ``HookRejectionError``.

    """
    tree: Path = deployment.tree
    pending: list[str] = build_tree.unmerged(tools, tree)
    if pending:
        what: str = "the operation already in progress"
        raise build_integration.IntegrationConflictError(what, pending)
    if build_integration.in_progress(tools, tree):
        build_integration.resolve(tools, tree)
    subject: str = f"chore(deploy): Story {deployment.story} includes"
    tools.git(tree, ["fetch", "origin"], stage=STAGE)
    onto: str = f"origin/{deployment.base}"
    build_integration.merge(tools, tree, onto, f"{subject} {onto}")

    def is_closed(task: str) -> bool:
        return task in graph.beads and graph.beads[task].closed

    others: list[Deployed] = [
        other
        for other in deployed
        if other.story != deployment.story and other.story in graph.beads and not is_closed(other.story)
    ]
    consumer = build_integration.Consumer(
        deployment.story,
        f"{subject} the deployed work of Story",
        tree,
        deployment.base,
        is_closed,
    )
    return [
        build_integration.bring_in(
            tools,
            consumer,
            build_integration.Producer(
                other.story,
                other.story,
                other.commit,
                build_integrate.story_done(graph, other.story, is_closed),
            ),
        )
        for other in others
    ]


def unfinished_lines(tools: Tools, tree: Path, base: str) -> list[build_integration.UnfinishedLine]:
    """Find lines of unfinished work in the resolution of the pick in progress.

    Args:
        tools: The command boundary.
        tree: The Story's worktree.
        base: The integration branch's name.

    Returns:
        The lines; empty when no pick is in progress.

    """
    if build_integration.picking(tools, tree) is None:
        return []
    graph: beadgraph.Graph = tools.portfolio_read(STAGE, beadgraph.load, control_repo())
    unfinished: list[build_integration.Commit] = build_integrate.left_out(
        tools,
        graph,
        tree,
        base,
        lambda task: task in graph.beads and graph.beads[task].closed,
    )
    return build_integration.unfinished_lines(tools, tree, unfinished)


def _result(tools: Tools, deployment: Deployment, deployed: Sequence[Deployed]) -> dict[str, JsonValue]:
    """Run :func:`include`, and state a problem the deploy fix resolves in the worktree.

    Returns:
        The printed object.

    """
    try:
        graph: beadgraph.Graph = (
            tools.portfolio_read(STAGE, beadgraph.load, control_repo())
            if deployed
            else beadgraph.Graph(beads={}, source="", records=[])
        )
        found: list[build_integration.Integrated] = include(tools, deployment, deployed, graph)
    except build_integration.IntegrationConflictError as conflict:
        return {"ok": False, "problem": f"{conflict}; the merge or pick is in progress in {deployment.tree}"}
    except HookRejectionError as rejection:
        hooks: str = ", ".join(rejection.hooks)
        return {"ok": False, "problem": f"the commit hooks {hooks} reject the merge commit:\n{rejection.report}"}
    except build_integration.IntegrationRefusedError as refused:
        return {"ok": False, "problem": str(refused)}
    rows: list[JsonValue] = [
        {
            "story": row.task,
            "commit": row.commit,
            "method": row.method,
            "tasks": list(row.tasks),
        }
        for row in found
    ]
    return {"ok": True, "included": rows}


def _deployed(text: str) -> Deployed:
    story, separator, commit = text.partition(SEPARATOR)
    if not story or not separator or COMMIT.fullmatch(commit) is None:
        message: str = f"expected <story>{SEPARATOR}<commit>, got {text!r}"
        raise argparse.ArgumentTypeError(message)
    return Deployed(story, commit)


def main() -> int:
    """Run the command.

    Returns:
        0 when the branch was read and brought up to date, or a problem was stated; 1 otherwise.

    """
    parser = argparse.ArgumentParser(description="Put into a Story's branch what its deployment must not remove.")
    parser.add_argument("--story", required=True)
    parser.add_argument("--tree", required=True, type=Path)
    parser.add_argument("--base", required=True, help="the integration branch")
    parser.add_argument("--evidence", required=True, type=Path, help="where the commands' evidence goes")
    parser.add_argument("--deployed", action="append", default=[], type=_deployed, metavar="STORY=COMMIT")
    args: argparse.Namespace = parser.parse_args()
    tools = Tools(args.evidence)
    try:
        lock: build_tree.WorktreeLock = build_tree.WorktreeLock().take(tools, args.tree)
        deployment = Deployment(args.story, args.tree, args.base, lock)
        result: dict[str, JsonValue] = _result(tools, deployment, args.deployed)
    except StepError as error:
        sys.stdout.write(json.dumps({"ok": False, "error": str(error)}) + "\n")
        return EXIT_FAILED
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
