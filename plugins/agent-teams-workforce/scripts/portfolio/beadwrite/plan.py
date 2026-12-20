"""Read and key a Story's Task plan from its saved documents; runs no `bd` command."""

from __future__ import annotations

import copy
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import hierarchy
from beadcontracts import (
    PlannedTask,
    StoryBuild,
    TaskPlan,
)
from hierarchy import (
    ReadTaskOptions,
    StoryFiles,
    Task,
    check_cds_contract,
    check_detailed_work,
    derive_prerequisites,
    elab_slug,
    item_briefs,
    note_warnings,
    plan_inputs_digest,
    planned_items,
    read_story,
    read_tasks,
    released_package,
    remediation_missing,
    remediation_of,
    settle_release,
    settle_remediation,
    story_builds,
    take_warnings,
    uncited_work,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split
from matrixstore import Matrix, matrix_path, shared_matrix
from recon_contract import DESIGN_SOURCES, DesignSource

# isort: split
from beadwrite.common import ARGUMENT_ERROR


def _item_order(item: str) -> list[int | str]:
    """Return the natural sort key of a delta item id, so D2 sorts before D10.

    Args:
        item: The id.

    Returns:
        Its text and number runs, the numbers as ints.

    """
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", item)]


def _work_cited(ids: list[str], work: list[str] | None) -> list[str]:
    """Return the work items among a Task's cited ids, naturally sorted.

    Args:
        ids: The ids the Task cites in `requirementIds`.
        work: The ids the repository's detailing marks add, modify or remove, or None.

    Returns:
        The cited work item ids, each once, in natural order.

    """
    marked: set[str] = set(work or [])
    return sorted({i.strip() for i in ids if i.strip() in marked}, key=_item_order)


def title_key(task: Task, slug: str) -> str:
    """Return the key a Task got from its title before keys came from its work items.

    Args:
        task: The Task.
        slug: The Story's repository slug.

    Returns:
        `task:<slug>:<title slug>`.

    """
    return f"task:{slug}:{elab_slug(task.title)}"


def _assign_keys(tasks: list[Task], slug: str, work: list[str] | None) -> None:
    """Give each Task its durable key, in build order.

    A Task keeps the key its `reuses` names when no earlier Task took it. Otherwise its key
    is `task:<slug>:items:<the work items it cites, naturally sorted>`, so a Task re-decomposed
    under another title keeps its key; a Task citing no work item is keyed by its title.
    Two Tasks with the same base key are suffixed `-2`, `-3` ... in build order.

    Args:
        tasks: The Tasks, in build order; each gains its elaboration key.
        slug: The Story's repository slug.
        work: The ids the repository's detailing marks add, modify or remove, or None.

    """
    t: Task
    key: str
    n: int
    taken: set[str] = set()
    for t in tasks:
        if t.reuses and t.reuses not in taken:
            key = t.reuses
        else:
            cited: list[str] = _work_cited(t.requirement_ids, work)
            base: str = f"task:{slug}:items:{'+'.join(elab_slug(i) for i in cited)}" if cited else title_key(t, slug)
            key, n = base, 2
            while key in taken:
                key = f"{base}-{n}"
                n += 1
        taken.add(key)
        t.elab_key = key


@dataclass(frozen=True)
class PreparedPlan:
    """A Story's planned Tasks and what they were read against, prepared once per input digest."""

    tasks: tuple[Task, ...]
    warnings: tuple[str, ...]
    """What reading the Tasks normalized, handed back to `take_warnings` on every reuse."""
    items: dict[str, StoryBuild]
    """Every detailed delta item of the Epic (`story_builds` of the span)."""


#: How many prepared plans one process keeps: one per Story being written, the oldest dropped first.
_PREPARED_LIMIT: Final = 8
_PREPARED: OrderedDict[str, PreparedPlan] = OrderedDict()
_PREPARED_LOCK: Final = threading.Lock()


def _read_plan(files: StoryFiles, root: Path | None, packages_dir: str | None) -> list[Task]:
    """Read a Story's saved Tasks, each with its durable key, in build order.

    Returns:
        The Tasks; what reading them normalized is held for `take_warnings`.

    """
    saved: hierarchy.Story = read_story(files, root)
    tasks: list[hierarchy.Task] = read_tasks(
        files,
        root,
        ReadTaskOptions(files.slug, files.repo, saved.decision_ids, packages_dir),
    )
    check_detailed_work(files, tasks)
    tasks = derive_prerequisites(files, tasks)
    matrix: Matrix = shared_matrix(matrix_path(None, os.environ))
    settle_remediation(tasks, remediation_of(files.task_context))
    settle_release(tasks, released_package(matrix, Path(files.repo)))
    check_cds_contract(files.slug, tasks)
    _assign_keys(tasks, files.slug, planned_items(files))
    return tasks


def prepared_plan(files: StoryFiles, root: Path | None, packages_dir: str | None) -> PreparedPlan:
    """Return a Story's prepared plan, reading its files only when their content changed.

    The plan is keyed by the digest of every input it reads (`hierarchy.plan_inputs_digest`), so
    a correction merged into the Tasks file, an edited span or a new matrix prepares a new plan.
    Nothing read from the tracker is held: each write rereads its Story's beads.

    Returns:
        The prepared plan; its warnings are held for `take_warnings` as a fresh read holds them.

    """
    digest: str | None = plan_inputs_digest(files, root, packages_dir)
    with _PREPARED_LOCK:
        held: PreparedPlan | None = None if digest is None else _PREPARED.get(digest)
        if held is not None:
            _PREPARED.move_to_end(digest or "")
    if held is not None:
        note_warnings(held.warnings)
        return held
    pending: list[str] = take_warnings()
    try:
        tasks: list[Task] = _read_plan(files, root, packages_dir)
    finally:
        produced: list[str] = take_warnings()
        note_warnings([*pending, *produced])
    prepared: PreparedPlan = PreparedPlan(tuple(tasks), tuple(produced), story_builds(files.scope))
    if digest is not None:
        with _PREPARED_LOCK:
            _PREPARED[digest] = prepared
            while len(_PREPARED) > _PREPARED_LIMIT:
                _PREPARED.popitem(last=False)
    return prepared


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def plan_tasks(files: StoryFiles, root: Path | None, packages_dir: str | None = None) -> list[Task]:
    """Return a Story's saved Tasks, each with its durable key, in build order.

    Reads the Story document, the Tasks file and the span's two files; runs no `bd` command.
    Inputs whose content has not changed since the last read in this process are not read
    again: the Tasks are copies of the prepared plan, so a caller may change them.

    Args:
        files: The repository's saved files.
        root: The project root spec references are recorded relative to, or None.
        packages_dir: The packages directory a cited cds bundle must sit in, or None.

    Returns:
        The Tasks.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(files, StoryFiles))
        or not (isinstance(root, Path) or root is None)
        or not (isinstance(packages_dir, str) or packages_dir is None)
    ):
        raise TypeError(ARGUMENT_ERROR)
    return copy.deepcopy(list(prepared_plan(files, root, packages_dir).tasks))


def _design_source(value: str) -> DesignSource:
    """Return the recon contract's design source the text names.

    Returns:
        The contract design source equal to `value`.

    Raises:
        ValueError: When the text is not a design source the contract allows.

    """
    for source in DESIGN_SOURCES:
        if value == source:
            return source
    message: str = f"cds design source {value!r} is not one of {DESIGN_SOURCES}"
    raise ValueError(message)


def _planned_task(task: Task) -> PlannedTask:
    result: PlannedTask = {
        "key": task.key,
        "elabKey": task.elab_key,
        "title": task.title,
        "dependsOn": task.depends_on,
        "blockedByExternal": task.blocked_by_external,
    }
    if task.cds_design_source:
        result["designSource"] = _design_source(task.cds_design_source)
    return result


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def plan_story_tasks(files: StoryFiles, *, root: Path | None, packages_dir: str | None = None) -> TaskPlan:
    """Return a Story's Tasks in build order with their durable keys; runs no `bd` command.

    Args:
        files: The repository's saved files.
        root: The project root spec paths are recorded relative to.
        packages_dir: The packages directory a cited cds bundle must sit in, or None.

    Returns:
        Each Task's local key, elaboration key, title and the local keys it depends on, and
        `uncited`: the items of what the Story builds that no Task cites.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(files, StoryFiles))
        or not (isinstance(root, Path) or root is None)
        or not (isinstance(packages_dir, str) or packages_dir is None)
    ):
        raise TypeError(ARGUMENT_ERROR)
    take_warnings()
    tasks: list[hierarchy.Task] = plan_tasks(files, root, packages_dir)
    warnings: list[str] = take_warnings()
    uncited: list[str] = uncited_work(files, tasks)
    return {
        "ok": True,
        "slug": files.slug,
        "warnings": warnings,
        "uncited": uncited,
        "uncitedItems": item_briefs(files, uncited),
        "unsized": [t.key for t in tasks if not t.sizes],
        "remediationMissing": remediation_missing(tasks, remediation_of(files.task_context)),
        "tasks": [_planned_task(task) for task in tasks],
        "summary": {"tasks": len(tasks), "warnings": len(warnings)},
    }
