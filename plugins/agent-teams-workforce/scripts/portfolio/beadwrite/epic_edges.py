"""Write every Task edge of an Epic's span, within Stories and across them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadcontracts
from beadcontracts import (
    AllEdgeWrite,
    EdgeCounts,
    EdgePlan,
    StoryBuild,
)
from beadgraph import (
    Bead,
    Graph,
    Writer,
)
from hierarchy import (
    SpanStories,
    story_builds,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split

# isort: split
from beadwrite.common import ARGUMENT_ERROR, OPEN, by_elab_key, children_of
from beadwrite.edge_plan import plan_edges
from beadwrite.edges import StoryEdges, story_edge_changes
from beadwrite.matching import match_tasks
from beadwrite.span import SpanStory, no_progress, read_span, span_names


def _within_story_changes(graph: Graph, epic_id: str, stories: list[SpanStory]) -> StoryEdges:
    """Compare every Story's edges with its saved Tasks, for a Story whose edge step never ran.

    A journal planned before the per-Story edge step has Task bead steps that write no edges and
    no such step, so its Stories' edges are set here; for a Story whose step ran, nothing differs.

    Args:
        graph: The tracker graph.
        epic_id: The Epic.
        stories: The span's Stories, read.

    Returns:
        The changes over every Story.

    """
    merged: StoryEdges = StoryEdges()
    held: set[str] = set(graph.beads)
    waits: dict[str, set[str]] = {bead.id: set(bead.blockers) for bead in graph.beads.values()}
    builds: dict[str, StoryBuild] = story_builds(stories[0].files.scope) if stories else {}
    under: dict[str, list[Bead]] = {}
    for bead in graph.beads.values():
        if bead.parent and bead.kind in {"story", "task"}:
            under.setdefault(bead.parent, []).append(bead)
    keyed: dict[str, Bead] = by_elab_key(sorted(under.get(epic_id, []), key=lambda b: b.id))
    for story in stories:
        bead_of_story: Bead | None = keyed.get(f"story:{story.files.slug}")
        if bead_of_story is None:
            continue
        beads: list[Bead] = sorted((b for b in under.get(bead_of_story.id, []) if b.kind == "task"), key=lambda b: b.id)
        matched: dict[str, Bead]
        matched, _ = match_tasks(story.tasks, beads, story.files.slug, builds)
        one: StoryEdges = story_edge_changes(bead_of_story.id, story.tasks, beads, matched, held, waits=waits)
        merged.added |= one.added
        merged.removed += one.removed
        merged.standing += one.standing
        merged.warnings += one.warnings
    return merged


@dataclass(frozen=True)
class _EpicTasks:
    """The bead of each saved Task of the span, and the Story each of the Epic's Task beads is under."""

    named: dict[str, Bead]
    story_of: dict[str, str]


def _epic_tasks(graph: Graph, epic_id: str, stories: list[SpanStory]) -> _EpicTasks:
    """Find the beads of the span's Tasks, walking the tracker graph once.

    Args:
        graph: The tracker graph.
        epic_id: The Epic.
        stories: The span's Stories, read.

    Returns:
        The beads.

    """
    story_beads: dict[str, Bead] = by_elab_key(children_of(graph, epic_id, "story"))
    ids: set[str] = {bead.id for bead in children_of(graph, epic_id, "story")}
    under: dict[str, list[Bead]] = {}
    for bead in graph.beads.values():
        if bead.parent in ids and bead.kind == "task":
            under.setdefault(str(bead.parent), []).append(bead)
    named: dict[str, Bead] = {}
    for story in stories:
        held: Bead | None = story_beads.get(f"story:{story.files.slug}")
        keyed: dict[str, Bead] = by_elab_key(sorted(under.get(held.id, []), key=lambda b: b.id)) if held else {}
        for task in story.tasks:
            found: Bead | None = keyed.get(task.elab_key or "")
            if found is not None:
                named[f"{story.name}-{task.key}"] = found
    story_of: dict[str, str] = {bead.id: parent for parent, beads in under.items() for bead in beads}
    return _EpicTasks(named, story_of)


