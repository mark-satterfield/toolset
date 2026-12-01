"""Put into a Story's branch what its deployment to AWS must not remove.

A deployment of a repository replaces its stacks with the ones the deployed branch defines, so a
branch that lacks a resource removes it. Before each synth the driver runs this command. It merges
the integration branch, then brings in the commit every other open Story of the repository last
deployed and has not merged, by the rules a Task's producers follow
(``build_integration.bring_in``): only finished Tasks' work arrives, and nothing is discarded.

With ``--detached`` the tree is the throwaway worktree another repository's deployment makes of the
integration branch to deploy a resource it needs. The integration branch as it is now, then each
open Story's exact deployed commit, is joined there (:func:`join`), because AWS already holds what
it defines. Its commits are on no branch and
are never pushed, so no pull request can carry them.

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

from orchestrator.core.handback_contract import COMMIT, OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import Tools
from orchestrator.flows import build_integrate, build_integration, build_tree, conflict_rules
from orchestrator.flows.build_workspace import HookRejectionError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from orchestrator.core.io import JsonValue
    from orchestrator.core.tools import CommandResult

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
    detached: bool = False
    """Whether the tree is a throwaway worktree on no branch."""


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

    others: list[Deployed] = _open_others(deployment, deployed, graph)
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


def _open_others(deployment: Deployment, deployed: Sequence[Deployed], graph: beadgraph.Graph) -> list[Deployed]:
    """Keep what other Stories that are still open deployed; a closed Story's work is on the integration branch.

    Returns:
        Their deployed commits.

    """
    return [
        other
        for other in deployed
        if other.story != deployment.story and other.story in graph.beads and not graph.beads[other.story].closed
    ]


def join(
    tools: Tools,
    deployment: Deployment,
    deployed: Sequence[Deployed],
    graph: beadgraph.Graph,
) -> list[build_integration.Integrated]:
    """Join the integration branch and every open Story's exact deployed commit into a throwaway worktree.

    The tracker graph was read and each commit was looked up on the integration branch before that
    branch is joined, so the worktree holds the work of every Story that is skipped, even when it
    merged after the worktree was made or another process fetches meanwhile.

    Args:
        tools: The command boundary.
        deployment: The throwaway worktree; the caller holds its repository's deploy lock.
        deployed: What each Story of the repository last deployed.
        graph: The tracker graph.

    Returns:
        How each commit reached the worktree.

    Raises:
        StepError: The worktree is on a branch; nothing was changed.

    ``StepError`` propagates when git or GitHub fails, ``IntegrationConflictError`` when two
    deployments cannot both hold and ``IntegrationRefusedError`` when git refuses the merge.

    """
    tree: Path = deployment.tree
    on_branch: CommandResult = tools.command(
        ["git", "symbolic-ref", "--quiet", "HEAD"],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    if not on_branch.exit:
        raise StepError(STAGE, OTHER_CAUSE, (f"{tree} is on {on_branch.stdout.strip()}, not a throwaway worktree",))
    tools.git(tree, ["fetch", "origin"], stage=STAGE)
    others: list[Deployed] = _open_others(deployment, deployed, graph)
    merged: set[Deployed] = {
        other
        for other in others
        if build_integration.landed(
            tools,
            tree,
            build_integration.Producer(other.story, other.story, other.commit, story_done=True),
            deployment.base,
        )
    }
    onto: str = f"origin/{deployment.base}"
    _join_commit(tools, tree, tools.git(tree, ["rev-parse", onto], stage=STAGE).stdout.strip(), onto)
    return [_joined(tools, tree, other, landed=other in merged) for other in others]


def _joined(tools: Tools, tree: Path, other: Deployed, *, landed: bool) -> build_integration.Integrated:
    """Join one deployed commit, unless its work came with the integration branch.

    Returns:
        How it reached the worktree.

    """
    method: build_integration.Method = "develop"
    if not landed:
        what: str = f"the deployed work of Story {other.story} ({other.commit})"
        method = "merge" if _join_commit(tools, tree, other.commit, what) else "ancestor"
    head: str = tools.git(tree, ["rev-parse", "HEAD"], stage=STAGE).stdout.strip()
    return build_integration.Integrated(other.story, other.commit, method, (), head)


def _join_commit(tools: Tools, tree: Path, wanted: str, what: str) -> bool:
    """Merge one commit into the throwaway worktree, on no branch and through no commit hook.

    Args:
        tools: The command boundary.
        tree: The throwaway worktree.
        wanted: The commit.
        what: What it holds, for the messages.

    Returns:
        False when the worktree already held the commit.

    Raises:
        IntegrationConflictError: A conflict is left that no rule settles.
        IntegrationRefusedError: Git refused the merge for another reason.

    """
    if build_tree.is_ancestor(tools, tree, wanted, "HEAD"):
        return False
    merged: CommandResult = tools.command(
        ["git", "merge", "--no-ff", "--no-commit", wanted],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    notes: list[str] = conflict_rules.settle(tools, tree) if build_tree.unmerged(tools, tree) else []
    left: list[str] = build_tree.unmerged(tools, tree)
    if left:
        raise build_integration.IntegrationConflictError(what, left, notes)
    if not build_integration.in_progress(tools, tree):
        reason: str = f"joining {what}: {(merged.stdout + merged.stderr)[-2000:]}"
        raise build_integration.IntegrationRefusedError(STAGE, OTHER_CAUSE, (reason,))
    content: str = tools.git(tree, ["write-tree"], stage=STAGE).stdout.strip()
    commit: str = tools.git(
        tree,
        ["commit-tree", content, "-p", "HEAD", "-p", wanted, "-m", f"Join {what}"],
        stage=STAGE,
    ).stdout.strip()
    tools.git(tree, ["merge", "--quit"], stage=STAGE)
    tools.git(tree, ["update-ref", "--no-deref", "HEAD", commit], stage=STAGE)
    return True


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
    """Run :func:`include` or :func:`join`, and state a problem the deploy fix resolves in the worktree.

    Returns:
        The printed object.

    """
    try:
        graph: beadgraph.Graph = (
            tools.portfolio_read(STAGE, beadgraph.load, control_repo())
            if deployed
            else beadgraph.Graph(beads={}, source="", records=[])
        )
        run = join if deployment.detached else include
        found: list[build_integration.Integrated] = run(tools, deployment, deployed, graph)
    except build_integration.IntegrationConflictError as conflict:
        place: str = "" if deployment.detached else f"; the merge or pick is in progress in {deployment.tree}"
        return {"ok": False, "problem": f"{conflict}{place}"}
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
    parser.add_argument("--detached", action="store_true", help="the tree is a throwaway worktree on no branch")
    args: argparse.Namespace = parser.parse_args()
    tools = Tools(args.evidence)
    try:
        lock: build_tree.WorktreeLock = build_tree.WorktreeLock().take(tools, args.tree)
        deployment = Deployment(args.story, args.tree, args.base, lock, detached=args.detached)
        result: dict[str, JsonValue] = _result(tools, deployment, args.deployed)
    except StepError as error:
        sys.stdout.write(json.dumps({"ok": False, "error": str(error)}) + "\n")
        return EXIT_FAILED
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
