"""Plan the Task edges of a span from its saved documents, leaving out any that close a cycle."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadcontracts
from beadcontracts import (
    EdgePlan,
    TaskEdge,
)
from hierarchy import (
    SpanStories,
    build_order,
    read_task_deps,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split

# isort: split
from beadwrite.closure import closure_edges
from beadwrite.common import ARGUMENT_ERROR
from beadwrite.span import SpanStory, accept_edges, no_progress, read_span, span_names

if TYPE_CHECKING:
    from collections.abc import Collection


def _acyclic(
    accepted: list[TaskEdge],
    names: Collection[str],
    intra: list[tuple[str, str]],
    warnings: list[str],
) -> tuple[list[TaskEdge], set[tuple[str, str]]]:
    """Keep the accepted edges, in order, that close no cycle over the Tasks.

    Args:
        accepted: The accepted edges between Tasks of different Stories, in order.
        names: Every Task of the span by name.
        intra: The `(from, to)` edges within each Story by name.
        warnings: Changed in place: one warning for each edge dropped.

    Returns:
        The edges kept, and `(from, to)` by name for each.

    """
    edge: TaskEdge
    frm: str
    to: str
    pairs: set[tuple[str, str]] = set()
    after: dict[str, set[str]] = {}
    for frm, to in intra:
        after.setdefault(frm, set()).add(to)
    cyclic: bool = build_order(sorted(names), intra) is None
    kept: list[TaskEdge] = []
    for edge in accepted:
        pair: tuple[str, str] = (edge["from"], edge["to"])
        if cyclic or _leads_to(after, pair[1], pair[0]):
            warnings.append(f"edge {pair[0]} -> {pair[1]} would close a cycle over the Task graph; dropped")
            continue
        pairs.add(pair)
        after.setdefault(pair[0], set()).add(pair[1])
        kept.append(edge)
    return kept, pairs


def _leads_to(after: dict[str, set[str]], start: str, goal: str) -> bool:
    """Whether following edges forward from one node reaches another.

    Args:
        after: Node -> the nodes directly after it.
        start: The node to walk from.
        goal: The node looked for.

    Returns:
        True when `goal` is `start` or is reached from it.

    """
    seen: set[str] = {start}
    pending: list[str] = [start]
    while pending:
        node: str = pending.pop()
        if node == goal:
            return True
        fresh: set[str] = after.get(node, set()) - seen
        seen |= fresh
        pending.extend(fresh)
    return False


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def standing_task_edges(span: SpanStories) -> list[tuple[str, str]]:
    """Return the edges between the span's Tasks that stand before the dependency mapper's.

    They are the edges within each Story and the closure edges between Stories, by Task name.
    Runs no `bd` command.

    Args:
        span: The Stories of the span, in span order, with their saved files.

    Returns:
        Each edge as `(from, to)`: `to` waits for `from`.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(span, SpanStories)):
        raise TypeError(ARGUMENT_ERROR)
    stories: list[SpanStory] = read_span(span, no_progress)
    closure: beadcontracts.ClosureEdges = closure_edges(span, stories)
    return [*span_names(stories)[1], *((edge["from"], edge["to"]) for edge in closure["edges"])]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def closed_cycles(standing: list[tuple[str, str]], edges: list[tuple[str, str]]) -> list[list[str]]:
    """Name the loop each edge would close over the standing edges and the edges before it.

    The edges are taken in order; an edge that closes no loop is added for the ones after it, and
    one that closes a loop is not.

    Args:
        standing: The edges that stand, each `(from, to)`: `to` waits for `from`.
        edges: The edges to check, in order, the same way round.

    Returns:
        For each edge that closes a loop, the loop: the edge's `from`, its `to`, the path back to
        its `from`, and that `from` again.

    """
    after: dict[str, set[str]] = {}
    for frm, to in standing:
        after.setdefault(frm, set()).add(to)
    return [loop for edge in edges if (loop := _admit_edge(after, edge)) is not None]


