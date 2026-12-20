"""Set the `blocks` edges between the Tasks of one Story, and to Tasks of other Epics."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadgraph
from beadcontracts import (
    EdgeCounts,
    StoryEdgeWrite,
)
from beadgraph import (
    Bead,
    Writer,
    bead_of,
    children,
)
from hierarchy import (
    HierarchyError,
    StoryFiles,
    Task,
    story_builds,
    take_warnings,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split

# isort: split
from beadwrite.common import ARGUMENT_ERROR, by_elab_key, task_started
from beadwrite.matching import match_tasks
from beadwrite.plan import plan_tasks
from beadwrite.tasks import drop_foreign_built

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass
class StoryEdges:
    """What setting the edges within one Story, and to other Epics, changes."""

    added: dict[str, list[str]] = field(default_factory=dict)
    removed: list[tuple[str, str]] = field(default_factory=list)
    standing: int = 0
    outside: dict[str, list[str]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def counts(self) -> EdgeCounts:
        """Count the edges added, removed and left standing.

        Returns:
            The counts.

        """
        return {
            "added": sum(len(blockers) for blockers in self.added.values()),
            "removed": len(self.removed),
            "standing": self.standing,
        }


def story_edge_changes(  # ruff: ignore[too-many-parameters] - the caller's facts, one each
    story_id: str,
    tasks: list[Task],
    beads: list[Bead],
    matched: dict[str, Bead],
    held: set[str],
    *,
    waits: Mapping[str, set[str]],
) -> StoryEdges:
    """Compare the edges a Story's saved Tasks name with what beads holds.

    A Task whose build has started is left as it is. A Task gains each blocker it lacks, and loses
    each blocker among the Story's Tasks that the saved Tasks no longer name; a blocker outside the
    Story is only ever added. An edge the other way between a Task and another Epic's Task that
    builds an entry it adds to or requires (the owner Task blocked by this Task) is removed before
    the owner edge is added, so the owner edge closes no cycle.

    Args:
        story_id: The Story bead.
        tasks: The Story's saved Tasks.
        beads: The Story's Task beads, read with their edges.
        matched: Task key -> its bead.
        held: The external blockers the tracker holds.
        waits: Every blocking edge the tracker holds (bead -> its blockers); empty when no Task
            names an owner Task.

    Returns:
        The changes, the blockers outside the Story by Task bead, the Tasks not written, and the
        warnings.

    """
    changes: StoryEdges = StoryEdges()
    story_ids: set[str] = {bead.id for bead in by_elab_key(beads).values()}
    for task in tasks:
        bead: Bead | None = matched.get(task.key)
        if bead is None:
            changes.missing.append(task.key)
            continue
        if task_started(bead):
            continue
        blockers: list[str] = []
        for dep in task.depends_on:
            blocker: Bead | None = matched.get(dep)
            if blocker is None:
                changes.missing.append(dep)
            else:
                blockers.append(blocker.id)
        external: list[str] = list(dict.fromkeys(task.blocked_by_external))
        unknown: list[str] = [bead_id for bead_id in external if bead_id not in held]
        if unknown:
            changes.warnings.append(f"{task.key}: blockers {', '.join(unknown)} name no bead; left out")
        outer: list[str] = [bead_id for bead_id in external if bead_id in held]
        inner: list[str] = [bead_id for bead_id in outer if bead_id in story_ids]
        if inner:
            changes.warnings.append(f"{task.key}: {', '.join(inner)} are Tasks of {story_id}; taken as Story edges")
            blockers = list(dict.fromkeys([*blockers, *inner]))
            outer = [bead_id for bead_id in outer if bead_id not in story_ids]
        add: list[str] = [b for b in [*blockers, *outer] if b not in bead.blockers]
        if add:
            changes.added[bead.id] = add
        changes.removed.extend((bead.id, b) for b in bead.blockers if b in story_ids and b not in blockers)
        changes.removed.extend(
            (owner, bead.id) for owner in task.owner_blockers if owner in outer and bead.id in waits.get(owner, set())
        )
        changes.standing += len(blockers) + len(outer) - len(add)
        changes.outside[bead.id] = list(
            dict.fromkeys([*(b for b in bead.blockers if b not in story_ids), *outer]),
        )
    return changes


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def write_story_task_edges(
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    *,
    root: Path | None,
    packages_dir: str | None = None,
) -> StoryEdgeWrite:
    """Set the edges of a Story's Tasks at once, after every Task bead of the Story is written.

    One read of the Story's Task beads, one `bd dep add --file -` request, one read of every edge and
    one cycle check, under one hold of the edge lock. Run again, it finds nothing left to change.

    Args:
        writer: The tracker writer; a dry-run writer records the writes instead.
        epic_id: The Epic.
        files: The repository's saved files.
        root: The project root spec references are recorded relative to.
        packages_dir: The packages directory a cited cds bundle must sit in, or None.

    Returns:
        The Story, the counts of its edges, each Task's blockers outside the Story, and warnings.

    Raises:
        TypeError: An argument violates the declared input contract.
        HierarchyError: The Epic has no Story for the repository while its plan has a Task, or a
            Task is not written.

    """
    if not all((
        isinstance(writer, Writer),
        isinstance(epic_id, str),
        isinstance(files, StoryFiles),
        isinstance(root, Path) or root is None,
        isinstance(packages_dir, str) or packages_dir is None,
    )):
        raise TypeError(ARGUMENT_ERROR)
    msg: str
    take_warnings()
    tasks: list[Task] = plan_tasks(files, root, packages_dir)
    drop_foreign_built(writer.repo, tasks)
    story: Bead | None = by_elab_key(
        sorted((bead_of(r) for r in children(writer.repo, epic_id, "story")), key=lambda b: b.id),
    ).get(f"story:{files.slug}")
    if story is None and not tasks:
        nothing: EdgeCounts = {"added": 0, "removed": 0, "standing": 0}
        return {
            "ok": True,
            "story": "",
            "edges": nothing,
            "outsideBlockers": {},
            "warnings": take_warnings(),
            "dryRun": writer.dry_run,
            "planned": writer.planned,
            "summary": {**nothing, "warnings": 0},
        }
    if story is None:
        msg = f"{epic_id} has no Story story:{files.slug}: its Story is written with its Tasks"
        raise HierarchyError(msg)
    beads: list[Bead] = sorted((bead_of(r) for r in children(writer.repo, story.id, "task")), key=lambda b: b.id)
    matched: dict[str, Bead]
    matched, _ = match_tasks(tasks, beads, files.slug, story_builds(files.scope))
    external: list[str] = sorted({bead_id for task in tasks for bead_id in task.blocked_by_external})
    changes: StoryEdges = story_edge_changes(
        story.id,
        tasks,
        beads,
        matched,
        beadgraph.existing(writer.repo, external),
        waits=beadgraph.blocking_edges(writer.repo) if any(task.owner_blockers for task in tasks) else {},
    )
    if changes.missing:
        msg = f"{', '.join(dict.fromkeys(changes.missing))} are not written under {story.id}"
        raise HierarchyError(msg)
    writer.write_blocks(changes.added, changes.removed)
    counts: EdgeCounts = changes.counts()
    warnings: list[str] = [*take_warnings(), *changes.warnings]
    return {
        "ok": True,
        "story": story.id,
        "edges": counts,
        "outsideBlockers": changes.outside,
        "warnings": warnings,
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {**counts, "warnings": len(warnings)},
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def new_task_blockers(
    repo: Path | None,
    story_id: str,
    files: StoryFiles,
    *,
    root: Path | None,
    keys: list[str],
) -> dict[str, list[str]]:
    """Read the blockers that Tasks added to a Story lack; no other Task is looked at.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        story_id: The Story bead.
        files: The Story's saved files, with the added Tasks.
        root: The project root spec references are recorded relative to.
        keys: The local keys of the added Tasks, each written as a bead.

    Returns:
        The blockers each added Task's bead lacks. A Task that has started lacks none.

    Raises:
        HierarchyError: An added Task, or a Task of the Story it depends on, has no bead.

    """
    tasks: list[Task] = plan_tasks(files, root)
    drop_foreign_built(repo, tasks)
    added: list[Task] = [task for task in tasks if task.key in keys]
    beads: list[Bead] = sorted((bead_of(r) for r in children(repo, story_id, "task")), key=lambda b: b.id)
    keyed: dict[str, Bead] = by_elab_key(beads)
    external: list[str] = sorted({bead_id for task in added for bead_id in task.blocked_by_external})
    changes: StoryEdges = story_edge_changes(
        story_id,
        added,
        beads,
        {task.key: keyed[task.elab_key] for task in tasks if task.elab_key in keyed},
        beadgraph.existing(repo, external),
        waits={},
    )
    if changes.missing:
        msg: str = f"{', '.join(dict.fromkeys(changes.missing))} are not written under {story_id}"
        raise HierarchyError(msg)
    return changes.added
