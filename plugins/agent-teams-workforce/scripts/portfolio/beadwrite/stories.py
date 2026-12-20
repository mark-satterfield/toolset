"""Refresh a Story bead from its saved Story document, and find Stories left without Tasks."""

from __future__ import annotations

from pathlib import Path

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadgraph
import hierarchy
from beadcontracts import (
    ExistingTask,
    StoryWrite,
)
from beadgraph import (
    Graph,
    Writer,
)
from hierarchy import (
    StoryFiles,
    read_story,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split
from bead_metadata import (
    KEY_ELAB_KEY,
)

# isort: split
from beadwrite.common import ARGUMENT_ERROR, children_of, refresh_bead, story_of


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def write_story(
    graph: Graph,
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    *,
    root: Path | None,
) -> StoryWrite:
    """Refresh one repository's Story under the Epic from its saved Story document, when it exists.

    The Story is found by its elaboration key `story:<slug>` among the Epic's Stories: one that
    exists is refreshed where it differs and is not closed (a Story is in progress once a build has
    worked on its branch, and a re-elaboration rewrites it in place). A Story that does not exist
    is not created here: `write_story_tasks` creates it together with its Tasks, so a Story bead
    never exists without a Task, and its id is empty until then.

    Args:
        graph: The tracker graph, read with descriptions.
        writer: The tracker writer; a dry-run writer records the writes instead.
        epic_id: The Epic.
        files: The repository's saved files.
        root: The project root artifact paths are recorded relative to.

    Returns:
        The Story, what was done to it, and the keyed Tasks already under it.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not all((
        isinstance(graph, Graph),
        isinstance(writer, Writer),
        isinstance(epic_id, str),
        isinstance(files, StoryFiles),
        isinstance(root, Path) or root is None,
    )):
        raise TypeError(ARGUMENT_ERROR)
    slug: str = files.slug
    story: hierarchy.Story = read_story(files, root)
    bead: beadgraph.Bead | None = story_of(graph, epic_id, slug)
    existing: list[ExistingTask] = []
    if bead is None:
        story_id: str = ""
        action: str = "unwritten"
    else:
        story_id = bead.id
        wrote: bool = not bead.closed and await refresh_bead(
            writer,
            bead,
            story.title,
            story.description,
            story.metadata,
        )
        action = "updated" if wrote else "unchanged"
        existing = [
            {
                "elabKey": b.metadata[KEY_ELAB_KEY],
                "title": b.title,
                "description": b.description[:300],
                "status": b.status,
            }
            for b in children_of(graph, bead.id, "task")
            if b.metadata.get(KEY_ELAB_KEY)
        ]
    return {
        "ok": True,
        "epic": epic_id,
        "story": {
            "id": story_id,
            "elabKey": story.metadata[KEY_ELAB_KEY],
            "action": action,
            "title": story.title,
            "description": story.description,
            "decisionIds": story.decision_ids,
        },
        "existingTasks": existing,
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {
            "id": story_id,
            "elabKey": story.metadata[KEY_ELAB_KEY],
            "action": action,
            "created": 0,
            "updated": int(action == "updated"),
        },
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def stories_without_tasks(graph: Graph, epic_id: str) -> list[str]:
    """Name every open Story of the Epic that has no Task.

    A Story exists only with its Tasks, so a Story left with no Task when the Epic's elaboration
    finishes is reported; only the owner closes a Story, so it stays open.

    Args:
        graph: The tracker graph.
        epic_id: The Epic.

    Returns:
        The Stories with no Task, in id order.

    """
    return sorted(
        story.id
        for story in children_of(graph, epic_id, "story")
        if not story.closed
        and not any(bead.parent == story.id and bead.kind == "task" for bead in graph.beads.values())
    )
