"""One repository's Tasks, as steps of the Epic's journal.

The Story bead write plans one container per repository under the Tasks container with its first
step, the decomposition context. That step plans the decomposer session and the plan step. The
plan step reads the Tasks file the decomposer wrote and plans what the plan calls for: a correction
session and another plan step when an item is uncited or a Task is unsized, at most ``CORRECTIONS``
times before a gap that remains fails the repository's Tasks as an item; otherwise the step that
writes the Story's Task beads at once, the step that retires the Task beads the plan no longer
names, the Story's edges and the written record. A journal planned with one step per Task bead
write runs those steps as planned; each writes its one Task.

The plan step, the Task bead write and the retiring step first check the Tasks file and the
corrections they read against the contracts those files are written to now. A file its contract
now refuses was written to an earlier contract: its writer, and every step after it inside its
repository's container, is set back to planned (``StaleInputError``), and the writer's next
session is handed what the check found.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Final

# The bead metadata keys are generated from the beads-contract schema, their one definition.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "beads-contract" / "scripts"))
import beadgraph
import beadwrite
import hierarchy
import strictschema
from bead_metadata import ARG_REQUIREMENT_IDS, KEY_ELAB_KEY, KEY_REMEDIATES_REPOSITORY, KEY_REQUIREMENT_IDS
from matrixstore import Matrix, matrix_path, read_matrix
from matrixtasks import WorkBatch, tasks_of, work_batch
from typeguard import CollectionCheckStrategy, check_type

from orchestrator.core import item_loop, step_journal
from orchestrator.core.agents import CONTENT_FAILURES, strict_json
from orchestrator.core.findings import record_for_run, record_skipped_cycles
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.item_args import KEYS
from orchestrator.core.journal_changes import create_child_journal
from orchestrator.core.journal_registry import agent_step, needs_params, script_step
from orchestrator.core.journal_steps import (
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
    value_artifact,
)
from orchestrator.core.models import OutputValidator, StaleInputError, StepError
from orchestrator.flows.architecture_files import ARTIFACT_TRD
from orchestrator.flows.build_ownership import refuse_ownership_drift
from orchestrator.flows.elaboration_files import (
    ARTIFACT_ELEMENTS,
    ARTIFACT_SPAN,
    ARTIFACT_TESTS_SPAN,
    CONTEXT,
    CRITERIA,
    DATA_MODEL,
    DECOMPOSER,
    REPOSITORY,
    SPEC,
    SPEC_PACK,
    STORY,
    STORY_DOCUMENT,
    STORY_TASK_EDGES,
    TASK,
    TASK_CONTEXT,
    TASK_CONTEXT_FILE,
    TASK_CONTEXT_SCHEMA,
    TASK_CORRECTION,
    TASK_EDGE_COUNTS,
    TASK_GAPS,
    TASK_KEY,
    TASK_PLAN,
    TASK_PLAN_RECORD,
    TASK_RECORD,
    TASK_RETIRE,
    TASK_WRITE,
    TASKS_FILE,
    TASKS_RESULT,
    TASKS_WRITE,
    UI_SOURCES,
    WORK,
    Repository,
    control_repository,
    creating,
    handed_on,
    objects,
    project_root,
    repository,
    repository_of,
    span_files,
    story_files,
    strings,
    task_context_path,
    tasks_path,
    write_contract,
)
from orchestrator.flows.elaboration_support import TASK_DECOMPOSITION_PHASE, enter_phase
from orchestrator.flows.producers import producer_candidates
from orchestrator.flows.repo_scoping import BuildContext, build_context, item_stacks
from orchestrator.flows.spec_authoring import StoryPlan, design_system, items_by_story

# isort: split
# The journal modules put the pipeline-contracts scripts directory on sys.path.
from step_journal_contract import BEAD_TYPE_STORY, BEAD_TYPE_TASK, KIND_VALUE, BeadId

if TYPE_CHECKING:
    from collections.abc import Callable

    from beadcontracts import TaskPlan
    from matrix_contract import EntryId
    from step_journal_contract import Step, StepId, StepPlan

WORK_DECOMPOSE: Final = "decompose"
WORK_GAPS: Final = "gaps"
"""What a step of the decomposer does: the decomposition, or the correction of its gaps."""
GAPS_BEFORE: Final = "gaps before the correction"
RETIRED: Final = "tasks retired"
TASK_WARNINGS: Final = "task warnings"
TASKS_WRITTEN: Final = "tasks written"
WRITTEN_STORY: Final = "written story"
SCHEMAS: Final = "skills/artifact-handoff/schemas"
TASKS_SCHEMA: Final = "tasks.schema.json"
TASKS_CORRECTION_SCHEMA: Final = "tasks-correction.schema.json"
STALE_LABEL: Final = "what the current check found in your earlier output: correct every one in the output"
"""The label of the file that hands a decomposer step set back to planned what its earlier output fails."""
TASK_GAPS_SCHEMA: Final = "task-gaps.schema.json"
"""The contract of the gaps file the plan step hands the decomposer's correction."""
UNCITED_STAGE: Final = "uncited-items"
CORRECTIONS: Final = 2
"""How many corrections of a plan's gaps run before a gap that remains fails the repository's Tasks."""
UNBUILT_STATUSES: Final[frozenset[str]] = frozenset({"open", "in_progress", "blocked", "deferred"})
"""The bead statuses of a Task whose build is not complete; any other status (closed, or the status
a completed build sets) means it is built."""
ACCEPTED_LIMIT: Final = 64
"""How many accepted checks of a Tasks file or a correction one process remembers, the oldest dropped first."""
_ACCEPTED: OrderedDict[str, None] = OrderedDict()
"""The content digests of the Tasks files and corrections the current checks accepted in this process."""
_ACCEPTED_LOCK: Final = threading.Lock()