@dataclass
class _CrossEdges:
    """What writing the edges between the Epic's Stories changes, Task by Task."""

    added: dict[str, list[str]] = field(default_factory=dict)
    removed: list[tuple[str, str]] = field(default_factory=list)
    tasks: list[beadcontracts.TaskEdgeSummary] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _cross_story_changes(plan: EdgePlan, held: _EpicTasks, elab: dict[str, str], epic_id: str) -> _CrossEdges:
    """Compare the planned edges between Stories with what beads holds.

    A Task the plan names no blocker for is compared too when its open bead carries a blocker in
    another of the Epic's Stories, so an edge the plan no longer names is removed.

    Args:
        plan: The checked edge plan.
        held: The beads of the span's Tasks.
        elab: Task name -> its elaboration key.
        epic_id: The Epic.

    Returns:
        The changes, with each Task's counts and a warning for a Task that is not written.

    """
    cross: _CrossEdges = _CrossEdges()

    def carrying(name: str) -> bool:
        bead: Bead = held.named[name]
        return bead.status == OPEN and any(held.story_of.get(b) not in {None, bead.parent} for b in bead.blockers)

    def bead_named(name: str) -> Bead | None:
        bead: Bead | None = held.named.get(name)
        if bead is None:
            cross.warnings.append(f"Task {name} ({elab.get(name)}) is not written under {epic_id}")
        return bead

    for name in dict.fromkeys([*plan["blockers"], *filter(carrying, held.named)]):
        task: Bead | None = bead_named(name)
        if task is None:
            cross.tasks.append({"name": name, "id": None, "added": 0, "removed": 0, "standing": 0})
            continue
        wanted: list[str] = [b.id for n in plan["blockers"].get(name, []) if (b := bead_named(n)) is not None]
        add: list[str] = [b for b in wanted if b not in task.blockers]
        drop: list[str] = (
            []
            if task.status != OPEN
            else [b for b in task.blockers if held.story_of.get(b) not in {None, task.parent} and b not in wanted]
        )
        if add:
            cross.added[task.id] = add
        cross.removed += [(task.id, dropped) for dropped in drop]
        cross.tasks.append({
            "name": name,
            "id": task.id,
            "added": len(add),
            "removed": len(drop),
            "standing": len(wanted) - len(add),
        })
    return cross


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def write_all_task_edges(
    graph: Graph,
    writer: Writer,
    epic_id: str,
    span: SpanStories,
    *,
    progress: Callable[[str], None] = no_progress,
) -> AllEdgeWrite:
    """Write the saved edges between the Epic's Stories, and any edge within a Story beads lacks.

    The span is read once, the plan checked once, and every change goes in one
    `Writer.write_blocks` call. A Task the saved edges name no blocker for is written too when its
    bead carries a blocker in another of the Epic's Stories, so an edge the saved edges no longer
    name is removed.

    Args:
        graph: The tracker graph.
        writer: The tracker writer; a dry-run writer records the writes instead.
        epic_id: The Epic.
        span: The Stories of the span, in span order, with their saved files.
        progress: Told as each stage ends.

    Returns:
        Each Task written with its counts, and a summary carrying the blockers by
        name, the totals, the Tasks written and the number of warnings.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not all((
        isinstance(graph, Graph),
        isinstance(writer, Writer),
        isinstance(epic_id, str),
        isinstance(span, SpanStories),
    )):
        raise TypeError(ARGUMENT_ERROR)
    stories: list[SpanStory] = read_span(span, progress)
    plan: beadcontracts.EdgePlan = plan_edges(span, stories)
    progress(f"checked {plan['summary']['edges']} edges between Stories")
    held: _EpicTasks = _epic_tasks(graph, epic_id, stories)
    within: StoryEdges = _within_story_changes(graph, epic_id, stories)
    cross: _CrossEdges = _cross_story_changes(plan, held, span_names(stories)[2], epic_id)
    added: dict[str, list[str]] = {bead_id: list(blockers) for bead_id, blockers in within.added.items()}
    for bead_id, blockers in cross.added.items():
        added.setdefault(bead_id, []).extend(blockers)
    removed: list[tuple[str, str]] = [*within.removed, *cross.removed]
    await writer.write_blocks(added, removed)
    progress(f"wrote the edges of {len(added)} Tasks")
    warnings: list[str] = list(dict.fromkeys([*plan["warnings"], *cross.warnings, *within.warnings]))
    totals: EdgeCounts = {
        "added": sum(t["added"] for t in cross.tasks),
        "removed": sum(t["removed"] for t in cross.tasks),
        "standing": sum(t["standing"] for t in cross.tasks),
    }
    return {
        "ok": True,
        "epic": epic_id,
        "tasks": cross.tasks,
        "warnings": warnings,
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {
            "edges": plan["summary"]["edges"],
            "rejected": plan["summary"]["rejected"],
            "blockers": plan["blockers"],
            "written": [task["name"] for task in cross.tasks],
            "warnings": len(warnings),
            "withinStory": within.counts(),
            **totals,
        },
    }
