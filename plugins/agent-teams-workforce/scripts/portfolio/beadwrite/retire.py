"""Retire a Story's superseded Task beads once its new Tasks are written."""

from __future__ import annotations

from pathlib import Path

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
from beadcontracts import (
    ReplacedTask,
    RepointedEdge,
    RepointedPrerequisite,
    SupersededTasks,
)
from beadgraph import (
    Bead,
    Graph,
    Writer,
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
from bead_metadata import (
    KEY_ELAB_KEY,
    KEY_REQUIREMENT_IDS,
)

# isort: split
from beadwrite.common import ARGUMENT_ERROR, children_of, cited_ids, story_of, task_started
from beadwrite.matching import match_tasks
from beadwrite.plan import plan_tasks
from beadwrite.prerequisites import replacements_of, rewrite_prerequisites


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def retire_superseded_tasks(  # ruff: ignore[too-many-parameters] - the caller's facts, one each
    graph: Graph,
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    *,
    root: Path | None,
    packages_dir: str | None = None,
) -> SupersededTasks:
    """Delete the unstarted Task beads a Story's saved Tasks no longer name.

    A Task bead elaboration wrote under the Story (its elaboration key is a ``task:`` key of the
    Story) that no saved Task matches and that no one has started is superseded; a Task bead
    elaboration did not write is never touched. Each `blocks` edge from a Task of another Story onto it is first added
    onto every written Task that cites an item it cited, every such edge in one cycle-checked
    `Writer.write_blocks` request. Then every producer row of an open Task's
    ``build_prerequisites`` that names a superseded bead is pointed at each written Task of the
    Story whose ``builds_entries`` share a matrix entry with the superseded bead's
    ``builds_entries`` (a Task that builds the same entry produces the same output); a row no
    written Task replaces is removed, and a declaration left with no row is removed. Each row
    `replace_tasks` held on the Story is added back to its open consumer, pointed at each written
    Task whose ``builds_entries`` share an entry with the deleted Task's; a held row none builds is
    dropped, and the Story's held rows are cleared. Only once those writes succeed are the
    superseded beads deleted.
    Run again, it adds no edge twice and finds nothing left to delete.

    Args:
        graph: The tracker graph, read after the Story's Tasks were written.
        writer: The tracker writer; a dry-run writer records the writes instead.
        epic_id: The Epic.
        files: The repository's saved files.
        root: The project root spec references are recorded relative to.
        packages_dir: The packages directory a cited cds bundle must sit in, or None.

    Returns:
        The Story, the beads deleted, the edges moved, the producer rows moved or removed, and a
        warning for each edge onto a deleted bead that no written Task replaces.

    Raises:
        TypeError: An argument violates the declared input contract.
        HierarchyError: The Epic has no Story for the repository while its plan has a Task.

    """
    dependent: Bead
    blocker: str
    if not all((
        isinstance(graph, Graph),
        isinstance(writer, Writer),
        isinstance(epic_id, str),
        isinstance(files, StoryFiles),
        isinstance(root, Path) or root is None,
        isinstance(packages_dir, str) or packages_dir is None,
    )):
        raise TypeError(ARGUMENT_ERROR)
    tasks: list[Task] = plan_tasks(files, root, packages_dir)
    take_warnings()
    story: Bead | None = story_of(graph, epic_id, files.slug)
    if story is None and not tasks:
        return {
            "ok": True,
            "story": "",
            "deleted": [],
            "repointed": [],
            "prerequisites": [],
            "warnings": take_warnings(),
            "dryRun": writer.dry_run,
            "planned": writer.planned,
            "summary": {"deleted": 0, "repointed": 0, "prerequisites": 0, "warnings": 0},
        }
    if story is None:
        msg: str = f"{epic_id} has no Story story:{files.slug}"
        raise HierarchyError(msg)
    beads: list[Bead] = sorted(children_of(graph, story.id, "task"), key=lambda bead: bead.id)
    matched: dict[str, Bead]
    left: list[Bead]
    matched, left = match_tasks(tasks, beads, files.slug, story_builds(files.scope))
    cited: dict[str, set[str]] = {
        bead.id: set(cited_ids(bead.metadata.get(KEY_REQUIREMENT_IDS)))
        for bead in left
        if not task_started(bead) and str(bead.metadata.get(KEY_ELAB_KEY) or "").startswith(f"task:{files.slug}:")
    }
    builds: dict[str, set[str]] = {
        matched[task.key].id: set(task.requirement_ids) for task in tasks if task.key in matched
    }
    owners: dict[str, list[str]] = {
        key: [row["task"] for row in item.get("builtBy", [])] for key, item in story_builds(files.scope).items()
    }
    repointed: list[RepointedEdge] = []
    warnings: list[str] = []
    additions: dict[str, dict[str, None]] = {}
    for dependent in sorted(graph.beads.values(), key=lambda bead: bead.id):
        if dependent.kind != "task" or dependent.parent == story.id:
            continue
        for blocker in [held for held in dependent.blockers if held in cited]:
            targets: list[str] = replacements_of(dependent.id, cited[blocker], builds, owners)
            if not targets:
                warnings.append(f"no written Task replaces {blocker}, which blocked {dependent.id}")
            additions.setdefault(dependent.id, {}).update(
                dict.fromkeys(target for target in targets if target not in dependent.blockers),
            )
            repointed.extend(
                {"dependent": dependent.id, "deleted": blocker, "replacement": target} for target in targets
            )
    await writer.write_blocks({bead_id: list(added) for bead_id, added in additions.items()})
    prerequisites: list[RepointedPrerequisite] = await rewrite_prerequisites(
        graph,
        writer,
        story,
        {matched[task.key].id: set(task.builds_entries) for task in tasks if task.key in matched},
        [bead for bead in left if bead.id in cited],
    )
    deleted: list[ReplacedTask] = [
        {
            "id": bead.id,
            "title": bead.title,
            "elabKey": str(bead.metadata.get(KEY_ELAB_KEY) or ""),
            "status": bead.status,
        }
        for bead in left
        if bead.id in cited
    ]
    if deleted:
        await writer.delete([entry["id"] for entry in deleted])
    return {
        "ok": True,
        "story": story.id,
        "deleted": deleted,
        "repointed": repointed,
        "prerequisites": prerequisites,
        "warnings": warnings,
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {
            "deleted": len(deleted),
            "repointed": len(repointed),
            "prerequisites": len(prerequisites),
            "warnings": len(warnings),
        },
    }