def _packages(run: StepRun) -> str | None:
    """Read the packages directory a cited cds bundle must sit in.

    Returns:
        The directory the dispatch's design system names, or None.

    """
    return check_type(design_system(run).get(KEYS.DS_PACKAGES_DIR), str | None)


def task_facts(bead: beadgraph.Bead) -> dict[str, JsonValue]:
    """Describe a Task bead that exists to the decomposer.

    Returns:
        Its id, title, elaboration key, status and the items it cites; ``bd show <id>`` prints
        its description.

    """
    raw: str | list[str] = bead.metadata.get(KEY_REQUIREMENT_IDS, [])
    decoded: object = json.loads(raw) if isinstance(raw, str) and raw else raw
    cited: list[JsonValue] = list(
        check_type(decoded, list[str], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS),
    )
    return {
        "id": bead.id,
        "title": bead.title,
        "elabKey": bead.metadata.get(KEY_ELAB_KEY),
        "status": bead.status,
        ARG_REQUIREMENT_IDS: cited,
    }


def story_task_context(
    story: StoryPlan,
    graph: beadgraph.Graph,
    journals: Path,
    existing: list[JsonValue],
) -> dict[str, JsonValue]:
    """State what a Story's Tasks are decomposed from (``task-context.schema.json``).

    The file holds the Tasks that exist, by id and without their descriptions; each stack the
    Story builds in with the entries it builds there, for the decomposer's own ``atw-matrix
    uses``; ``dependsOn`` (``repo_scoping.build_context``): what the Tasks depend on, never
    work; and ``openWork``: the open Tasks of other Epics in those stacks and the upstream stacks,
    as ``atw-matrix work --ids <stacks> --not-epic <epic>`` prints them, answered from the one
    read of the tracker and the matrix this step makes, so the decomposer runs no command per
    stack.

    Args:
        story: The Story.
        graph: The tracker.
        journals: The step journals' folder.
        existing: The Tasks that exist.

    Returns:
        The context.

    """
    built: list[JsonValue] = story.items
    stacks: dict[EntryId, list[EntryId]] = item_stacks(story.matrix, built)
    depended: BuildContext = build_context(story.matrix, built, items_by_story(story.every_build))
    upstream: set[str] = {
        check_type(dependency["stack"], str)
        for dependency in depended["dependsOn"]
        if isinstance(dependency.get("stack"), str)
    }
    candidates: list[JsonValue] = producer_candidates(graph, story.matrix, set(stacks) | upstream, journals)
    asked: list[str] = list(dict.fromkeys([*stacks, *sorted(upstream)]))
    open_work: WorkBatch | None = None
    if asked:
        open_work = work_batch(story.matrix, tasks_of(graph), asked, story.epic)
    return {
        "epic": story.epic,
        "repoPath": story.path,
        "slug": story.slug,
        "stacks": [{"stack": stack, "entries": list(entries)} for stack, entries in stacks.items()],
        "existingTasks": existing,
        "dependsOn": [json_object(dependency) for dependency in depended["dependsOn"]],
        "producerCandidates": candidates,
        **({} if open_work is None else {"openWork": json_object(open_work)}),
    }


def remediation(graph: beadgraph.Graph, repository: str, story: str) -> dict[str, JsonValue]:
    """Tell whether a repository's legacy code needs remediating, from the Tasks that remediate it.

    A repository is remediated by the Task that carries its name under ``remediates_repository``,
    once that Task's build is complete. The Task's bead is the record: it exists once, so the
    repository gets one remediation Task, the first time a Story touches it. The Story's own Tasks
    are not counted, so decomposing the Story again keeps its own remediation Task rather than
    waiting on it.

    Args:
        graph: The tracker, every status included.
        repository: The repository's name.
        story: The Story whose Tasks are decomposed.

    Returns:
        The task context's ``remediation``: needed when no Task carries the repository's name, and
        the Tasks that carry it whose build is not complete.

    """
    marked: list[beadgraph.Bead] = [
        bead
        for bead in graph.beads.values()
        if bead.parent != story and bead.metadata.get(KEY_REMEDIATES_REPOSITORY, "").casefold() == repository.casefold()
    ]
    pending: list[JsonValue] = [bead.id for bead in marked if bead.status in UNBUILT_STATUSES]
    return {
        "repository": repository,
        "needed": not marked,
        "pending": pending,
    }


def _write_context(run: StepRun, held: Repository, story_id: str, existing: list[JsonValue]) -> Path:
    """Write the task context file of one repository's Story, from one read of beads and the matrix.

    The system test repository's Story (handed the tests span, ``system_tests``) holds no legacy
    code to remediate, so its context states no ``remediation``.

    Returns:
        The file.

    """
    every: dict[str, JsonValue] = json_object(
        run.tools.portfolio(TASK_CONTEXT, hierarchy.story_builds, span_files(run.inputs)),
    )
    matrix: Matrix = run.tools.portfolio_read(TASK_CONTEXT, read_matrix, matrix_path(None, os.environ))
    graph: beadgraph.Graph = item_loop.wait(
        run.tools.beads(
            TASK_CONTEXT,
            beadgraph.load,
            beadgraph.bd_port(control_repository()),
        ),
    )
    story: StoryPlan = StoryPlan(str(run.bead), held.path, held.slug, held.frontend, matrix, every)
    stated: dict[str, JsonValue] = run.tools.portfolio(
        TASK_CONTEXT,
        story_task_context,
        story,
        graph,
        run.journal_path.parent,
        existing,
    )
    if not run.inputs.has(ARTIFACT_TESTS_SPAN):
        # shortcut: two Epics elaborating the same repository at once can each add a remediation Task;
        # upgrade when the rewrite's shared elaboration steps write remediation Tasks once per repository.
        stated["remediation"] = remediation(graph, Path(held.path).name, story_id)
    return write_contract(task_context_path(run.context.work, held.slug), stated, TASK_CONTEXT_SCHEMA)


