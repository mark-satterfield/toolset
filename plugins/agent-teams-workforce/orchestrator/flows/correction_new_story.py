"""Prepare the files of a new Story that a correction's missing work needs.

They are written in the correction's folder, with the elaboration lane's own builders, from the
matrix as the correction's design will leave it. ``correction_work`` writes them in the Epic's
work folder, then creates the Story with its Tasks. Only a missing repository is created
earlier, through ``repository_creation.create``, because its Story is specified in it.
"""

from __future__ import annotations

import os
from itertools import chain, count
from pathlib import Path
from typing import TYPE_CHECKING, Final

import buildowner
import hierarchy
from bead_metadata import KEY_ELAB_KEY
from driver_surface_types import ARCH_PATH_ENV, CONTROL_REPO_ENV
from matrix_contract import AUTHORITY_SIDE, KIND_STACK
from matrixstore import matrix_path, update_matrix
from matrixtraverse import ATTR_REPOSITORY
from matrixwrite import put
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.models import StepError
from orchestrator.core.tools import env_path
from orchestrator.flows import repository_creation
from orchestrator.flows.architecture_files import ARCHITECTURE_FOLDER
from orchestrator.flows.correction_matrix import add_elements
from orchestrator.flows.correction_resolve import JOURNALS
from orchestrator.flows.correction_review import planned_facts, settled_text
from orchestrator.flows.correction_state import (
    SPECIFICATION,
    TASKS,
    read_facts,
    record_file,
    runs_folder,
    starts_writing,
    work_folder,
)
from orchestrator.flows.correction_story import ARTIFACTS, SPECIFICATIONS
from orchestrator.flows.correction_text import Draft
from orchestrator.flows.elaboration_files import (
    CONTEXT,
    CRITERIA,
    DATA_MODEL,
    SPEC,
    SPEC_CONTEXT_SCHEMA,
    STORY_DOCUMENT,
    STORY_DOCUMENT_SCHEMA,
    TASK_CONTEXT_FILE,
    TASK_CONTEXT_SCHEMA,
    TASKS_FILE,
    write_contract,
)
from orchestrator.flows.repo_placement import forbidden
from orchestrator.flows.repo_scoping import WEB_TYPE, repository_stacks, story_builds
from orchestrator.flows.spec_authoring import (
    StoryFacts,
    StoryPlan,
    Surfaces,
    addition_entries,
    context_sources,
    not_applicable_text,
    story_contents,
    story_facts,
    story_surfaces,
)
from orchestrator.flows.spec_pack import entry_rows
from orchestrator.flows.story_files import on_disk
from orchestrator.flows.task_decomposition import story_task_context

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from matrix_contract import EntryId
    from matrixstore import Matrix
    from target_contract import DeltaItem

    from orchestrator.core.corrections import Facts
    from orchestrator.core.journal_steps import StepRun
    from orchestrator.flows.correction_matrix import Element
    from orchestrator.flows.correction_story import StoryChoice
    from orchestrator.flows.repo_scoping import RepositoryStacks

CORRECTIONS: Final = "corrections"
SPAN: Final = "span"
ELEMENTS: Final = "elements"


def _files(folder: Path, slug: str) -> dict[str, str]:
    """Name a new Story's files; its span and elements are its own, never its Epic's.

    Returns:
        Each of ``story_files.REQUIRED``, in the folder.

    """
    own: dict[str, str] = {name: str(folder / f"{name}-{slug}.json") for name in (SPAN, ELEMENTS)}
    return {**on_disk(folder, slug), **own}


def final_files(run: StepRun, source: dict[str, JsonValue]) -> dict[str, str]:
    """Name where a new Story's files are written when its correction is applied.

    Args:
        run: A step of its correction.
        source: Its prepared source.

    Returns:
        Each file by its name.

    """
    folder: Path = runs_folder(run) / ARTIFACTS / str(source["epic"]) / CORRECTIONS / record_file(run).stem
    return _files(folder, str(source["slug"]))


