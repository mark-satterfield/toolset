"""Write a Story's Task beads, creating the Story with them when it does not exist yet."""

from __future__ import annotations

import copy
from collections import Counter
from pathlib import Path
from typing import Unpack

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import hierarchy
from atw.beads.create import create_bead
from atw.beads.model import Bead as PortBead
from atw.beads.model import BeadChange, BeadSpec
from beadcontracts import (
    StoryTasksOptions,
    StoryTasksWrite,
    TaskWrite,
    TaskWriteOptions,
    WrittenTask,
)
from beadgraph import (
    Bead,
    Writer,
    bead_of,
    children,
)
from contracts import JsonObject, JsonValue
from hierarchy import (
    HierarchyError,
    StoryFiles,
    Task,
    read_story,
    take_warnings,
)
from scoring import JUDGED_HASH_KEY
from typeguard import CollectionCheckStrategy, check_type, typechecked

# isort: split
from bead_metadata import (
    KEY_ELAB_KEY,
    KEY_REPO_PATH,
)

# isort: split
from beadwrite.common import (
    ARGUMENT_ERROR,
    DEFAULT_PRIORITY,
    INFRASTRUCTURE_LABEL,
    by_elab_key,
    refresh_bead,
    task_started,
)
from beadwrite.foreign import drop_foreign_built
from beadwrite.matching import match_tasks
from beadwrite.plan import PreparedPlan, prepared_plan
from beadwrite.task_text import judged_hash, task_metadata, task_text


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def write_task(
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    **options: Unpack[TaskWriteOptions],
) -> TaskWrite:
    """Write one Task bead of a Story from its saved Tasks file; its edges are written apart.

    The one-Task form of `write_story_tasks`, for a caller that writes chosen Tasks: the Task is
    found by its elaboration key among the Story's Task beads, refreshed where it differs, left as
    it is once building has started, and never created a second time.

    Returns:
        The Task identity, content action, and warnings.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(writer, Writer)) or not (isinstance(epic_id, str)) or not (isinstance(files, StoryFiles)):
        raise TypeError(ARGUMENT_ERROR)
    check_type(options, TaskWriteOptions, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    written: StoryTasksWrite = await _StoryTaskWriter(
        writer,
        epic_id,
        files,
        {
            "root": options["root"],
            "keys": [options["key"]],
            "packages_dir": options.get("packages_dir"),
            "append_only": options.get("append_only", False),
        },
    ).execute()
    task: WrittenTask = written["tasks"][0]
    return {
        "ok": True,
        "story": written["story"],
        "task": task,
        "warnings": written["warnings"],
        "dryRun": written["dryRun"],
        "planned": written["planned"],
        "summary": {
            "key": task["key"],
            "id": task["id"],
            "action": task["action"],
            "warnings": len(written["warnings"]),
        },
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def write_story_tasks(
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    **options: Unpack[StoryTasksOptions],
) -> StoryTasksWrite:
    """Write a Story's Task beads at once from its saved Tasks file; their edges are written apart.

    One plan read, one read of the Story and of its Task beads, then every Task the Story lacks is
    created through `create_bead`, under its Story. A Story bead that does not exist yet is created
    first, and only when it has a Task to create, so a Story never exists without a Task; when there
    is no Task to create, no Story is created and the result's ``story`` is empty. `create_bead` is
    keyed by the elaboration key, so a rerun after a failure part way creates only what is missing.
    Each Task is found by its elaboration key among the Story's Task beads: one that exists is
    refreshed where it differs (one `bd update` each), or left as it is once building has started.
    A created bead carries no label of its parent's; a Task of the infrastructure vocabulary carries
    the `infrastructure` label. `write_story_task_edges` sets the edges once every Task of the Story
    is written.

    Returns:
        Each Task's identity and content action, in build order, and the warnings.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(writer, Writer)) or not (isinstance(epic_id, str)) or not (isinstance(files, StoryFiles)):
        raise TypeError(ARGUMENT_ERROR)
    check_type(options, StoryTasksOptions, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    return await _StoryTaskWriter(writer, epic_id, files, options).execute()


def _written(task: Task, bead_id: str, action: str) -> WrittenTask:
    """Return what writing one Task did.

    Returns:
        The Task's identity and content action.

    """
    return {
        "key": task.key,
        "elabKey": task.elab_key,
        "id": bead_id,
        "action": action,
        "title": task.title,
        "dependsOn": task.depends_on,
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
class _StoryTaskWriter:
    """Keep the facts read once for writing the chosen Tasks of one Story."""

    writer: Writer
    epic_id: str
    files: StoryFiles
    options: StoryTasksOptions
    root: Path | None
    story_id: str
    priority: dict[str, JsonValue]
    beads: list[Bead]
    keyed: dict[str, Bead]
    matched: dict[str, Bead]

    def __init__(self, writer: Writer, epic_id: str, files: StoryFiles, options: StoryTasksOptions) -> None:
        if (
            not (isinstance(writer, Writer))
            or not (isinstance(epic_id, str))
            or not (isinstance(files, StoryFiles))
            or not (isinstance(options, dict))
        ):
            raise TypeError(ARGUMENT_ERROR)
        self.writer = writer
        self.epic_id = epic_id
        self.files = files
        self.options = options
        self.root = options["root"]

    def _chosen(self, tasks: list[Task]) -> list[Task]:
        """Return the Tasks to write, in build order: the keys asked for, or every Task.

        Returns:
            The Tasks.

        Raises:
            HierarchyError: The Story has no repository, or a key names no Task of the plan.

        """
        if not self.files.repo.strip():
            msg: str = f"story:{self.files.slug} has no repository: a Task is never written without one"
            raise HierarchyError(msg)
        keys: list[str] | None = self.options.get("keys")
        if keys is None:
            return tasks
        by_key: dict[str, Task] = {t.key: t for t in tasks}
        unknown: list[str] = [key for key in keys if key not in by_key]
        if unknown:
            msg = f"{self.files.tasks_file.name} has no Task {', '.join(unknown)}"
            raise HierarchyError(msg)
        return [by_key[key] for key in keys]

    async def _read_story(self) -> None:
        """Read the Story bead and its Task beads.

        A Story that does not exist yet has an empty id and no Task bead; :meth:`execute` creates it
        before its first Task.
        """
        records: list[JsonObject] = await children(self.writer.beads, self.epic_id, "story")
        story: Bead | None = by_elab_key(sorted((bead_of(r) for r in records), key=lambda b: b.id)).get(
            f"story:{self.files.slug}",
        )
        if story is None:
            self.story_id = ""
            self.priority = {}
            self.keyed = {}
            self.beads = []
            return
        self.story_id = story.id
        tasks: list[JsonObject] = await children(self.writer.beads, self.story_id, "task")
        self.priority = {str(r["id"]): r.get("priority") for r in tasks}
        beads: list[Bead] = sorted((bead_of(r) for r in tasks), key=lambda b: b.id)
        self.keyed = by_elab_key(beads)
        self.beads = beads

    async def execute(self) -> StoryTasksWrite:
        """Prepare the chosen Tasks, create the missing ones, and refresh the rest.

        Returns:
            Each chosen Task's identity and content action, in build order, and the warnings.

        """
        take_warnings()
        prepared: PreparedPlan = prepared_plan(self.files, self.root, self.options.get("packages_dir"))
        tasks: list[Task] = copy.deepcopy(list(prepared.tasks))
        await drop_foreign_built(self.writer.beads, tasks)
        chosen: list[Task] = self._chosen(tasks)
        await self._read_story()
        self.matched, _ = match_tasks(tasks, self.beads, self.files.slug, prepared.items)
        warnings: list[str] = take_warnings()
        missing: list[tuple[Task, str, dict[str, str]]] = []
        done: dict[str, WrittenTask] = {}
        for task in chosen:
            bead: Bead | None = (
                self.keyed.get(task.elab_key or "") if self.options.get("append_only") else self.matched.get(task.key)
            )
            text: str = task_text(task, self.root)
            meta: dict[str, str] = task_metadata(task)
            if task.sizes:
                meta[JUDGED_HASH_KEY] = judged_hash(
                    task.title,
                    text,
                    self.priority.get(bead.id) if bead else DEFAULT_PRIORITY,
                )
            if bead is None:
                missing.append((task, text, meta))
            else:
                done[task.key] = _written(task, bead.id, await self._existing(task, bead, text, meta))
        story_created: bool = bool(missing) and not self.story_id
        if story_created:
            self.story_id = await self._create_story()
        for task, text, meta in missing:
            done[task.key] = _written(task, await self._create_task(task, text, meta), "created")
        written: list[WrittenTask] = [done[task.key] for task in chosen]
        counts: Counter[str] = Counter(task["action"] for task in written)
        return {
            "ok": True,
            "story": self.story_id,
            "storyCreated": story_created,
            "tasks": written,
            "warnings": warnings,
            "dryRun": self.writer.dry_run,
            "planned": self.writer.planned,
            "summary": {
                "created": counts["created"],
                "updated": counts["updated"],
                "unchanged": counts["unchanged"],
                "started": counts["unchanged-started"],
                "warnings": len(warnings),
            },
        }

    async def _create_story(self) -> str:
        """Create the Story bead from its Story document.

        Returns:
            Its id.

        """
        story: hierarchy.Story = read_story(self.files, self.root)
        return await self._create(
            BeadSpec(
                kind="story",
                title=story.title,
                description=story.description,
                parent=self.epic_id,
                metadata=dict(story.metadata),
                acceptance="\n".join(story.acceptance),
                notes=f"{KEY_REPO_PATH}: {self.files.repo}",
            ),
            story.metadata[KEY_ELAB_KEY],
        )

    async def _create_task(self, task: Task, text: str, metadata: dict[str, str]) -> str:
        """Create one Task bead under the Story.

        Returns:
            Its id.

        """
        return await self._create(
            BeadSpec(
                kind="task",
                title=task.title,
                description=text,
                parent=self.story_id,
                labels=(INFRASTRUCTURE_LABEL,) if task.infrastructure else (),
                metadata=metadata,
                acceptance="\n".join(task.acceptance),
                notes=f"{KEY_REPO_PATH}: {task.repo_path}",
            ),
            task.elab_key or task.key,
        )

    async def _create(self, spec: BeadSpec, key: str) -> str:
        """Create a bead through `create_bead`, or record it in a dry run under its key.

        Returns:
            The bead's id; in a dry run, its key.

        """
        if self.writer.dry_run:
            self.writer.planned.append({"op": "create", "id": key, "args": [spec.kind, spec.parent or "", spec.title]})
            return key
        created: PortBead = await create_bead(
            self.writer.beads,
            kind=spec.kind,
            parent=spec.parent,
            key=key,
            title=spec.title,
            description=spec.description,
            labels=spec.labels,
            metadata=spec.metadata,
            acceptance=spec.acceptance,
            notes=spec.notes,
        )
        return created.id

    async def _existing(self, task: Task, bead: Bead, text: str, meta: dict[str, str]) -> str:
        """Retain or refresh a Task that has a bead.

        Returns:
            The content action.

        Raises:
            HierarchyError: An append-only write conflicts with an existing durable Task key.

        """
        if self.options.get("append_only"):
            if (
                bead.title != task.title
                or bead.description != text
                or any(bead.metadata.get(key) != value for key, value in meta.items())
            ):
                message: str = f"Append-only producer Task key conflicts with existing Task {bead.id}"
                raise HierarchyError(message)
            return "unchanged"
        if task_started(bead):
            return "unchanged-started"
        action: str = "updated" if await refresh_bead(self.writer, bead, task.title, text, meta) else "unchanged"
        if task.infrastructure:
            await self.writer.update(bead.id, BeadChange(add_labels=(INFRASTRUCTURE_LABEL,)))
        return action
