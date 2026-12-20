"""Delete a Story's unstarted Task beads before its Tasks are decomposed again."""

from __future__ import annotations

from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadgraph
from beadcontracts import (
    OrphanedPrerequisite,
    ReplacedTask,
    TaskReplacement,
)
from beadgraph import (
    Bead,
    Graph,
    Writer,
    bead_of,
    children,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split
from bead_metadata import (
    KEY_BUILDS_ENTRIES,
    KEY_ELAB_KEY,
    KEY_REQUIREMENT_IDS,
    KEY_STORY_REPLACED_PREREQUISITES,
)

# isort: split
from beadwrite.common import ARGUMENT_ERROR, by_elab_key, cited_ids, json_text, task_started
from beadwrite.prerequisites import declaration_of, declared_rows, held_prerequisites, row_producer, write_declaration

if TYPE_CHECKING:
    from collections.abc import Mapping

    import contracts
    from contracts import JsonValue


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def replace_tasks(writer: Writer, epic_id: str, *, slug: str, reason: str) -> TaskReplacement:
    """Delete a Story's unstarted Task beads, before its Tasks are decomposed again.

    Runs only when something upstream of the Story's Tasks changed. A Task elaboration wrote
    (elaboration key `task:...`) that no one has started (open/blocked, no build-lane facts)
    is deleted; a started or closed Task, or one elaboration did not write, is kept and
    returned, so the new decomposition is told about it instead of duplicating it. Before the
    delete, every ``build_prerequisites`` producer row of another open Task that names a deleted
    Task is taken off that Task and held on the Story with the deleted Task's ``builds_entries``
    (``_hold_orphaned_prerequisites``), so no row names a deleted Task or a later Task that reuses
    its id; the Story's next `retire_superseded_tasks` points each held row at the written Tasks
    that build one of those entries.

    Args:
        writer: The tracker writer; a dry-run writer records the deletion instead.
        epic_id: The Epic whose `story:<slug>` Story the Tasks sit under.
        slug: The Story's repository slug.
        reason: Which input changed, recorded with the result.

    Returns:
        `story` (its id, or None when the Story has no bead yet), `deleted` and `kept`, each
        `{id, title, elabKey, status}` (`kept` also with `requirementIds`), the
        `orphanedPrerequisites` rows held on the Story, and `reason`.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    b: Bead
    if (
        not (isinstance(writer, Writer))
        or not (isinstance(epic_id, str))
        or not (isinstance(slug, str))
        or not (isinstance(reason, str))
    ):
        raise TypeError(ARGUMENT_ERROR)
    stories: dict[str, beadgraph.Bead] = by_elab_key(
        sorted(
            (bead_of(r) for r in await children(writer.beads, epic_id, "story")),
            key=lambda b: b.id,
        ),
    )
    story: beadgraph.Bead | None = stories.get(f"story:{slug}")
    deleted: list[ReplacedTask] = []
    kept: list[ReplacedTask] = []
    built: dict[str, list[str]] = {}
    orphaned: list[OrphanedPrerequisite] = []
    if story is not None:
        records: list[contracts.JsonObject] = await children(writer.beads, story.id, "task")
        for b in sorted((bead_of(r) for r in records), key=lambda b: b.id):
            key: str = str(b.metadata.get(KEY_ELAB_KEY) or "")
            facts: ReplacedTask = {"id": b.id, "title": b.title, "elabKey": key, "status": b.status}
            started: bool = task_started(b)
            if started or not key.startswith("task:"):
                ids: list[str] = cited_ids(b.metadata.get(KEY_REQUIREMENT_IDS))
                kept.append(facts | {"requirementIds": ids})
            else:
                deleted.append(facts)
                built[b.id] = cited_ids(b.metadata.get(KEY_BUILDS_ENTRIES))
        if deleted:
            orphaned = await _hold_orphaned_prerequisites(writer, story, built)
            await writer.delete([d["id"] for d in deleted])
    return {
        "ok": True,
        "story": story.id if story is not None else None,
        "deleted": deleted,
        "kept": kept,
        "orphanedPrerequisites": orphaned,
        "reason": reason,
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {"deleted": len(deleted), "kept": len(kept), "orphanedPrerequisites": len(orphaned)},
    }


async def _hold_orphaned_prerequisites(
    writer: Writer,
    story: Bead,
    built: Mapping[str, list[str]],
) -> list[OrphanedPrerequisite]:
    """Take every open Task's producer rows naming a Task about to be deleted, and hold them on its Story.

    The Story record is written first, so a failure part-way leaves each row either still on its
    consumer or held on the Story, never lost.

    Args:
        writer: The tracker writer.
        story: The Story whose Tasks are about to be deleted.
        built: Each Task about to be deleted -> its ``builds_entries``.

    Returns:
        The rows taken, in consumer id order.

    """
    graph: Graph = await beadgraph.load(writer.beads)
    consumers: list[tuple[Bead, dict[str, JsonValue], list[dict[str, JsonValue]]]] = [
        (bead, declaration_of(bead), declared_rows(declaration_of(bead)))
        for bead in sorted(graph.beads.values(), key=lambda bead: bead.id)
        if bead.kind == "task" and not bead.closed and bead.id not in built
    ]
    orphaned: list[OrphanedPrerequisite] = [
        {"consumer": bead.id, "row": row, "buildsEntries": built[row_producer(row)]}
        for bead, _, rows in consumers
        for row in rows
        if row_producer(row) in built
    ]
    if not orphaned:
        return []
    stored: list[dict[str, JsonValue]] = [
        {"consumer": entry["consumer"], "row": entry["row"], "buildsEntries": list(entry["buildsEntries"])}
        for entry in [*held_prerequisites(graph.beads.get(story.id, story)), *orphaned]
    ]
    await writer.metadata(
        story.id,
        {KEY_STORY_REPLACED_PREREQUISITES: json_text(list({json_text(entry): entry for entry in stored}.values()))},
    )
    taken: set[str] = {entry["consumer"] for entry in orphaned}
    for bead, declaration, rows in (consumer for consumer in consumers if consumer[0].id in taken):
        await write_declaration(writer, bead.id, declaration, [row for row in rows if row_producer(row) not in built])
    return orphaned