def _record_stacks(run: StepRun, home: RepositoryStacks, added: Collection[Element]) -> None:
    """Record the stacks of a missing repository, with its name, since its creation reads them."""
    new: list[Element] = [row for row in added if row["id"] in home.stacks and row["kind"] == KIND_STACK]

    def change(matrix: Matrix) -> None:
        add_elements(matrix, new)
        for stack in home.stacks:
            if not matrix.entry(stack).attributes.get(ATTR_REPOSITORY):
                put(matrix, KIND_STACK, AUTHORITY_SIDE, entry_id=stack, attributes={ATTR_REPOSITORY: home.name})

    starts_writing(run)
    run.tools.portfolio(SPECIFICATION, update_matrix, matrix_path(None, os.environ), change)


def _repository(run: StepRun, home: RepositoryStacks, added: Collection[Element], epic: str) -> str:
    """Find the repository of a new Story, and create it when it does not exist in full.

    Returns:
        Its path.

    Raises:
        StepError: Its creation failed, or it may hold no product entry.

    """
    found: str | None = repository_creation.existing_path(repository_creation.inventory_row(run.tools, home.name))
    if found is None:
        _record_stacks(run, home, added)
        matrix: Matrix = read_facts(run.tools, SPECIFICATION).matrix
        journal: Path = runs_folder(run) / JOURNALS / f"{epic}.step-journal.json"
        record: Path | None = repository_creation.record_unfinished(matrix, journal, epic, home.name)
        if record is None:
            raise StepError(SPECIFICATION, OTHER_CAUSE, (f"no stack names {home.name}, so nothing can create it",))
        creation: repository_creation.Creation = repository_creation.create(run.tools, record, epic)
        found = creation.made.path if creation.made else None
        if found is None and creation.record["status"] == "done":
            found = repository_creation.existing_path(repository_creation.inventory_row(run.tools, home.name))
        if found is None:
            detail: str = f"{record.stem}: {creation.record['attempts'][-1]['detail'] or home.name}"
            raise StepError(SPECIFICATION, OTHER_CAUSE, (detail,))
    path: Path = Path(found).resolve()
    if forbidden(path, env_path(CONTROL_REPO_ENV), read_facts(run.tools, SPECIFICATION).architecture):
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"{path} may hold no product entry",))
    return str(path)


def _items(run: StepRun, choice: StoryChoice, future: Facts) -> list[DeltaItem]:
    """List what a new Story builds. Work with no entry of its own is work on its repository's stacks.

    Returns:
        The items of its repository, which depend only on each other.

    Raises:
        StepError: The matrix places none of it in the repository.

    """
    name: str = choice["repository"].casefold()
    stacks: list[str] = [
        str(stack.id)
        for stack in future.matrix.entries((KIND_STACK,))
        if str(stack.attributes.get(ATTR_REPOSITORY, "")).casefold() == name
    ]
    every: list[DeltaItem]
    entries: list[str] = choice["entries"] or stacks
    every, _ = run.tools.portfolio(SPECIFICATION, story_builds, future.matrix, choice["epic"], entries, [])
    items: list[DeltaItem] = [item for item in every if str(item.get("repository")).casefold() == name]
    if not items:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"the matrix places nothing of it in {choice['repository']}",))
    ids: set[str] = {item["id"] for item in items}
    for item in items:
        if "requires" in item:
            item["requires"] = [needed for needed in item["requires"] if needed in ids]
        if "requiredBy" in item:
            item["requiredBy"] = [user for user in item["requiredBy"] if user in ids]
    buildowner.mark_built_by(items, future.builders, choice["epic"])
    return items


def _slug(facts: Facts, path: str, record: str) -> str:
    """Name a new Story, so no other Story has its elaboration key.

    Returns:
        Its slug.

    """
    taken: set[str | None] = {bead.metadata.get(KEY_ELAB_KEY) for bead in facts.graph.beads.values()}
    base: str = f"{hierarchy.repo_slugs([path])[path]}-{record}"
    names: chain[str] = chain((base,), (f"{base}-{number}" for number in count(2)))
    return next(name for name in names if f"story:{name}" not in taken)


