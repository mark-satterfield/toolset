"""List the Tasks of other work a Story's decomposition can name as producers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
import beads_contract
from bead_metadata import KEY_RELEASES_PACKAGE
from matrixstore import Matrix, as_entry_id

from orchestrator.flows import release_proof

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.io import JsonValue


def producer_candidates(
    graph: beadgraph.Graph,
    matrix: Matrix,
    stacks: set[str],
    journals: Path,
) -> list[JsonValue]:
    """Keep the real Tasks of the given stacks, each with the Task that releases its Story's package.

    Args:
        graph: A current tracker snapshot.
        matrix: Current matrix relationships.
        stacks: The supplied own and upstream stack ids.
        journals: The step journals' folder, where the proofs of releases are found.

    Returns:
        The matching Tasks, closed ones included. ``releaseTask`` is the Task of its Story that
        releases its package, or None; ``released`` is whether that Task is closed and its release
        is proved (``release_proof.recorded``). A closed Task without a proof released nothing.

    """
    releases: dict[str, beadgraph.Bead] = _releases(graph, journals)
    candidates: list[JsonValue] = []
    for record in graph.records:
        bead: beadgraph.Bead = beadgraph.bead_of(record)
        if bead.kind != "task":
            continue
        elements: list[str] = list(beads_contract.read_contract(record).get("matrix_elements", []))
        if not any(_in_stacks(matrix, element, stacks) for element in elements):
            continue
        story: str | None = next((held.id for held in graph.ancestors(bead.id) if held.kind == "story"), None)
        release: beadgraph.Bead | None = releases.get(story or "")
        candidates.append({
            "task": bead.id,
            "title": bead.title,
            "status": bead.status,
            "elements": list(elements),
            "story": story,
            "releaseTask": None if release is None else release.id,
            "released": release is not None
            and release.closed
            and release_proof.recorded(journals, release.id) is not None,
        })
    return candidates


def _releases(graph: beadgraph.Graph, journals: Path) -> dict[str, beadgraph.Bead]:
    """Index each Story's release Task, an open one before a closed one.

    A Task that closed before the ``releases_package`` key existed is one when the proof of its
    earlier release is recorded.

    Returns:
        Story -> the Task that releases its package.

    """
    ordered: list[beadgraph.Bead] = sorted(_release_tasks(graph, journals), key=lambda bead: (not bead.closed, bead.id))
    return {str(bead.parent): bead for bead in ordered}


def _release_tasks(graph: beadgraph.Graph, journals: Path) -> list[beadgraph.Bead]:
    return [
        bead
        for bead in graph.of_kind("task")
        if bead.parent
        and (bead.metadata.get(KEY_RELEASES_PACKAGE) or release_proof.earlier_file(journals, bead.id).is_file())
    ]


def _follows(graph: beadgraph.Graph, task: str, earlier: str) -> bool:
    """Tell whether a Task is, or depends on, directly or through others, an earlier one.

    Returns:
        True when it does.

    """
    seen: set[str] = set()
    ahead: list[str] = [task]
    while ahead:
        found: str = ahead.pop()
        if found == earlier:
            return True
        if found not in seen and found in graph.beads:
            seen.add(found)
            ahead.extend(graph.beads[found].blockers)
    return False


def releasing(graph: beadgraph.Graph, task: beadgraph.Bead, journals: Path) -> str | None:
    """Find the Task that releases a Task's code.

    Args:
        graph: A current tracker snapshot.
        task: The Task whose code is needed.
        journals: The step journals' folder, where the proofs of releases are found.

    Returns:
        A release Task of its Story that follows it and whose release is proved, else an open one;
        None when neither exists. A release that does not follow the Task need not hold its code.

    """
    found: list[beadgraph.Bead] = [bead for bead in _release_tasks(graph, journals) if bead.parent == task.parent]
    proved: list[str] = [
        bead.id
        for bead in found
        if bead.closed and _follows(graph, bead.id, task.id) and release_proof.recorded(journals, bead.id) is not None
    ]
    return next(iter([*proved, *(bead.id for bead in found if not bead.closed)]), None)


def _in_stacks(matrix: Matrix, element: str, stacks: set[str]) -> bool:
    """Tell whether a stated entry is in one of the supplied stacks.

    Returns:
        Whether this entry or its containing stack was supplied.

    """
    entry = matrix.find(as_entry_id(element))
    return entry is not None and (element in stacks or matrix.home(entry.id, side=None) in stacks)