needs_params(TASK_CONTEXT, TASK_WRITE)


@script_step(TASK_CONTEXT)
def context(run: StepRun) -> Completion:
    """Gather what one repository's Tasks are decomposed from, and plan the decomposition.

    The Tasks that exist under the Story and that are started, or that elaboration did not
    write, are handed to the decomposer so it reuses them, with the open Tasks of other Epics that
    name each stack the Story builds in, or an upstream stack, or an entry it holds (``openWork``,
    one read for every stack). The decomposer asks the matrix for the shared capabilities the
    matrix guesses the entries the Tasks build rely on (``atw-matrix uses --ids``). What
    the Story builds is the ``items`` of the repository context. The decomposer writes those
    matrix ids into each Task. Nothing is recorded in the matrix. When another Epic came to own an
    entry the span planned (or stopped owning one) since the span step ran, nothing is decomposed:
    the span runs again (``build_ownership.refuse_ownership_drift``).

    Returns:
        The repository and the task context file as artifacts, with the decomposer's step and
        the plan step planned after this one.

    """
    held: Repository = repository_of(dict(run.params()), TASK_CONTEXT)
    enter_phase(run.context, run.agents.emit, TASK_DECOMPOSITION_PHASE, TASK_CONTEXT, held.path)
    refuse_ownership_drift(run, TASK_CONTEXT)
    story: str = check_type(json_object(run.inputs.value(STORY))["id"], str)
    control: Path = control_repository()

    def read() -> list[dict[str, JsonValue]]:
        return item_loop.wait(
            run.tools.beads(
                TASK_CONTEXT,
                beadgraph.children,
                beadgraph.bd_port(control),
                story,
                "task",
            ),
        )

    records: list[dict[str, JsonValue]] = run.tools.operation(TASK_CONTEXT, read) if story else []
    existing: list[JsonValue] = [
        task_facts(bead)
        for bead in (beadgraph.bead_of(record) for record in records)
        if beadwrite.task_started(bead) or not str(bead.metadata.get(KEY_ELAB_KEY, "")).startswith("task:")
    ]
    facts: Path = _write_context(run, held, story, existing)
    name: str = Path(held.path).name
    upstream: list[str] = list(run.step.get("inputs", []))
    decompose: StepPlan = {
        "ref": "decompose",
        "description": f"Decompose the Story of {name} into Tasks",
        "purpose": "Every thing the Story builds is cited by a sized Task",
        "agent": DECOMPOSER,
        "inputs": upstream,
    }
    planning: StepPlan = {
        "description": f"Plan the Task beads of {name}",
        "purpose": "The Tasks are in build order, every item is cited and every Task is sized",
        "script": TASK_PLAN,
        "inputs": ["decompose", *upstream],
    }
    return Completion(
        artifacts=(
            value_artifact(REPOSITORY, held.facts()),
            file_artifact(TASK_CONTEXT_FILE, facts),
        ),
        add=(StepGroup((NewStep(decompose, {WORK: WORK_DECOMPOSE}), NewStep(planning, {}))),),
    )


def _listed_tasks(document: dict[str, JsonValue]) -> list[JsonValue]:
    """Read the Tasks of a Tasks or correction file that are objects.

    Returns:
        The objects of its ``tasks`` list; empty when it holds no list.

    """
    listed: JsonValue = document.get("tasks")
    return [task for task in listed if isinstance(task, dict)] if isinstance(listed, list) else []


def duplicate_title_problems(tasks: list[JsonValue]) -> list[str]:
    """Find the Tasks whose title repeats an earlier Task's, ignoring case and spacing.

    Returns:
        One sentence per Task whose title an earlier Task of the list already has.

    """
    seen: dict[str, str] = {}
    problems: list[str] = []
    task: JsonValue
    for task in tasks:
        shaped: dict[str, JsonValue] = json_object(task)
        title: JsonValue = shaped.get("title")
        if not isinstance(title, str):
            continue
        key: str = str(shaped.get("key"))
        same: str = " ".join(title.split()).casefold()
        if same in seen:
            problems.append(
                f"Task {key} repeats the title of Task {seen[same]}: every Task title within a Story is unique",
            )
        else:
            seen[same] = key
    return problems


def task_grouping_check(context_file: Path, schema_file: Path) -> OutputValidator:
    """Build the check of the decomposer's Tasks file: its schema and how its Tasks group what the Story builds.

    Args:
        context_file: The repository context (``spec-context.schema.json``), whose ``items`` are
            what the Story builds.
        schema_file: The Tasks file's schema.

    Returns:
        A check that reads the Tasks file as strict JSON and, in one pass, collects every place
        it violates the schema, every Task whose title repeats another's
        (:func:`duplicate_title_problems`) and every problem ``hierarchy.task_grouping_problems``
        reports for the Tasks that are objects, and raises one ``ValueError`` naming all of them, so the
        session's one correction (``agents.CONTENT_FAILURES``) is handed every problem at once.

    """
    validator = strictschema.validator(strict_json(schema_file), location=schema_file)

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        problems: list[str] = [f"{error.json_path}: {error.message}" for error in validator.iter_errors(document)]
        items: list[JsonValue] = check_type(json_object(strict_json(context_file))["items"], list[JsonValue])
        tasks: list[JsonValue] = _listed_tasks(document)
        problems.extend(duplicate_title_problems(tasks))
        declared: JsonValue = document.get("edges")
        problems.extend(
            hierarchy.task_grouping_problems(items, tasks, declared if isinstance(declared, list) else []),
        )
        if problems:
            raise ValueError("; ".join(problems))
        return document

    return check