def _admit_edge(after: dict[str, set[str]], edge: tuple[str, str]) -> list[str] | None:
    """Add an edge to the graph unless it closes a loop.

    Args:
        after: Node -> the nodes that wait for it; changed in place when the edge is added.
        edge: `(from, to)`.

    Returns:
        The loop the edge would close; None when it closes none and was added.

    """
    frm, to = edge
    back: list[str] | None = _route(after, to, frm)
    if back is not None:
        return [frm, *back]
    after.setdefault(frm, set()).add(to)
    return None


def _route(after: dict[str, set[str]], start: str, goal: str) -> list[str] | None:
    """Find a shortest path forward from one node to another.

    Returns:
        The nodes from `start` to `goal`, both included; None when `start` never reaches `goal`.

    """
    came: dict[str, str] = {start: start}
    pending: deque[str] = deque([start])
    while pending and goal not in came:
        node: str = pending.popleft()
        fresh: list[str] = sorted(after.get(node, set()) - came.keys())
        came.update(dict.fromkeys(fresh, node))
        pending.extend(fresh)
    if goal not in came:
        return None
    chain: list[str] = [goal]
    while chain[-1] != start:
        chain.append(came[chain[-1]])
    return chain[::-1]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def plan_task_edges(span: SpanStories) -> EdgePlan:
    """Return the saved Task edges between Stories, checked; runs no `bd` command.

    The edges are those `closure_task_edges` derives from the delta's `requires`
    relations, then the edges of the mapper's file, when the span names one.

    Args:
        span: The Stories of the span, in span order, with their saved files.

    Returns:
        The accepted edges, the rejected ones, each blocked Task's blockers by name, and
        `warnings`: the closure's warnings, each rejected edge with its reason, and each edge
        dropped because it would close a cycle over the Epic's Task graph (edges are taken in
        order, the closure's first).

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(span, SpanStories)):
        raise TypeError(ARGUMENT_ERROR)
    return plan_edges(span, read_span(span, no_progress))


def plan_edges(span: SpanStories, stories: list[SpanStory]) -> EdgePlan:
    """Return the saved Task edges between Stories already read, checked.

    Args:
        span: The Stories of the span with their saved files.
        stories: The span's Stories, read.

    Returns:
        What `plan_task_edges` returns.

    """
    slug_of: dict[str, str]
    intra: list[tuple[str, str]]
    _elab: dict[str, str]
    accepted: list[TaskEdge]
    rejected: list[TaskEdge]
    _pairs: set[tuple[str, str]]
    pairs: set[tuple[str, str]]
    frm: str
    to: str
    closure: beadcontracts.ClosureEdges = closure_edges(span, stories)
    warnings: list[str] = list(closure["warnings"])
    standing: set[tuple[str, str]] = {(e["from"], e["to"]) for e in closure["edges"]}
    mapped: list[beadcontracts.TaskEdge] = read_task_deps(span.task_deps) if span.task_deps is not None else []
    saved: list[TaskEdge] = [
        *closure["edges"],
        *(e for e in mapped if (str(e.get("from") or ""), str(e.get("to") or "")) not in standing),
    ]
    slug_of, intra, _elab = span_names(stories)
    accepted, rejected, _pairs = accept_edges(saved, slug_of)
    warnings.extend(f"edge {e['from']} -> {e['to']} rejected: {e['reason']}" for e in rejected)
    accepted, pairs = _acyclic(accepted, slug_of, intra, warnings)
    blockers: dict[str, list[str]] = {}
    for frm, to in sorted(pairs):
        blockers.setdefault(to, []).append(frm)
    return {
        "ok": True,
        "edges": accepted,
        "rejected": rejected,
        "blockers": blockers,
        "warnings": warnings,
        "summary": {
            "edges": len(accepted),
            "rejected": len(rejected),
            "blockers": blockers,
            "warnings": len(warnings),
        },
    }
