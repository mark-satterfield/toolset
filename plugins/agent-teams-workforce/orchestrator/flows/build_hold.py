"""Read, for the driver, what decides whether each held Task is still held.

The driver runs this file as a command for every hold that has ``holdInputs``. Standard input is
``{"holds": [...]}``; each hold has its ``inputs``, its worktree (``tree``), its ``refs`` and the
tracker records (``beads``) of the Task, its blockers and the Tasks its inputs name. It prints
``{"states": [...]}``, one state for each hold, in order. ``error`` says why a hold could not be
read, and that hold's other two values are null.

``inputs`` is ``held_inputs.held_state``, which the plugin also puts in the handback. ``work`` is
what the Task has in its own worktree (:func:`work`).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    importlib.import_module("orchestrator")  # The package adds the shared contract paths.

import beadgraph
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

from orchestrator.core import held_inputs
from orchestrator.core.handback_contract import HoldInputs
from orchestrator.core.io import JsonValue
from orchestrator.core.models import StepError
from orchestrator.core.tools import Tools
from orchestrator.flows.build_workspace import classify_tooling_paths

if TYPE_CHECKING:
    from orchestrator.flows.build_workspace import ToolingPaths

STAGE: Final = "build:hold"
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


async def _uncommitted(tools: Tools, tree: Path) -> list[str]:
    """Read the Task's uncommitted product work in its own worktree.

    Returns:
        Each uncommitted product path with the SHA-256 of its content (empty when it is deleted),
        then each path whose owner the checkpoint refuses to assign.

    """
    changed: ToolingPaths = await classify_tooling_paths(tools, tree)
    contents: list[str] = [
        f"{path} {hashlib.sha256((tree / path).read_bytes()).hexdigest() if (tree / path).is_file() else ''}"
        for path in changed.product
    ]
    return [*contents, *changed.refused]


async def work(tools: Tools, held: Held) -> str:
    """Fingerprint a held Task's own work in its own worktree.

    Args:
        tools: The command boundary.
        held: The hold.

    Returns:
        The SHA-256 of its uncommitted product work, its branch's head and the refs the hold names.

    """
    tree: Path = Path(held["tree"])
    if not (await asyncio.to_thread(tree.is_dir)):
        return NO_WORKTREE
    refs: list[str] = ["for-each-ref", "--format=%(refname) %(objectname)", *held["refs"]]
    found: list[object] = [
        await _uncommitted(tools, tree),
        (await tools.git(tree, ["rev-parse", "HEAD"], stage=STAGE)).stdout.strip(),
        (await tools.git(tree, refs, stage=STAGE)).stdout if held["refs"] else "",
    ]
    return hashlib.sha256(json.dumps(found).encode()).hexdigest()


async def state(tools: Tools, held: Held) -> State:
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
            "inputs": held_inputs.held_state(graph, inputs["task"], inputs["tasks"], inputs["files"]),
            "work": await work(tools, held),
            "error": "",
        }
    except (StepError, beadgraph.GraphError, OSError, KeyError, ValueError, TypeError, TypeCheckError) as error:
        return {"inputs": None, "work": None, "error": f"{type(error).__name__}: {error}"}


async def _states(tools: Tools, holds: list[Held]) -> list[State]:
    """Read every hold, at most ``WORKERS`` at once.

    Returns:
        The states, in the order of the holds.

    """
    slots: asyncio.Semaphore = asyncio.Semaphore(WORKERS)

    async def one(held: Held) -> State:
        async with slots:
            return await state(tools, held)

    return list(await asyncio.gather(*(one(held) for held in holds)))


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
    with tempfile.TemporaryDirectory() as evidence:
        states: list[State] = asyncio.run(_states(Tools(Path(evidence)), request["holds"]))
    sys.stdout.write(json.dumps({"states": states}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