def titled_check(schema_file: Path, saved: Path | None = None) -> OutputValidator:
    """Build the check of a Tasks file a correction was merged into, or of a correction.

    Args:
        schema_file: The file's schema.
        saved: For a correction, the Tasks file it adds to, whose titles its new Tasks must not
            repeat; None to check the file's own Tasks alone.

    Returns:
        A check that reads the file as strict JSON and raises one ``ValueError`` naming every
        place it violates the schema and every Task whose title repeats another's, the saved
        Tasks first (:func:`duplicate_title_problems`).

    """
    validator = strictschema.validator(strict_json(schema_file), location=schema_file)

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        problems: list[str] = [f"{error.json_path}: {error.message}" for error in validator.iter_errors(document)]
        earlier: list[JsonValue] = [] if saved is None else _listed_tasks(strict_json(saved))
        problems.extend(duplicate_title_problems([*earlier, *_listed_tasks(document)]))
        if problems:
            raise ValueError("; ".join(problems))
        return document

    return check


def _tasks_check(run: StepRun, *, merged: bool) -> OutputValidator:
    """Choose the check of a Tasks file.

    Returns:
        The decomposer's own check (:func:`task_grouping_check`) for the file as the decomposer
        wrote it; the schema and the unique titles (:func:`titled_check`) for a file a
        correction was merged into, whose corrective Tasks may each cover one thing.

    """
    schema: Path = run.tools.plugin / SCHEMAS / TASKS_SCHEMA
    return titled_check(schema) if merged else task_grouping_check(run.inputs.file(CONTEXT), schema)


def _correction_check(run: StepRun, saved: Path | None = None) -> OutputValidator:
    """Build the check of a correction file: its schema, and titles unique among its Tasks and ``saved``'s.

    Returns:
        The check (:func:`titled_check`).

    """
    return titled_check(run.tools.plugin / SCHEMAS / TASKS_CORRECTION_SCHEMA, saved)


def _writer(run: StepRun, name: str, path: Path) -> StepId:
    """Find the step among a step's inputs that recorded a file.

    Returns:
        The id of the step that holds the file artifact ``name`` at ``path``.

    Raises:
        StepError: No step the step reads from holds that file.

    """
    journal = run.journal()
    named: StepId
    for named in run.step.get("inputs", []):
        source: Step = step_journal.find_step(journal, named)
        recorded: list[str] = [
            held["path"] for held in source["artifacts"] if held["name"] == name and held["kind"] != KIND_VALUE
        ]
        if str(path) in recorded:
            return source["id"]
    raise StepError(
        run.inputs.stage,
        OTHER_CAUSE,
        (f"step {run.step['id']}: no step it reads from recorded the {name!r} file {path}",),
    )


def refuse_stale_tasks(run: StepRun) -> None:
    """Check the Tasks file and the corrections a step reads against their current contracts.

    A Tasks file and a correction passed their check when their writer's step was accepted, so a
    file the check refuses now was written to an earlier contract. A check that accepted the
    same bytes, against the same schemas (with every schema file they reference) and repository
    context, earlier in this process is not run again: the plan step and every Task bead write of
    one decomposition read the same files.

    Raises:
        StaleInputError: The first file in writing order the check refuses, naming its writer
            (the decomposition, or the correction), what the check found and the writer's
            repository container as its scope; the journal runner sets that step and every step
            after it inside the container back to planned.

    """
    corrections: list[Path] = run.inputs.files(TASK_CORRECTION)
    merged: bool = bool(corrections)
    schemas: Path = run.tools.plugin / SCHEMAS
    tasks_inputs: tuple[Path, ...] = (
        *_schema_closure(schemas / TASKS_SCHEMA),
        *(() if merged else (run.inputs.file(CONTEXT),)),
    )
    correction_inputs: tuple[Path, ...] = _schema_closure(schemas / TASKS_CORRECTION_SCHEMA)
    checks: list[tuple[str, Path, Callable[[], OutputValidator], tuple[Path, ...]]] = [
        (TASKS_FILE, run.inputs.file(TASKS_FILE), lambda: _tasks_check(run, merged=merged), tasks_inputs),
        *(
            (TASK_CORRECTION, correction, lambda: _correction_check(run), correction_inputs)
            for correction in corrections
        ),
    ]
    for name, path, build, against in checks:
        accepted: str = _check_digest(f"{name}\0{merged}", (path, *against))
        if _was_accepted(accepted):
            continue
        try:
            build()(path)
        except CONTENT_FAILURES as refused:
            writer: StepId = _writer(run, name, path)
            errors: Path = path.with_name(path.name + ".errors.json")
            write_json(errors, {"output": str(path), "errors": [str(refused)]})
            raise StaleInputError(
                run.inputs.stage,
                writer,
                (f"{path}: {refused}",),
                stale=path,
                errors=errors,
                check=build(),
            ) from None
        _accept(accepted)


def _external_references(node: JsonValue) -> list[str]:
    """List the ``$ref`` strings of a schema node that name another file.

    Returns:
        The file part of each reference that has one, in document order.

    """
    if isinstance(node, list):
        return [found for element in node for found in _external_references(element)]
    if not isinstance(node, dict):
        return []
    reference: JsonValue = node.get("$ref")
    own: list[str] = (
        [reference.split("#", 1)[0]] if isinstance(reference, str) and not reference.startswith("#") else []
    )
    return [*own, *(found for key, item in node.items() if key != "$ref" for found in _external_references(item))]


