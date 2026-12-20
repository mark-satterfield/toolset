"""Repoint the producer rows of `build_prerequisites` when Tasks are replaced or retired."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import hierarchy
from atw.beads.model import BeadChange
from beadcontracts import (
    OrphanedPrerequisite,
    RepointedPrerequisite,
)
from contracts import JsonValue
from typeguard import CollectionCheckStrategy, check_type

# isort: split
from bead_metadata import (
    KEY_BUILD_PREREQUISITES,
    KEY_BUILDS_ENTRIES,
    KEY_STORY_REPLACED_PREREQUISITES,
)

# isort: split
from beadwrite.common import cited_ids, json_text

if TYPE_CHECKING:
    from collections.abc import Mapping

    from beadgraph import (
        Bead,
        Graph,
        Writer,
    )


def held_prerequisites(story: Bead) -> list[OrphanedPrerequisite]:
    """Read the producer rows replace-tasks holds on a Story.

    Args:
        story: The Story.

    Returns:
        The held rows; empty when the Story holds none.

    """
    raw: str = story.metadata.get(KEY_STORY_REPLACED_PREREQUISITES, "")
    if not raw:
        return []
    return check_type(
        json.loads(raw),
        list[OrphanedPrerequisite],
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )


def replacements_of(
    dependent: str,
    retired: set[str],
    builds: Mapping[str, set[str]],
    owners: Mapping[str, list[str]],
) -> list[str]:
    """Name the Tasks a dependent of a retired Task waits for instead.

    The written Tasks that cite an item the retired Task cited replace it; where none does, the
    other Epics' Tasks that build those items (``builtBy``) do. A Task that builds one of those
    items for its own Epic (it is in their ``builtBy``) waits for no Task of this Epic that only
    adds to them, so it gains no replacement.

    Args:
        dependent: The Task of another Story that waited for the retired Task.
        retired: The items the retired Task cited.
        builds: Each written Task of the Story -> the items it cites.
        owners: Each item -> the ``builtBy`` Tasks the span recorded for it.

    Returns:
        The replacements, each once, in order.

    """
    owning: set[str] = {task for item in retired for task in owners.get(item, [])}
    if dependent in owning:
        return []
    written: list[str] = [bead for bead, items in builds.items() if items & retired]
    return written or sorted(owning)


def declaration_of(bead: Bead) -> dict[str, JsonValue]:
    """Read a Task's ``build_prerequisites`` declaration.

    Args:
        bead: The Task.

    Returns:
        The declaration; empty when the key is missing or does not hold a JSON object.

    """
    raw: str = bead.metadata.get(KEY_BUILD_PREREQUISITES, "")
    if not raw:
        return {}
    try:
        decoded: object = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(decoded, dict):
        return {}
    return check_type(decoded, dict[str, JsonValue], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)


def declared_rows(declaration: Mapping[str, JsonValue]) -> list[dict[str, JsonValue]]:
    """Return the producer rows of a ``build_prerequisites`` declaration.

    Args:
        declaration: The declaration.

    Returns:
        Its producer rows; rows that are not JSON objects are left out.

    """
    rows: JsonValue = declaration.get(hierarchy.PRODUCERS)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def row_producer(row: Mapping[str, JsonValue]) -> str:
    """Return the producer Task a producer row names.

    Returns:
        Its Task id, or an empty string when the row names none.

    """
    return str(row.get("task") or "")


def _repointed_rows(
    rows: list[dict[str, JsonValue]],
    successors: Mapping[str, list[str]],
) -> list[dict[str, JsonValue]]:
    """Replace each row naming a retired Task by one row per Task that now builds what it built.

    Args:
        rows: A consumer's producer rows.
        successors: Each retired Task -> the written Tasks that build an entry it built.

    Returns:
        The rows, each once, in order; a retired Task with no successor loses its row.

    """
    rewritten: list[dict[str, JsonValue]] = [
        {**row, "task": target} for row in rows for target in successors.get(row_producer(row), [row_producer(row)])
    ]
    return list({json_text(row): row for row in rewritten}.values())


def _builders(entries: Mapping[str, set[str]], built: list[str]) -> list[str]:
    """Name the written Tasks that build one of the entries a retired Task built.

    A written Task produces what a retired Task produced when their ``builds_entries`` share a
    matrix entry; a Task that only adds to an entry is not its producer.

    Args:
        entries: Each written Task -> the entries it builds, in build order.
        built: The retired Task's ``builds_entries``.

    Returns:
        The successors' ids, in build order; empty when none builds an entry it built.

    """
    return [written for written, builds in entries.items() if builds & set(built)]


def _open_task(graph: Graph, bead_id: str) -> bool:
    """Report whether a bead is an open Task of the tracker.

    Returns:
        True when the bead exists, is a Task and is not closed.

    """
    bead: Bead | None = graph.beads.get(bead_id)
    return bead is not None and bead.kind == "task" and not bead.closed


def _restored_rows(
    held: list[OrphanedPrerequisite],
    entries: Mapping[str, set[str]],
) -> dict[str, list[dict[str, JsonValue]]]:
    """Point each producer row held on the Story at the written Tasks that build what its Task built.

    Args:
        held: The rows replace-tasks held on the Story.
        entries: Each written Task -> the entries it builds, in build order.

    Returns:
        Each consumer -> its rows to add; a held row no written Task replaces adds none.

    """
    restored: dict[str, list[dict[str, JsonValue]]] = {}
    for entry in held:
        restored.setdefault(entry["consumer"], []).extend(
            {**entry["row"], "task": target} for target in _builders(entries, entry["buildsEntries"])
        )
    return restored


async def _repoint_prerequisites(
    graph: Graph,
    writer: Writer,
    successors: Mapping[str, list[str]],
    restored: Mapping[str, list[dict[str, JsonValue]]],
) -> list[RepointedPrerequisite]:
    """Point every open Task's producer rows that name a retired Task at the Tasks that replace it.

    A declaration left with no producer row is removed. The rows are rewritten before the retired
    beads are deleted, so no row ever names a deleted Task, nor a later Task that reuses its id.
    The rows held on the Story for a consumer are added in the same write.

    Args:
        graph: The tracker graph.
        writer: The tracker writer.
        successors: Each retired Task -> the written Tasks that build an entry it built.
        restored: Each consumer -> the held rows to add, already pointed at written Tasks.

    Returns:
        Each row moved or removed.

    """
    consumer: Bead
    moved: list[RepointedPrerequisite] = []
    open_tasks: list[Bead] = [
        bead
        for bead in sorted(graph.beads.values(), key=lambda bead: bead.id)
        if bead.kind == "task" and not bead.closed and bead.id not in successors
    ]
    for consumer in open_tasks:
        declaration: dict[str, JsonValue] = declaration_of(consumer)
        rows: list[dict[str, JsonValue]] = declared_rows(declaration)
        retired: list[str] = list(dict.fromkeys(row_producer(row) for row in rows if row_producer(row) in successors))
        added: list[dict[str, JsonValue]] = restored.get(consumer.id, [])
        if not retired and not added:
            continue
        kept: list[dict[str, JsonValue]] = _repointed_rows([*rows, *added], successors)
        moved.extend(
            {"dependent": consumer.id, "deleted": producer, "replacement": target}
            for producer in retired
            for target in _or_removed(successors[producer])
        )
        await write_declaration(writer, consumer.id, declaration, kept)
    return moved


def _or_removed(targets: list[str]) -> list[str | None]:
    """Return a retired producer's successors, or one None standing for its removed row.

    Returns:
        The successors, or ``[None]`` when there are none.

    """
    return [*targets] if targets else [None]


async def write_declaration(
    writer: Writer,
    bead_id: str,
    declaration: dict[str, JsonValue],
    rows: list[dict[str, JsonValue]],
) -> None:
    """Write a consumer's rewritten ``build_prerequisites``, or remove it when no row is left.

    Args:
        writer: The tracker writer.
        bead_id: The consumer Task.
        declaration: Its declaration as read.
        rows: The producer rows it keeps.

    """
    if not rows:
        await writer.update(bead_id, BeadChange(unset_metadata=(KEY_BUILD_PREREQUISITES,)))
        return
    await writer.metadata(bead_id, {KEY_BUILD_PREREQUISITES: json_text({**declaration, hierarchy.PRODUCERS: rows})})


async def rewrite_prerequisites(
    graph: Graph,
    writer: Writer,
    story: Bead,
    entries: Mapping[str, set[str]],
    retired: list[Bead],
) -> list[RepointedPrerequisite]:
    """Point the producer rows naming a retired Task, and the rows held on the Story, at the written Tasks.

    Args:
        graph: The tracker graph, read after the Story's Tasks were written.
        writer: The tracker writer.
        story: The Story.
        entries: Each written Task of the Story -> the entries it builds, in build order.
        retired: The superseded beads about to be deleted.

    Returns:
        Each producer row moved or removed.

    """
    stored: list[OrphanedPrerequisite] = held_prerequisites(story)
    held: list[OrphanedPrerequisite] = [entry for entry in stored if _open_task(graph, entry["consumer"])]
    prerequisites: list[RepointedPrerequisite] = await _repoint_prerequisites(
        graph,
        writer,
        {bead.id: _builders(entries, cited_ids(bead.metadata.get(KEY_BUILDS_ENTRIES))) for bead in retired},
        _restored_rows(held, entries),
    )
    prerequisites.extend(
        {"dependent": entry["consumer"], "deleted": row_producer(entry["row"]), "replacement": target}
        for entry in held
        for target in _or_removed(_builders(entries, entry["buildsEntries"]))
    )
    if stored:
        await writer.update(story.id, BeadChange(unset_metadata=(KEY_STORY_REPLACED_PREREQUISITES,)))
    return prerequisites
