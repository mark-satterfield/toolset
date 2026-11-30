"""Read, for the driver, what decides whether each held Task is still held.

The driver runs this file as a command for every hold that has ``holdInputs``. Standard input is
``{"holds": [...]}``; each hold has its ``inputs``, its worktree (``tree``), its ``refs`` and the
tracker records (``beads``) of the Task, its blockers and the Tasks its inputs name. It prints
``{"states": [...]}``, one state for each hold, in order. ``error`` says why a hold could not be
read, and that hold's other two values are null.

``inputs`` is ``corrections.held_state``, which the plugin also puts in the handback. ``work`` is
what the Task itself has in the Story's worktree (:func:`work`). Another Task of the Story can use
that worktree while this one is held, and nothing it does there is this Task's work. Nothing here
takes the worktree's lock, so a dispatch never finds the worktree in use because of a read.
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

from orchestrator.core import corrections
from orchestrator.core.handback_contract import CONTENTION_CAUSE, HoldInputs
from orchestrator.core.io import JsonValue
from orchestrator.core.models import StepError
from orchestrator.core.tools import Tools
from orchestrator.flows import build_integration, build_tree
from orchestrator.flows.build_workspace import classify_tooling_paths

if TYPE_CHECKING:
    from collections.abc import Sequence

    from orchestrator.flows.build_workspace import ToolingPaths

STAGE: Final = "build:hold"
READS: Final = 3
"""How often a tree is read while another Task's dispatch parks this Task's work."""
WORKERS: Final = 8
NO_WORKTREE: Final = "no worktree"


class Held(TypedDict):
    """One hold, as the driver recorded it, and the tracker records it depends on."""

    tree: str
    refs: list[str]
    inputs: HoldInputs
    beads: list[dict[str, JsonValue]]


class Request(TypedDict):
    """What the driver sends."""

    holds: list[Held]


class State(TypedDict):
    """What one hold's inputs and the Task's own work are now, or why they cannot be read."""

    inputs: str | None
    work: str | None
    error: str


def _changes(tools: Tools, tree: Path, before: str, after: str) -> str:
    return tools.git(tree, ["diff-tree", "-r", "-z", before, after], stage=STAGE).stdout


def _owned(tools: Tools, tree: Path) -> list[str]:
    """Read the uncommitted work in a worktree in the form :func:`build_tree.park` would save it.

    Returns:
        The product changes, and each path whose owner the checkpoint refuses to assign.

    """
    changed: ToolingPaths = classify_tooling_paths(tools, tree)
    if not changed.product:
        return ["", *changed.refused]
    saved: str = build_tree.saved_tree(tools, tree, changed.product)
    return [_changes(tools, tree, "HEAD", saved), *changed.refused]


def _uncommitted(tools: Tools, tree: Path, task: str) -> list[str]:
    """Read a Task's uncommitted work, the same whether it is parked or in the tree.

    Parked work is saved under its ref before it leaves the tree, and only then does another Task
    own the tree. So a read of the tree counts only when neither has happened by its end.

    Returns:
        Its changes.

    Raises:
        StepError: Every read was overtaken by another dispatch.

    """
    for _ in range(READS):
        ref: str | None = build_tree.parked_ref(tools, tree, task)
        if ref is not None:
            return [_changes(tools, tree, f"{ref}^", ref)]
        if task not in build_tree.owners(tools, tree):
            return [""]
        found: list[str] = _owned(tools, tree)
        if build_tree.parked_ref(tools, tree, task) is None and task in build_tree.owners(tools, tree):
            return found
    raise StepError(STAGE, CONTENTION_CAUSE, (f"another dispatch is settling the uncommitted work in {tree}",))


def _commits(tools: Tools, tree: Path, tasks: Sequence[str]) -> list[str]:
    """List the commits of the worktree's branch that are the work of one of the given Tasks.

    Returns:
        Their ids, newest first.

    """
    named: list[str] = [f"--grep={task}" for task in tasks]
    listed: str = tools.git(
        tree,
        ["log", "HEAD", "--fixed-strings", *named, f"--format={build_integration.RECORD}"],
        stage=STAGE,
    ).stdout
    rows: list[list[str]] = [row.strip("\n").split("\x1f") for row in listed.split("\x1e") if row.strip()]
    return [row[0] for row in rows if set(build_integration.attributed(row[3])) & set(tasks)]


def work(tools: Tools, held: Held, graph: beadgraph.Graph) -> str:
    """Fingerprint a held Task's own work in its Story's worktree.

    Args:
        tools: The command boundary.
        held: The hold.
        graph: The tracker, with the Task, its blockers and the Tasks its inputs name.

    Returns:
        The SHA-256 of its uncommitted work, parked or not, the branch's commits of the Task and of
        its closed producers, and the refs the hold names. Another Task's commits and uncommitted
        work, an open producer's included, are not in it.

    """
    tree: Path = Path(held["tree"])
    if not tree.is_dir():
        return NO_WORKTREE
    task: str = held["inputs"]["task"]
    blockers: tuple[str, ...] = graph.beads[task].blockers if task in graph.beads else ()
    producers: list[str] = [
        name for name in (*blockers, *held["inputs"]["tasks"]) if name in graph.beads and graph.beads[name].closed
    ]
    refs: list[str] = ["for-each-ref", "--format=%(refname) %(objectname)", *held["refs"]]
    found: list[object] = [
        _uncommitted(tools, tree, task),
        _commits(tools, tree, sorted({task, *producers})),
        tools.git(tree, refs, stage=STAGE).stdout if held["refs"] else "",
    ]
    return hashlib.sha256(json.dumps(found).encode()).hexdigest()


def state(tools: Tools, held: Held) -> State:
    """Read one hold.

    Args:
        tools: The command boundary.
        held: The hold.

    Returns:
        Its state; one that cannot be read says why.

    """
    inputs: HoldInputs = held["inputs"]
    try:
        beads: dict[str, beadgraph.Bead] = {str(record["id"]): beadgraph.bead_of(record) for record in held["beads"]}
        graph: beadgraph.Graph = beadgraph.Graph(beads=beads, source="the driver", records=held["beads"])
        return {
            "inputs": corrections.held_state(
                graph,
                inputs["task"],
                inputs["tasks"],
                inputs["files"],
                inputs["records"],
            ),
            "work": work(tools, held, graph),
            "error": "",
        }
    except (StepError, beadgraph.GraphError, OSError, KeyError, ValueError, TypeError, TypeCheckError) as error:
        return {"inputs": None, "work": None, "error": f"{type(error).__name__}: {error}"}


def main() -> int:
    """Run the command.

    Returns:
        0 when every hold has a state, even one that could not be read.

    """
    request: Request = check_type(
        json.load(sys.stdin),
        Request,
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    with tempfile.TemporaryDirectory() as evidence, ThreadPoolExecutor(WORKERS) as pool:
        states: list[State] = list(pool.map(partial(state, Tools(Path(evidence))), request["holds"]))
    sys.stdout.write(json.dumps({"states": states}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
