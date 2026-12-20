"""The closure context of a span, and the Task edges that close each item's needs."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadcontracts
from beadcontracts import (
    ClosureEdges,
    StoryBuild,
    TaskEdge,
)
from hierarchy import (
    STATE_VERIFIED,
    SpanStories,
    build_relations,
    build_via,
    delta_requires,
    owned_elsewhere,
    story_builds,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split
from matrixstore import Matrix, matrix_path, shared_matrix
from task_deps_contract import KIND_INFRASTRUCTURE

# isort: split
from beadwrite.common import ARGUMENT_ERROR, EDGE_KIND
from beadwrite.span import SpanStory, codeless_items, no_progress, read_span


@dataclass(frozen=True)
class _ClosureContext:
    detailed: dict[str, StoryBuild]
    no_code: set[str]
    builds: dict[str, list[str]]
    task_slug: dict[str, str]
    slug_story: dict[str, str]
    matrix: Matrix
    """The matrix, which states the relationship between an item and an item it requires."""
    releases: frozenset[str]
    """The Tasks that release their Story's package."""


def _closure_context(span: SpanStories, stories: list[SpanStory]) -> _ClosureContext:
    """Read placements and saved Task builders for prerequisite closure.

    Args:
        span: The Stories of the span with their saved files.
        stories: The span's Stories, read.

    Returns:
        The exact builder and placement facts used to derive edges.

    A span file that cannot be read or does not conform to its contract raises
    ``HierarchyError`` from the span reader.

    """
    no_code: set[str] = codeless_items(span.scope.span)
    slug_story: dict[str, str] = {}
    builds: dict[str, list[str]] = {}
    task_slug: dict[str, str] = {}
    for story in stories:
        slug_story[story.files.slug] = story.name
        for task in story.tasks:
            name: str = f"{story.name}-{task.key}"
            task_slug[name] = story.files.slug
            builds[name] = task.requirement_ids
    releases: frozenset[str] = frozenset(
        f"{story.name}-{task.key}" for story in stories for task in story.tasks if task.releases_package
    )
    return _ClosureContext(
        story_builds(span.scope),
        no_code,
        builds,
        task_slug,
        slug_story,
        shared_matrix(matrix_path(None, os.environ)),
        releases,
    )


def _edge_kind(item: str, requirement: str, context: _ClosureContext) -> tuple[str, str] | None:
    """Name the kind of a closure edge from the relationship the architecture side states.

    Args:
        item: The item a Task builds.
        requirement: The item it requires, which a Task of another Story builds.
        context: The closure's facts, with the matrix.

    Returns:
        The Task edge kind the first relationship of :data:`EDGE_KIND` between the two entries
        maps to (infrastructure when none of them is stated), and the relationship kinds found,
        joined, followed by ``via <stack>`` when they end at the stack the required item is homed
        in rather than at the item (:func:`hierarchy.build_via`); empty when the matrix states none.
        None when every relationship stated between the two never orders a build
        (:func:`hierarchy.build_relations`), which makes no Task edge.

    """
    start: str = context.detailed[item].get("matrixId", "")
    end: str = context.detailed[requirement].get("matrixId", "")
    stated: frozenset[str] | None = build_relations(context.matrix, start, end)
    if stated is None:
        return None
    kinds: list[str] = [kind for relation, kind in EDGE_KIND.items() if relation in stated]
    via: str | None = build_via(context.matrix, start, end)
    named: str = ", ".join(sorted(stated))
    return (kinds[0] if kinds else KIND_INFRASTRUCTURE), (named if via is None else f"{named} via {via}")


def _required_builders(name: str, item: str, requirement: str, context: _ClosureContext) -> tuple[list[str], list[str]]:
    """Locate prerequisite builders and explain any missing placement.

    Returns:
        Matching builders and placement or coverage warnings. A required item the span marks
        verified (:data:`hierarchy.STATE_VERIFIED`) is built already, so it needs no builder and
        nothing has to come first. A required item another Epic's Task builds (``builtBy``) that
        no Task of this Epic cites needs none here either: that Task is its builder, and each Task
        that requires it already waits for it (``Task.owner_blockers``).

    """
    own_item: StoryBuild | None = context.detailed.get(requirement)
    if own_item is not None and own_item.get("state") == STATE_VERIFIED:
        return [], []
    if (
        own_item is not None
        and owned_elsewhere(own_item)
        and not any(requirement in built for built in context.builds.values())
    ):
        return [], []
    if own_item is None:
        warnings: list[str] = (
            []
            if requirement in context.no_code
            else [f"{name} builds {item}, which requires {requirement}; no repository's placement holds it"]
        )
        return [], warnings
    if own_item["slug"] == context.task_slug[name]:
        return [], []
    found: list[str] = [
        builder
        for builder, built in context.builds.items()
        if context.task_slug[builder] == own_item["slug"] and requirement in built
    ]
    if found:
        return found, []
    return [], [
        (
            f"{name} builds {item}, which requires {requirement}; no "
            f"Task of {context.slug_story.get(own_item['slug'], own_item['slug'])} builds it"
        ),
    ]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def closure_task_edges(span: SpanStories) -> ClosureEdges:
    """Derive cross-Story edges from placements and declared requires relations.

    Returns:
        The prerequisite edges onto the one Task that builds an item, the needs of items several
        Tasks build (for the dependency mapper), and missing-builder warnings.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(span, SpanStories)):
        raise TypeError(ARGUMENT_ERROR)
    return closure_edges(span, read_span(span, no_progress))


@dataclass
class _Closure:
    """The closure's findings, gathered need by need."""

    edges: list[TaskEdge] = field(default_factory=list)
    needs: list[beadcontracts.ItemNeed] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    seen: set[tuple[str, str]] = field(default_factory=set)