def prepare_story(
    run: StepRun,
    choice: StoryChoice,
    added: Collection[Element],
    facts: Facts,
) -> tuple[StoryChoice, list[Draft]]:
    """Write a new Story's span, elements and repository context, and any document with nothing to specify.

    Args:
        run: The specification step.
        choice: Where the work goes.
        added: The elements the correction's design adds.
        facts: The tracker and the matrix now.

    Returns:
        The choice with the Story's source, whose ``story`` is empty until apply creates it, and
        the places of the documents its author writes.

    """
    future: Facts = planned_facts(run, facts)
    source, frontend = _scope(run, choice, added, future)
    plan: StoryPlan = _plan(run, source, future, frontend=frontend)
    entries, specified = _context(run, plan, source)
    final: dict[str, str] = final_files(run, source)
    drafts: list[Draft] = [Draft(final[name], (final[name],), None, must_change=True) for name in specified]
    return {**choice, "entries": entries, "source": source}, drafts


def _scope(
    run: StepRun,
    choice: StoryChoice,
    added: Collection[Element],
    future: Facts,
) -> tuple[dict[str, JsonValue], bool]:
    """Write a new Story's span and elements.

    Returns:
        Its source, and whether its repository is a frontend repository.

    """
    items: list[DeltaItem] = _items(run, choice, future)
    homes: dict[str, RepositoryStacks] = run.tools.portfolio(SPECIFICATION, repository_stacks, future.matrix, items)
    home: RepositoryStacks = next(iter(homes.values()))
    path: str = _repository(run, home, added, choice["epic"])
    slug: str = _slug(future, path, record_file(run).stem)
    files: dict[str, str] = _files(work_folder(run) / "story", slug)
    placement: dict[str, JsonValue] = json_object({
        "repoPath": path,
        "repoName": home.name,
        "itemIds": [item["id"] for item in items],
        "frontend": WEB_TYPE in home.types,
        "rationale": "The matrix records this repository on the stacks that hold these entries.",
        "slug": slug,
    })
    write_json(Path(files[ELEMENTS]), json_object({"items": items}))
    write_json(
        Path(files[SPAN]),
        {"placements": [placement], "missingRepos": [], "noCode": [], "spanRationale": "The correction's new Story."},
    )
    source: dict[str, JsonValue] = {
        "story": "",
        "epic": choice["epic"],
        "slug": slug,
        "repoPath": path,
        "files": json_object(dict(files)),
    }
    return source, WEB_TYPE in home.types


