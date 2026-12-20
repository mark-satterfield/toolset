"""Write a Story's Task beads, creating the Story with them when it does not exist yet."""

from __future__ import annotations

import copy
from collections import Counter
from pathlib import Path
from typing import Unpack

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import beadgraph
import hierarchy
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
    built_producer_stories,
    drop_cross_repository_built,
    keep_same_repository_overlaps,
    overlap_tasks,
    published_producer_stories,
    read_story,
    str_list,
    take_warnings,
    wait_for_releases,
)
from scoring import JUDGED_HASH_KEY
from typeguard import CollectionCheckStrategy, check_type, typechecked

# isort: split
from bead_metadata import (
    KEY_ELAB_KEY,
    KEY_RELEASES_PACKAGE,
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
from beadwrite.matching import match_tasks
from beadwrite.plan import PreparedPlan, prepared_plan
from beadwrite.task_text import judged_hash, task_metadata, task_text


def drop_foreign_built(repo: Path | None, tasks: list[Task]) -> None:
    """Settle the Tasks' blockers in other Epics from the tracker's repository paths.

    A ``built`` prerequisite on another repository's Story is left out, each overlapping Task in
    the Task's own repository becomes a blocker, and a ``published`` prerequisite waits for the
    Task that releases the producer Story's package.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        tasks: The Tasks about to be written, changed in place.

    """
    stories: dict[str, Bead] = beadgraph.listed(repo, built_producer_stories(tasks))
    drop_cross_repository_built(tasks, {bead.id: bead.metadata.get(KEY_REPO_PATH, "") for bead in stories.values()})
    overlapping: dict[str, Bead] = beadgraph.listed(repo, overlap_tasks(tasks))
    keep_same_repository_overlaps(
        tasks,
        {bead.id: bead.metadata.get(KEY_REPO_PATH, "") for bead in overlapping.values()},
    )
    wait_for_releases(tasks, _release_tasks(repo, published_producer_stories(tasks)))


def _release_tasks(repo: Path | None, stories: list[str]) -> dict[str, str]:
    """Find the Task of each Story that releases its package, an open one before a closed one.

    Returns:
        Story -> its release Task, for each Story that has one.

    """
    found: dict[str, str] = {}
    for story in stories:
        releases: list[Bead] = [
            bead
            for record in beadgraph.children(repo, story, "task")
            if (bead := beadgraph.bead_of(record)).metadata.get(KEY_RELEASES_PACKAGE)
        ]
        if releases:
            found[story] = min(releases, key=lambda bead: (bead.closed, bead.id)).id
    return found


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def write_task(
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
    written: StoryTasksWrite = _StoryTaskWriter(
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
def write_story_tasks(
    writer: Writer,
    epic_id: str,
    files: StoryFiles,
    **options: Unpack[StoryTasksOptions],
) -> StoryTasksWrite:
    """Write a Story's Task beads at once from its saved Tasks file; their edges are written apart.

    One plan read, one read of the Story and of its Task beads, then every Task the Story lacks in
    one `bd create --graph` transaction. A Story bead that does not exist yet is created in that
    same transaction, with its Tasks as its children, so a Story never exists without a Task; when
    there is no Task to create, no Story is created and the result's ``story`` is empty. Each Task
    is found by its elaboration key among the Story's Task beads: one that exists is refreshed where
    it differs (one `bd update` each), or left as it is once building has started, and is never
    created a second time, so a rerun creates nothing. A created Task carries the Story's labels, as
    `bd create --parent` gives a child its parent's. `write_story_task_edges` sets the edges once
    every Task of the Story is written.

    Returns:
        Each Task's identity and content action, in build order, and the warnings.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(writer, Writer)) or not (isinstance(epic_id, str)) or not (isinstance(files, StoryFiles)):
        raise TypeError(ARGUMENT_ERROR)
    check_type(options, StoryTasksOptions, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    return _StoryTaskWriter(writer, epic_id, files, options).execute()


def _graph_node(task: Task, text: str, metadata: dict[str, str], parent: str, inherited: list[str]) -> JsonObject:
    """Return the `bd create --graph` node that writes one Task as `bd create --parent` would.

    Args:
        task: The Task.
        text: Its description.
        metadata: Its metadata.
        parent: Its Story bead, or the Story's elaboration key (``story:<slug>``) when the same
            transaction creates the Story.
        inherited: The Story's labels, which `bd create --parent` gives a child.

    Returns:
        The node, keyed by the Task's elaboration key.

    """
    labels: list[str] = list(dict.fromkeys([*inherited, *([INFRASTRUCTURE_LABEL] if task.infrastructure else [])]))
    node: JsonObject = {
        "key": task.elab_key or task.key,
        "title": task.title,
        "type": "task",
        "description": text,
        "notes": f"{KEY_REPO_PATH}: {task.repo_path}",
        "metadata": dict(metadata),
    }
    node["parent_key" if parent.startswith("story:") else "parent_id"] = parent
    if task.acceptance:
        node["acceptance_criteria"] = "\n".join(task.acceptance)
    if labels:
        node["labels"] = list(labels)
    return node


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
    story_labels: list[str]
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

    def _read_story(self) -> None:
        """Read the Story bead, its labels and its Task beads.

        A Story that does not exist yet has an empty id, the Epic's labels (the labels `bd create
        --parent` would give it) and no Task bead; :meth:`execute` creates it with its Tasks.
        """
        records: list[JsonObject] = children(self.writer.repo, self.epic_id, "story")
        by_id: dict[str, JsonObject] = {str(r["id"]): r for r in records}
        story: Bead | None = by_elab_key(sorted((bead_of(r) for r in records), key=lambda b: b.id)).get(
            f"story:{self.files.slug}",
        )
        if story is None:
            self.story_id = ""
            self.story_labels = beadgraph.labels_of(self.writer.repo, self.epic_id)
            self.priority = {}
            self.keyed = {}
            self.beads = []
            return
        self.story_id = story.id
        self.story_labels = str_list(by_id[story.id].get("labels") or [])
        tasks: list[JsonObject] = children(self.writer.repo, self.story_id, "task")
        self.priority = {str(r["id"]): r.get("priority") for r in tasks}
        beads: list[Bead] = sorted((bead_of(r) for r in tasks), key=lambda b: b.id)
        self.keyed = by_elab_key(beads)
        self.beads = beads

    def execute(self) -> StoryTasksWrite:
        """Prepare the chosen Tasks, create the missing ones at once, and refresh the rest.

        Returns:
            Each chosen Task's identity and content action, in build order, and the warnings.

        """
        take_warnings()
        prepared: PreparedPlan = prepared_plan(self.files, self.root, self.options.get("packages_dir"))
        tasks: list[Task] = copy.deepcopy(list(prepared.tasks))
        drop_foreign_built(self.writer.repo, tasks)
        chosen: list[Task] = self._chosen(tasks)
        self._read_story()
        self.matched, _ = match_tasks(tasks, self.beads, self.files.slug, prepared.items)
        warnings: list[str] = take_warnings()
        nodes: list[JsonObject] = []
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
                parent: str = self.story_id or f"story:{self.files.slug}"
                nodes.append(_graph_node(task, text, meta, parent, self.story_labels))
            else:
                done[task.key] = _written(task, bead.id, self._existing(task, bead, text, meta))
        story_node: JsonObject | None = self._story_node() if nodes and not self.story_id else None
        ids: dict[str, str] = self.writer.create_many([story_node, *nodes] if story_node else nodes)
        if story_node is not None:
            self.story_id = ids[str(story_node["key"])]
        written: list[WrittenTask] = [
            done.get(task.key) or _written(task, ids[task.elab_key or task.key], "created") for task in chosen
        ]
        counts: Counter[str] = Counter(task["action"] for task in written)
        return {
            "ok": True,
            "story": self.story_id,
            "storyCreated": story_node is not None,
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

    def _story_node(self) -> JsonObject:
        """Return the `bd create --graph` node of the Story, created in the transaction that creates its Tasks.

        The node carries what the Story document gives it and the Epic's labels; each Task node of
        the same transaction names it as its parent (``parent_key``).

        Returns:
            The node, keyed by the Story's elaboration key.

        """
        story: hierarchy.Story = read_story(self.files, self.root)
        node: JsonObject = {
            "key": story.metadata[KEY_ELAB_KEY],
            "title": story.title,
            "type": "story",
            "description": story.description,
            "parent_id": self.epic_id,
            "notes": f"{KEY_REPO_PATH}: {self.files.repo}",
            "metadata": dict(story.metadata),
        }
        if story.acceptance:
            node["acceptance_criteria"] = "\n".join(story.acceptance)
        if self.story_labels:
            node["labels"] = list(self.story_labels)
        return node

    def _existing(self, task: Task, bead: Bead, text: str, meta: dict[str, str]) -> str:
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
        action: str = "updated" if refresh_bead(self.writer, bead, task.title, text, meta) else "unchanged"
        if task.infrastructure:
            self.writer.bd(["label", "add", bead.id, INFRASTRUCTURE_LABEL])
        return action