def _item_dependents(context: _ClosureContext) -> dict[str, list[str]]:
    """Index each item by the Tasks of the Story that builds it which cite it.

    Args:
        context: The closure's facts.

    Returns:
        Item id -> the names of those Tasks, in Task order.

    """
    cited: list[tuple[str, str]] = [
        (item, name)
        for name, items in context.builds.items()
        for item in items
        if item in context.detailed and context.detailed[item]["slug"] == context.task_slug[name]
    ]
    dependents: dict[str, list[str]] = {}
    for item, name in cited:
        dependents.setdefault(item, []).append(name)
    return dependents


def _release_builders(item: str, requirement: str, found: list[str], context: _ClosureContext) -> list[str]:
    """Narrow the Tasks that provide a required item to its Story's release, when the need is on its stack.

    A need stated through the stack the required item is homed in (an ``imports`` of a library's
    stack through its package, say; :func:`hierarchy.build_via`) is satisfied by what that stack
    releases: the Task of that Story that releases its package, which follows every other Task of
    it. A need on the item itself is satisfied by the Tasks that build the item.

    Args:
        item: The item the dependent Tasks build.
        requirement: The item it requires.
        found: The Tasks of the required item's Story that cite it.
        context: The closure's facts.

    Returns:
        The release Task of the Story of ``found`` when the need is stated through the stack and
        that Story has one; otherwise ``found``.

    """
    if (
        build_via(
            context.matrix,
            context.detailed[item].get("matrixId", ""),
            context.detailed[requirement].get("matrixId", ""),
        )
        is None
    ):
        return found
    slug: str = context.task_slug[found[0]]
    release: list[str] = [
        name for name, owner in context.task_slug.items() if owner == slug and name in context.releases
    ]
    return release or found


def _close_need(
    item: str,
    requirement: str,
    dependents: list[str],
    context: _ClosureContext,
    closure: _Closure,
) -> None:
    """Turn one item's build need into a Task edge, or hand it on when several Tasks build either item.

    An item-level need names no Task: when one Task builds the item and one Task builds the item
    it requires, the need is the edge between those two; when several Tasks build either, which of
    them consumes or provides it is a judgment on the Tasks' content, so the need goes to the
    dependency mapper instead of onto every pair of them. A need stated through the stack the
    required item is homed in is provided by the Story's release (:func:`_release_builders`).

    Args:
        item: The item the dependent Tasks build.
        requirement: The item it requires.
        dependents: The Tasks of the item's Story that cite it.
        context: The closure's facts.
        closure: Changed in place: the edges, needs and warnings found.

    """
    found: list[str]
    missing: list[str]
    found, missing = _required_builders(dependents[0], item, requirement, context)
    closure.warnings.extend(missing)
    named: tuple[str, str] | None = _edge_kind(item, requirement, context)
    if named is None or not found:
        return
    found = _release_builders(item, requirement, found, context)
    kind, relation = named
    reason: str = (
        f"{item} requires {requirement} ({relation or 'no relationship stated'}; the delta's prerequisite closure)"
    )
    if len(dependents) > 1 or len(found) > 1:
        closure.needs.append(
            {
                "item": item,
                "requires": requirement,
                "kind": kind,
                "reason": reason,
                "from": found,
                "candidates": dependents,
            },
        )
        return
    fresh: list[tuple[str, str]] = [
        (source, dependents[0]) for source in found if (source, dependents[0]) not in closure.seen
    ]
    closure.seen.update(fresh)
    closure.edges.extend({"from": source, "to": target, "kind": kind, "reason": reason} for source, target in fresh)


def closure_edges(span: SpanStories, stories: list[SpanStory]) -> ClosureEdges:
    """Derive cross-Story edges from Stories already read.

    Args:
        span: The Stories of the span with their saved files.
        stories: The span's Stories, read.

    Returns:
        The prerequisite edges onto the one Task that builds an item, the needs of items several
        Tasks build (for the dependency mapper), and missing-builder warnings.

    """
    requires: dict[str, list[str]] | None = delta_requires(span.scope.elements)
    closure: _Closure = _Closure()
    if requires is not None:
        context: _ClosureContext = _closure_context(span, stories)
        needs: list[tuple[str, str, list[str]]] = [
            (item, requirement, dependents)
            for item, dependents in _item_dependents(context).items()
            for requirement in requires.get(item, [])
        ]
        for item, requirement, dependents in needs:
            _close_need(item, requirement, dependents, context, closure)
    return {
        "ok": True,
        "edges": closure.edges,
        "itemNeeds": closure.needs,
        "warnings": closure.warnings,
        "summary": {"ok": True, "edges": len(closure.edges), "warnings": closure.warnings},
    }