def _context(run: StepRun, plan: StoryPlan, source: dict[str, JsonValue]) -> tuple[list[str], list[str]]:
    """Write a new Story's repository context, and each document that specifies nothing.

    Returns:
        The entries the Story builds, and the documents its author writes.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    result: Path = runs_folder(run) / ARTIFACTS / plan.epic / ARCHITECTURE_FOLDER / "result.json"
    sources: dict[str, JsonValue] = context_sources(run, result)
    arch: Path = env_path(ARCH_PATH_ENV)
    found: StoryFacts = run.tools.portfolio(SPECIFICATION, story_facts, plan, arch, sources)
    context: Path = write_contract(Path(files[CONTEXT]), found.context, SPEC_CONTEXT_SCHEMA)
    surfaces: Surfaces = story_surfaces(plan.matrix, found.entries, frontend=plan.frontend)
    ids: list[EntryId] = [*found.stacks, *found.entries]
    built: list[dict[str, JsonValue]] = [json_object(row) for row in entry_rows(plan.matrix, ids)]
    needed: dict[str, bool] = {
        SPEC: surfaces.contracts or surfaces.ui,
        DATA_MODEL: surfaces.data_model,
        CRITERIA: True,
    }
    for name in (name for name, specified in needed.items() if not specified):
        text: str = not_applicable_text(name, Path(plan.path).name, built, addition_entries(context))
        Path(files[name]).write_text(text, encoding="utf-8")
    return [str(entry) for entry in found.entries], [name for name, specified in needed.items() if specified]


def _plan(run: StepRun, source: dict[str, JsonValue], future: Facts, *, frontend: bool) -> StoryPlan:
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    scope: hierarchy.SpanFiles = hierarchy.SpanFiles(Path(files[SPAN]), Path(files[ELEMENTS]))
    every: dict[str, JsonValue] = json_object(run.tools.portfolio(TASKS, hierarchy.story_builds, scope))
    return StoryPlan(str(source["epic"]), str(source["repoPath"]), str(source["slug"]), frontend, future.matrix, every)


def story_title(record: corrections.Correction, epic: str) -> str:
    """Name what a correction's own Story's title says after its repository's name.

    Args:
        record: The correction.
        epic: The title of its owner Epic, which is its PRD's title.

    Returns:
        The Epic's title, as an elaboration Story's title has it, and the short name of the missing
        output (else the record's id), so the title tells the Story from the Epic's own Story.

    """
    label: JsonValue = json_object(record["key"]).get("outputKey")
    return f"{epic}: {label if isinstance(label, str) else record['id']}"


def story_description(record: corrections.Correction, contents: str) -> str:
    """State a correction's own Story's description: why the Story exists, then what it builds.

    Args:
        record: The correction.
        contents: The description its Story document states.

    Returns:
        The record's statement in full, which no title carries, followed by the contents.

    """
    statement: str = str(json_object(record["need"])["statement"]).strip()
    return f"Why the Story exists:\n{statement}\n\n{contents}"


def complete_story(run: StepRun, source: dict[str, JsonValue], facts: Facts) -> None:
    """Write the rest of a new Story's files from its settled text: its Tasks are then the only thing it lacks.

    Args:
        run: The Tasks step.
        source: Its source.
        facts: The tracker and the matrix now.

    """
    future: Facts = planned_facts(run, facts)
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    final: dict[str, str] = final_files(run, source)
    said: dict[str, str] = settled_text(run, "specification")
    for name in (name for name in SPECIFICATIONS if final[name] in said):
        Path(files[name]).write_text(said[final[name]], encoding="utf-8")
    documents: Sequence[Path] = [Path(files[name]) for name in SPECIFICATIONS]
    record: corrections.Correction = corrections.read(record_file(run))
    title: str = story_title(record, facts.graph.beads[str(source["epic"])].title)
    context: Path = Path(files[CONTEXT])
    stated: dict[str, JsonValue] = run.tools.portfolio(
        TASKS,
        story_contents,
        documents,
        context,
        title,
        future.matrix,
        facts.architecture,
    )
    stated["description"] = story_description(record, str(stated["description"]))
    write_contract(Path(files[STORY_DOCUMENT]), stated, STORY_DOCUMENT_SCHEMA)
    plan: StoryPlan = _plan(run, source, future, frontend=bool(strict_json(context)["frontend"]))
    journals: Path = runs_folder(run) / JOURNALS
    tasks: dict[str, JsonValue] = run.tools.portfolio(TASKS, story_task_context, plan, facts.graph, journals, [])
    write_contract(Path(files[TASK_CONTEXT_FILE]), tasks, TASK_CONTEXT_SCHEMA)
    write_json(Path(files[TASKS_FILE]), {"tasks": [], "edges": [], "scores": []})


def new_files(run: StepRun, source: dict[str, JsonValue], tasks: str) -> dict[str, str]:
    """State what each file of a new Story holds where apply writes it.

    Args:
        run: The apply step.
        source: Its prepared source.
        tasks: The text of its Tasks file.

    Returns:
        Each final file's text; files that name each other name their final paths.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    final: dict[str, str] = final_files(run, source)
    folder: str = f"{Path(files[CRITERIA]).parent}{os.sep}"
    target: str = f"{Path(final[CRITERIA]).parent}{os.sep}"
    texts: dict[str, str] = {
        name: tasks if name == TASKS_FILE else Path(path).read_text(encoding="utf-8") for name, path in files.items()
    }
    return {final[name]: text.replace(folder, target) for name, text in texts.items()}


def story_key(source: dict[str, JsonValue]) -> str:
    """Name a Story's elaboration key.

    Args:
        source: Its source.

    Returns:
        The key its bead has.

    """
    return f"story:{source['slug']}"


def own_stories(facts: Facts, tasks: Collection[str], record: str) -> list[str]:
    """Find the Stories that a record's attempts created.

    Args:
        facts: The tracker.
        tasks: The Tasks its attempts wrote.
        record: The record's id.

    Returns:
        Each such Story of those Tasks, in id order.

    """
    parents: set[str] = {parent for task in tasks if (parent := facts.graph.beads[task].parent)}
    return sorted(
        story
        for story in parents
        if story in facts.graph.beads and record in str(facts.graph.beads[story].metadata.get(KEY_ELAB_KEY, ""))
    )
