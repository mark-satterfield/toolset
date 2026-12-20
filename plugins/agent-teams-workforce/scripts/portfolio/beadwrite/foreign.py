"""Settle a Story's Tasks' blockers in other Epics from what the tracker records of their repositories."""

from __future__ import annotations

from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadgraph
from beadgraph import Bead
from hierarchy import (
    Task,
    built_producer_stories,
    drop_cross_repository_built,
    keep_same_repository_overlaps,
    overlap_tasks,
    published_producer_stories,
    wait_for_releases,
)

# isort: split
from bead_metadata import KEY_RELEASES_PACKAGE, KEY_REPO_PATH

if TYPE_CHECKING:
    from atw.ports import Beads


async def drop_foreign_built(beads: Beads, tasks: list[Task]) -> None:
    """Settle the Tasks' blockers in other Epics from the tracker's repository paths.

    A ``built`` prerequisite on another repository's Story is left out, each overlapping Task in
    the Task's own repository becomes a blocker, and a ``published`` prerequisite waits for the
    Task that releases the producer Story's package.

    Args:
        beads: The beads port.
        tasks: The Tasks about to be written, changed in place.

    """
    stories: dict[str, Bead] = await beadgraph.listed(beads, built_producer_stories(tasks))
    drop_cross_repository_built(tasks, {bead.id: bead.metadata.get(KEY_REPO_PATH, "") for bead in stories.values()})
    overlapping: dict[str, Bead] = await beadgraph.listed(beads, overlap_tasks(tasks))
    keep_same_repository_overlaps(
        tasks,
        {bead.id: bead.metadata.get(KEY_REPO_PATH, "") for bead in overlapping.values()},
    )
    wait_for_releases(tasks, await _release_tasks(beads, published_producer_stories(tasks)))


async def _release_tasks(beads: Beads, stories: list[str]) -> dict[str, str]:
    """Find the Task of each Story that releases its package, an open one before a closed one.

    Returns:
        Story -> its release Task, for each Story that has one.

    """
    found: dict[str, str] = {}
    for story in stories:
        releases: list[Bead] = [
            bead
            for record in await beadgraph.children(beads, story, "task")
            if (bead := beadgraph.bead_of(record)).metadata.get(KEY_RELEASES_PACKAGE)
        ]
        if releases:
            found[story] = min(releases, key=lambda bead: (bead.closed, bead.id)).id
    return found