def _schema_closure(schema: Path) -> tuple[Path, ...]:
    """List a schema file and every schema file it reaches through a ``$ref`` to another file.

    Returns:
        ``schema`` first, then each referenced file once, resolved against the file that names it;
        a file that cannot be read as JSON is listed without following it, so its check runs.

    """
    found: dict[Path, None] = {schema.resolve(): None}
    pending: list[Path] = [schema.resolve()]
    while pending:
        current: Path = pending.pop()
        try:
            document: JsonValue = json.loads(current.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        named: list[Path] = [(current.parent / part).resolve() for part in _external_references(document)]
        fresh: list[Path] = [path for path in dict.fromkeys(named) if path not in found]
        found.update(dict.fromkeys(fresh))
        pending.extend(fresh)
    return tuple(found)


def _check_digest(check: str, paths: tuple[Path, ...]) -> str:
    """Fingerprint one check of a file: which check, and the bytes of the file and of what it is checked against.

    Returns:
        The SHA-256 digest; a file that cannot be read contributes a missing marker, so its
        check runs and reports it.

    """
    digest = hashlib.sha256(check.encode())
    for path in paths:
        try:
            body: bytes = path.read_bytes()
        except OSError:
            body = b"\0missing"
        digest.update(f"\0{path}\0{len(body)}\0".encode())
        digest.update(body)
    return digest.hexdigest()


def _was_accepted(digest: str) -> bool:
    """Report whether the current check already accepted this exact content in this process.

    Returns:
        True when the digest is remembered.

    """
    with _ACCEPTED_LOCK:
        if digest not in _ACCEPTED:
            return False
        _ACCEPTED.move_to_end(digest)
        return True


def _accept(digest: str) -> None:
    """Remember content the current check accepted, keeping at most ``ACCEPTED_LIMIT`` digests."""
    with _ACCEPTED_LOCK:
        _ACCEPTED[digest] = None
        while len(_ACCEPTED) > ACCEPTED_LIMIT:
            _ACCEPTED.popitem(last=False)


def _stale_problems(run: StepRun, output: Path, check: OutputValidator) -> list[tuple[str, Path]]:
    """Hand a decomposer step set back to planned what the current check finds in its earlier output.

    A step that failed is handed its failure by the journal runner; this covers a step a stale
    file set back to planned, whose earlier output is still on disk.

    Returns:
        The labelled file of the problems, beside the output; empty when the step holds a
        failure, there is no earlier output, or the check accepts it.

    """
    if "failure" in run.step or not output.is_file():
        return []
    try:
        check(output)
    except CONTENT_FAILURES as refused:
        problems: Path = output.with_name(output.name + ".stale.json")
        write_json(problems, {"output": str(output), "problems": str(refused)})
        return [(STALE_LABEL, problems)]
    return []


@agent_step(DECOMPOSER)
def decomposer(run: StepRun) -> AgentLaunch:
    """Build the session of a step the decomposer performs: the decomposition, or its correction.

    The correction continues the session of the decomposition, when the journal holds it.

    Returns:
        The launch: the Tasks file, or the correction file, as output, checked against its schema.

    """
    held: Repository = repository(run.inputs)
    correcting: bool = run.params().get(WORK) == WORK_GAPS
    enter_phase(
        run.context,
        run.agents.emit,
        TASK_DECOMPOSITION_PHASE,
        UNCITED_STAGE if correcting else WORK_DECOMPOSE,
        held.path,
    )
    labels: tuple[str, ...] = (SPEC, DATA_MODEL, CRITERIA, STORY_DOCUMENT)
    scope: hierarchy.SpanFiles = span_files(run.inputs)
    files: list[tuple[str, Path]] = [
        *((label, run.inputs.file(label)) for label in labels),
        (ARTIFACT_SPAN, scope.span),
        (ARTIFACT_ELEMENTS, scope.elements),
    ]
    sources: Path | None = run.inputs.optional_file(UI_SOURCES)
    if sources is not None:
        files.append((UI_SOURCES, sources))
    files.extend((label, run.inputs.file(label)) for label in (ARTIFACT_TRD, CONTEXT))
    pack: Path | None = run.inputs.optional_file(SPEC_PACK)
    if pack is not None:
        files.append((SPEC_PACK, pack))
    files.append((TASK_CONTEXT_FILE, run.inputs.file(TASK_CONTEXT_FILE)))
    if correcting:
        files.extend((label, run.inputs.file(label)) for label in (TASKS_FILE, TASK_GAPS))
    earlier: Step | None = run.earlier_sibling(DECOMPOSER) if correcting else None
    name: str = TASK_CORRECTION if correcting else TASKS_FILE
    turn: int = len(run.inputs.files(TASK_CORRECTION)) + 1
    output: Path = (
        run.context.work / f"tasks-{held.slug}.correction-{turn}.json"
        if correcting
        else tasks_path(run.context.work, held.slug)
    )
    check: OutputValidator = _correction_check(run) if correcting else _tasks_check(run, merged=False)
    files.extend(_stale_problems(run, output, check))

    def accept(_accepted: StepRun, output: Path) -> Completion:
        return Completion(artifacts=(file_artifact(name, output),))

    return AgentLaunch(
        output=output,
        validate=_correction_check(run, run.inputs.file(TASKS_FILE)) if correcting else check,
        outcome=(
            "Task and size corrections for the recorded coverage gaps."
            if correcting
            else "Build activities, dependencies and sizes for what this repository's Story builds."
        ),
        accept=accept,
        add_dirs=(run.context.work, Path(held.path)),
        files=tuple(files),
        corrective=not correcting,
        resume_from=None if earlier is None or "session" not in earlier else earlier["id"],
        hand_inputs=False,
    )


def _correction_steps(run: StepRun, name: str) -> StepGroup:
    """Plan the correction of a plan's gaps and the plan step that follows it.

    Returns:
        The decomposer's correction step and a second plan step, after the plan step.

    """
    handed: list[str] = [*run.step.get("inputs", []), run.step["id"]]
    correct: StepPlan = {
        "ref": "correction",
        "description": f"Correct what {name} builds that no Task cites, and the unsized Tasks",
        "purpose": "Every thing the Story builds is cited by a sized Task",
        "agent": DECOMPOSER,
        "inputs": handed,
    }
    again: StepPlan = {
        "description": f"Plan the Task beads of {name} with the correction",
        "purpose": "The Tasks are in build order, every item is cited and every Task is sized",
        "script": TASK_PLAN,
        "inputs": [*handed, "correction"],
    }
    return StepGroup((NewStep(correct, {WORK: WORK_GAPS}), NewStep(again, {})))


def _write_steps(run: StepRun, name: str) -> StepGroup:
    """Plan the Task bead write, the retiring step, the Story's edges and the written record.

    Returns:
        The steps in build order, after the plan step.

    """
    handed: list[str] = list(run.step.get("inputs", []))
    write: StepPlan = {
        "ref": "tasks",
        "description": f"Write the Task beads of {name}",
        "purpose": "The Story has each of its Tasks as a bead",
        "script": TASKS_WRITE,
        "inputs": handed,
    }
    retire: StepPlan = {
        "ref": "retire",
        "description": f"Retire the Task beads of {name} the plan no longer names",
        "purpose": "The Story's unstarted Task beads are the plan's, and no edge points at a deleted one",
        "script": TASK_RETIRE,
        "inputs": [*handed, "tasks"],
    }
    edges: StepPlan = {
        "ref": "edges",
        "description": f"Set the edges between the Tasks of {name}",
        "purpose": "A Task that needs another Task of its Story built first is blocked by it",
        "script": STORY_TASK_EDGES,
        "inputs": [*handed, "tasks", "retire"],
    }
    record: StepPlan = {
        "description": f"Record the Tasks written for {name}",
        "purpose": "The run can report the Story's Tasks",
        "script": TASK_RECORD,
        "inputs": [*handed, "tasks", "retire", "edges"],
    }
    return StepGroup((NewStep(write, {}), NewStep(retire, {}), NewStep(edges, {}), NewStep(record, {})))


def _gap_detail(planned: TaskPlan, name: str) -> str:
    """Name the gaps a plan still has after its last correction.

    Returns:
        What no Task cites, the unsized Tasks, or that the plan has no Task.

    """
    gaps: list[str] = []
    if not planned["tasks"]:
        gaps.append("the plan has no Task")
    if planned["uncited"]:
        gaps.append(f"no Task cites {', '.join(planned['uncited'])}")
    if planned["unsized"]:
        gaps.append(f"unsized Tasks {', '.join(planned['unsized'])}")
    if planned["remediationMissing"]:
        gaps.append("no Task remediates the repository's legacy code")
    return f"{name} after {CORRECTIONS} corrections: {'; '.join(gaps)}"


def _carry_gaps(run: StepRun, planned: TaskPlan, name: str, tasks: Path) -> str:
    """Record the gaps a plan still has after its last correction as a finding for the Epic.

    Returns:
        The gaps, as :func:`_gap_detail` names them.

    """
    detail: str = _gap_detail(planned, name)
    item_loop.wait(
        record_for_run(run, str(run.bead), kind="task-decomposition-carried", detail=detail, evidence=(str(tasks),)),
    )
    return detail


def _empty_with_work(run: StepRun, files: hierarchy.StoryFiles, planned: TaskPlan) -> bool:
    """Report whether a plan holds no Task while its Story has work (``hierarchy.work_items``).

    Returns:
        True when the plan is empty and the Story has an item that is neither verified nor used
        as another Epic's Task builds it (the Story document's ``usedAsBuilt``).

    """
    return not planned["tasks"] and bool(run.tools.portfolio_read(TASK_PLAN, hierarchy.work_items, files))


def _plan_gaps(run: StepRun, files: hierarchy.StoryFiles, planned: TaskPlan) -> dict[str, JsonValue] | None:
    """Collect what a plan leaves for the decomposer's correction to fill.

    Returns:
        The gaps file's content (``task-gaps.schema.json``); None when the plan has no gap.

    """
    found: dict[str, JsonValue] = {
        "uncited": list(planned["uncited"]),
        "unsized": list(planned["unsized"]),
        "empty": _empty_with_work(run, files, planned),
        "remediation": planned["remediationMissing"],
    }
    return found if any(found.values()) else None


@script_step(TASK_PLAN)
def plan(run: StepRun) -> Completion:
    """Read the Tasks the decomposer wrote and plan what they call for.

    The Tasks file and the corrections are checked against their current contracts first
    (:func:`refuse_stale_tasks`); a correction the step is handed is then merged into the Tasks
    file.

    A plan with no Task is a gap only while the Story has work: a Story whose every item is
    verified, or built by another Epic's Task and recorded by the spec as used as built (the Story
    document's ``usedAsBuilt``, ``hierarchy.work_items``), needs no Task.

    A repository whose legacy code needs remediating (the task context's ``remediation``) with no
    Task that remediates it is a gap too (``hierarchy.remediation_missing``).

    Returns:
        For a plan with an uncited item, an unsized Task, no Task or no remediation Task, while fewer than
        ``CORRECTIONS`` corrections have run: the gaps file (``task-gaps.schema.json``), with
        a correction and another plan step planned. Otherwise the plan's record, with one step
        per Task bead write, the retiring step and the written record planned. A gap still open
        after the last correction is recorded as a ``task-decomposition-carried`` finding for the
        Epic and joins the plan's warnings, and the Tasks the plan holds are written.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, TASK_DECOMPOSITION_PHASE, TASK_PLAN, held.path)
    refuse_stale_tasks(run)
    files: hierarchy.StoryFiles = story_files(run.inputs)
    correction: Path | None = run.inputs.optional_file(TASK_CORRECTION)
    merged: dict[str, JsonValue] = {}
    if correction is not None:
        merged = json_object(
            run.tools.portfolio(TASK_PLAN, beadwrite.add_corrective_tasks, files, correction=correction),
        )
    planned: TaskPlan = run.tools.portfolio(
        TASK_PLAN,
        beadwrite.plan_story_tasks,
        files,
        root=project_root(),
        packages_dir=_packages(run),
    )
    uncited: list[JsonValue] = list(planned["uncited"])
    unsized: list[JsonValue] = list(planned["unsized"])
    name: str = Path(held.path).name
    carried: list[JsonValue] = []
    found: dict[str, JsonValue] | None = _plan_gaps(run, files, planned)
    if found is not None and len(run.inputs.files(TASK_CORRECTION)) >= CORRECTIONS:
        carried.append(_carry_gaps(run, planned, name, files.tasks_file))
    elif found is not None:
        return Completion(
            artifacts=(
                file_artifact(
                    TASK_GAPS,
                    write_contract(run.context.work / f"tasks-{held.slug}.gaps.json", found, TASK_GAPS_SCHEMA),
                ),
                value_artifact(GAPS_BEFORE, {"uncited": uncited, "unsized": unsized}),
            ),
            add=(_correction_steps(run, name),),
        )
    coverage: dict[str, JsonValue] = {}
    if correction is not None:
        before: dict[str, JsonValue] = json_object(run.inputs.values(GAPS_BEFORE)[0])
        coverage = {
            "uncitedBefore": before["uncited"],
            "uncitedAfter": uncited,
            "unsizedBefore": before["unsized"],
            "unsizedAfter": unsized,
            **merged,
        }
    warnings: list[JsonValue] = [*planned["warnings"], *carried]
    keys: list[JsonValue] = [task["key"] for task in planned["tasks"]]
    record: dict[str, JsonValue] = {"tasks": keys, "warnings": warnings, "coverage": coverage}
    return Completion(
        artifacts=(value_artifact(TASK_PLAN_RECORD, record),),
        add=(_write_steps(run, name),),
    )


def _task_journal_step(run: StepRun, name: str, task: dict[str, JsonValue]) -> StepPlan:
    """Describe the step that wrote one Task bead as the first step of the Task's journal.

    Returns:
        The step plan: the one-Task step itself, or the Task's part of the Story's Task bead write.

    """
    if run.step.get("script") == TASK_WRITE:
        return creating(run)
    return {
        "description": f"Write the Task bead {task['key']} of {name}: {task['title']}",
        "purpose": "The Story has this Task as a bead",
        "script": TASKS_WRITE,
    }


def _write_tasks(run: StepRun, stage: str, keys: list[str] | None) -> Completion:
    """Write the chosen Task beads of a Story, every one when ``keys`` is None, and create their journals.

    Each Task is found by its elaboration key under the Story, so a second run of the step
    refreshes the Tasks it wrote and creates no other. The Tasks file is checked against its
    current contract first (:func:`refuse_stale_tasks`). The Task beads are written after one fresh
    read of beads finds that no other Epic came to own an entry the span planned for this Epic;
    otherwise nothing is written and the span runs again (``build_ownership.refuse_ownership_drift``).
    The Tasks the Story lacks are created through ``create_bead`` (``beadwrite.write_story_tasks``),
    the Story bead first when it does not exist yet; the step that creates the Story creates its
    journal. With no Task to write, no Story is created.

    Returns:
        One value ``task`` per Task, as the dispatch reports it, the Story the Tasks are under
        (value ``written story``, its id empty when there is none), and the write's warnings.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, TASK_DECOMPOSITION_PHASE, stage, held.path)
    refuse_stale_tasks(run)
    files: hierarchy.StoryFiles = story_files(run.inputs)
    control: Path = control_repository()

    def attempt() -> dict[str, JsonValue]:
        writer: beadgraph.Writer = beadgraph.Writer(beadgraph.bd_port(control))
        refuse_ownership_drift(run, stage)
        return json_object(
            item_loop.wait(
                run.tools.beads(
                    stage,
                    beadwrite.write_story_tasks,
                    writer,
                    run.bead,
                    files,
                    root=project_root(),
                    keys=keys,
                    packages_dir=_packages(run),
                ),
            ),
        )

    written: dict[str, JsonValue] = run.tools.operation(stage, attempt)
    tasks: list[dict[str, JsonValue]] = objects(written["tasks"])
    name: str = Path(held.path).name
    story_id: str = check_type(written["story"], str)
    if written.get("storyCreated") is True:
        create_child_journal(
            run.journal_path.parent,
            BeadId(story_id),
            BEAD_TYPE_STORY,
            [creating(run)],
            handed_on(run.inputs),
        )
    for task in tasks:
        create_child_journal(
            run.journal_path.parent,
            BeadId(check_type(task["id"], str)),
            BEAD_TYPE_TASK,
            [_task_journal_step(run, name, task)],
            [*handed_on(run.inputs, TASKS_FILE), value_artifact(TASK_KEY, task["key"])],
        )
    return Completion(
        artifacts=(
            *(value_artifact(TASK, task) for task in tasks),
            value_artifact(WRITTEN_STORY, {"id": story_id}),
            value_artifact(TASK_WARNINGS, written["warnings"]),
        ),
    )


@script_step(TASKS_WRITE)
def write_tasks(run: StepRun) -> Completion:
    """Write every Task bead of a Story at once and create each Task's journal (:func:`_write_tasks`).

    Returns:
        One value ``task`` per Task, and the write's warnings.

    """
    return _write_tasks(run, TASKS_WRITE, None)


@script_step(TASK_WRITE)
def write_task(run: StepRun) -> Completion:
    """Write the one Task bead of a step a journal planned per Task, and create its journal (:func:`_write_tasks`).

    Returns:
        The value ``task``, and the write's warnings.

    """
    return _write_tasks(run, TASK_WRITE, [check_type(run.params().get("key"), str)])


@script_step(TASK_RETIRE)
async def retire(run: StepRun) -> Completion:
    """Delete the Story's unstarted Task beads the plan no longer names, moving edges onto their replacements.

    Returns:
        What was deleted and which edges moved.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, TASK_DECOMPOSITION_PHASE, TASK_RETIRE, held.path)
    refuse_stale_tasks(run)
    files: hierarchy.StoryFiles = story_files(run.inputs)
    control: Path = control_repository()

    writers: list[beadgraph.Writer] = []

    async def attempt() -> dict[str, JsonValue]:
        graph: beadgraph.Graph = await run.tools.beads(TASK_RETIRE, beadgraph.load, beadgraph.bd_port(control))
        writer: beadgraph.Writer = beadgraph.Writer(beadgraph.bd_port(control), skip_cycles=True)
        writers.append(writer)
        return json_object(
            await run.tools.beads(
                TASK_RETIRE,
                beadwrite.retire_superseded_tasks,
                graph,
                writer,
                run.bead,
                files,
                root=project_root(),
                packages_dir=_packages(run),
            ),
        )

    retired: dict[str, JsonValue] = await run.tools.retried(TASK_RETIRE, attempt)
    await record_skipped_cycles(run, writers[-1].skipped_cycles)
    return Completion(artifacts=(value_artifact(RETIRED, retired), value_artifact(TASK_WARNINGS, retired["warnings"])))


@script_step(STORY_TASK_EDGES)
async def story_task_edges(run: StepRun) -> Completion:
    """Set the edges of the Story's Tasks at once, every Task bead of the Story being written.

    Returns:
        The counts of the edges, and the write's warnings.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, TASK_DECOMPOSITION_PHASE, STORY_TASK_EDGES, held.path)
    refuse_stale_tasks(run)
    files: hierarchy.StoryFiles = story_files(run.inputs)
    control: Path = control_repository()

    writers: list[beadgraph.Writer] = []

    async def attempt() -> dict[str, JsonValue]:
        writer: beadgraph.Writer = beadgraph.Writer(beadgraph.bd_port(control), skip_cycles=True)
        writers.append(writer)
        return json_object(
            await run.tools.beads(
                STORY_TASK_EDGES,
                beadwrite.write_story_task_edges,
                writer,
                run.bead,
                files,
                root=project_root(),
                packages_dir=_packages(run),
            ),
        )

    written: dict[str, JsonValue] = await run.tools.retried(STORY_TASK_EDGES, attempt)
    await record_skipped_cycles(run, writers[-1].skipped_cycles)
    return Completion(
        artifacts=(
            value_artifact(TASK_EDGE_COUNTS, written["edges"]),
            value_artifact(TASK_WARNINGS, written["warnings"]),
        ),
    )


@script_step(TASK_RECORD)
def record(run: StepRun) -> Completion:
    """Record what was written for one repository's Tasks, from the steps that wrote them.

    Returns:
        The written record's file and the repository's result as the done rule and the dispatch
        result read it.

    """
    held: Repository = repository(run.inputs)
    story: dict[str, JsonValue] = json_object(run.inputs.value(STORY))
    written_ids: list[str] = [
        check_type(json_object(value).get("id", ""), str) for value in run.inputs.values(WRITTEN_STORY)
    ]
    story_id: JsonValue = next((written for written in written_ids if written), story["id"])
    planned: dict[str, JsonValue] = json_object(run.inputs.value(TASK_PLAN_RECORD))
    tasks: list[dict[str, JsonValue]] = objects(run.inputs.values(TASK))
    counts: list[dict[str, JsonValue]] = objects(run.inputs.values(TASK_EDGE_COUNTS))
    warnings: list[JsonValue] = [
        *strings(planned["warnings"]),
        *(warning for held_warnings in run.inputs.values(TASK_WARNINGS) for warning in strings(held_warnings)),
    ]
    warnings = list(dict.fromkeys(warnings))
    edges: dict[str, JsonValue] = {
        name: sum(check_type(count[name], int) for count in counts) for name in ("added", "removed", "standing")
    }
    summary: dict[str, JsonValue] = {
        action: sum(task["action"] == action for task in tasks)
        for action in ("created", "updated", "unchanged", "unchanged-started")
    }
    rows: list[JsonValue] = list(tasks)
    result: dict[str, JsonValue] = {
        "ok": True,
        "repoPath": held.path,
        "story": {"id": story_id, "elabKey": story["elabKey"]},
        "tasks": rows,
        "edges": edges,
        "coverage": planned["coverage"],
        "warnings": warnings,
        "summary": summary,
    }
    path: Path = run.context.work / f"tasks-{held.slug}.written.json"
    write_json(path, result)
    return Completion(artifacts=(file_artifact(TASKS_WRITTEN, path), value_artifact(TASKS_RESULT, result)))
