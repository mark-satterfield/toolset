"""``correction.tasks``: prepare exactly the Tasks that a correction's missing work needs.

The decomposer returns only new Tasks, for the open Story the work goes in. They are added to a
copy of the Story's Tasks file, so every saved Task, edge and score stays as it is. Work that is
already built and only needs publishing gets one release Task. Nothing is written outside the
correction's folder: ``correction_work`` writes the Tasks.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict

import beadwrite
import hierarchy
import strictschema
from bead_metadata import KEY_ELAB_KEY, KEY_RELEASES_PACKAGE
from jsonschema import ValidationError
from regression import criteria_ids
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import (
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
)
from orchestrator.core.models import StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_loops import LOOPS_PARAM, resplitter
from orchestrator.flows.correction_new_story import complete_story
from orchestrator.flows.correction_replaced import needs_no_work
from orchestrator.flows.correction_resolve import SCOPE, Plan, finished_code, plan_steps, required_stage, task_key
from orchestrator.flows.correction_review import text_name
from orchestrator.flows.correction_rows import taken_keys
from orchestrator.flows.correction_specification import choose_story
from orchestrator.flows.correction_state import (
    DECISION,
    PROBLEM,
    SPECIFICATION,
    TASKS,
    problem_file,
    read_facts,
    record_file,
    work_folder,
)
from orchestrator.flows.correction_story import STORY, StoryChoice
from orchestrator.flows.correction_writes import digest
from orchestrator.flows.elaboration_files import CONTEXT, CRITERIA, DECOMPOSER, TASKS_FILE, project_root
from orchestrator.flows.story_files import writer_files
from orchestrator.flows.task_decomposition import duplicate_title_problems

if TYPE_CHECKING:
    import beadgraph

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import OutputValidator

TASKS_SCHEMA: Final[Path] = (
    Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas" / "correction-tasks.schema.json"
)
WORK: Final = "prepared Tasks"
"""The file artifact that holds the prepared work; ``correction.apply`` reads it."""
MISSING: Final = "missing work"
"""The label of the file that says what the decomposer adds."""

type Row = dict[str, JsonValue]


class Missing(TypedDict):
    """What the decomposer adds, and where.

    ``release`` is ``none`` when the added Tasks release nothing, ``add`` when one of them
    releases the package, and ``only`` when the finished ``code`` needs nothing but its release.
    ``releaseTask`` and ``releaseKey`` name the Story's release Task that has not started; it
    comes to depend on each added Task. ``earlierReleases`` are the keys of its other release
    Tasks, which the added release Task follows. ``takenKeys`` are the keys that corrections gave
    to the Story's Tasks; one that has not finished is not in its Tasks file yet.
    """

    source: dict[str, JsonValue]
    entries: list[str]
    release: Literal["none", "add", "only"]
    package: str | None
    code: list[str]
    releaseTask: str | None
    releaseKey: str | None
    earlierReleases: list[str]
    takenKeys: list[str]


class Added(TypedDict):
    """The Tasks, edges and scores that are added."""

    tasks: list[Row]
    edges: list[Row]
    scores: list[Row]


class Prepared(TypedDict):
    """The prepared work: the added Tasks' keys, and the Story's Tasks file before and after it."""

    missing: Missing
    keys: list[str]
    before: str
    tasks: str


def _rows(document: Row, name: str) -> list[Row]:
    return check_type(document.get(name) or [], list[Row])


def _release(run: StepRun, missing: Missing, facts: Facts, *, published: bool) -> Missing:
    """Settle which Task releases the Story's package.

    Returns:
        The missing work, with its release.

    Raises:
        StepError: Finished code must be released and the Taskfile of its repository's integration
            branch declares no ``publish`` task, or the Story's release Task is not in its Tasks file.

    """
    source: dict[str, JsonValue] = missing["source"]
    package: str | None = hierarchy.released_package(facts.matrix, Path(str(source["repoPath"])))
    if package is None and (published or missing["code"]):
        reason: str = "the Taskfile of its integration branch declares no `publish` task"
        raise StepError(TASKS, OTHER_CAUSE, (f"{source['repoPath']} publishes no package: {reason}",))
    if package is None:
        return missing
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    planned: list[hierarchy.Task] = run.tools.portfolio(
        TASKS,
        beadwrite.plan_tasks,
        writer_files(source, Path(files[TASKS_FILE])),
        project_root(),
    )
    keys: dict[str | None, str] = {task.elab_key: task.key for task in planned}
    releases: list[beadgraph.Bead] = [
        bead
        for bead in facts.graph.beads.values()
        if source["story"] and bead.parent == source["story"] and bead.metadata.get(KEY_RELEASES_PACKAGE)
    ]
    waiting: list[beadgraph.Bead] = [bead for bead in releases if not beadwrite.task_started(bead)]
    if waiting:
        held: beadgraph.Bead = min(waiting, key=lambda bead: bead.id)
        key: str | None = keys.get(held.metadata.get(KEY_ELAB_KEY))
        if key is None:
            raise StepError(TASKS, OTHER_CAUSE, (f"the release Task {held.id} is not in {files[TASKS_FILE]}",))
        return {**missing, "package": package, "releaseTask": held.id, "releaseKey": key}
    named: list[str | None] = [keys.get(bead.metadata.get(KEY_ELAB_KEY)) for bead in releases]
    earlier: set[str] = {*(key for key in named if key), *(task.key for task in planned if task.releases_package)}
    return {
        **missing,
        "release": "only" if missing["code"] else "add",
        "package": package,
        "earlierReleases": sorted(earlier),
    }


def _states_work(source: dict[str, JsonValue], run: StepRun) -> bool:
    """Tell whether a Story's own criteria hold every criterion the scope cites for the work.

    Returns:
        True when they do.

    """
    scope: Row = strict_json(Path(check_type(run.params()["scope"], str)))
    cited: set[str] = {str(row["criterion"]) for row in _rows(scope, "specificationCriteria")}
    criteria: Path = Path(check_type(source["files"], dict[str, str])[CRITERIA])
    return cited <= set(criteria_ids(criteria.read_text(encoding="utf-8")))


def _additions(saved: Row, candidate: Row) -> Added | None:
    """Take what a whole Tasks file adds to the saved one.

    Returns:
        What it adds; None when it adds no Task, or changes a saved Task or score.

    """
    kept: bool = all(row in _rows(candidate, name) for name in ("tasks", "scores") for row in _rows(saved, name))
    old: set[JsonValue] = {str(row["key"]) for row in _rows(saved, "tasks")}
    tasks: list[Row] = [row for row in _rows(candidate, "tasks") if str(row["key"]) not in old]
    if not kept or not tasks:
        return None
    new: set[str] = {str(row["key"]) for row in tasks}
    return {
        "tasks": tasks,
        "edges": [row for row in _rows(candidate, "edges") if str(row["to"]) in new],
        "scores": [row for row in _rows(candidate, "scores") if str(row["key"]) in new],
    }


def _merged(missing: Missing, saved: Row, added: Added, record: str) -> Row:
    """Add the Tasks to a copy of a Story's Tasks file.

    Returns:
        The file: what was saved, then each new Task with a key of its own, the new edges and
        scores, and the edges that keep one release Task after every other Task of the Story.

    """
    slug: str = str(missing["source"]["slug"])
    keys: list[str] = [str(row["key"]) for row in added["tasks"]]
    tasks: list[Row] = [{**row, "reuses": task_key(slug, record, str(row["key"]))} for row in added["tasks"]]
    releasing: list[str] = [str(row["key"]) for row in added["tasks"] if row.get("releasesPackage")]
    after: list[Row] = [{"from": key, "to": missing["releaseKey"]} for key in keys if missing["releaseKey"]]
    before: list[Row] = [{"from": old, "to": key} for key in releasing for old in missing["earlierReleases"]]
    return json_object({
        **saved,
        "tasks": [*_rows(saved, "tasks"), *tasks],
        "edges": [*_rows(saved, "edges"), *added["edges"], *after, *before],
        "scores": [*_rows(saved, "scores"), *added["scores"]],
    })


def _new_problems(missing: Missing, saved: Row, added: Added) -> list[str]:
    """Check that the added Tasks, edges and scores are new and fit what is saved.

    Returns:
        Each problem; one the saved Tasks already have is not the decomposer's.

    """
    old: list[str] = [str(row["key"]) for row in _rows(saved, "tasks")]
    new: list[str] = [str(row["key"]) for row in added["tasks"]]
    known: set[str] = {*old, *new}
    problems: list[str] = [
        f"the Task key {key} is taken" for key in new if key in missing["takenKeys"] or [*old, *new].count(key) > 1
    ]
    problems.extend(
        f"the edge from {row['from']} to {row['to']} does not run to a new Task from one that exists"
        for row in added["edges"]
        if str(row["to"]) not in new or str(row["from"]) not in known
    )
    if sorted(str(row["key"]) for row in added["scores"]) != sorted(new):
        problems.append("give each new Task one score, and no other Task one")
    files: dict[str, str] = check_type(missing["source"]["files"], dict[str, str])
    items: list[JsonValue] = list(_rows(strict_json(Path(files[CONTEXT])), "items"))
    before: list[JsonValue] = list(_rows(saved, "tasks"))
    after: list[JsonValue] = [*before, *added["tasks"]]
    edges: list[JsonValue] = list(_rows(saved, "edges"))
    standing: set[str] = {
        *duplicate_title_problems(before),
        *hierarchy.task_grouping_problems(items, before, edges),
    }
    found: list[str] = [
        *duplicate_title_problems(after),
        *hierarchy.task_grouping_problems(items, after, [*edges, *added["edges"]]),
    ]
    return [*problems, *(row for row in found if row not in standing)]


def _planned_problems(missing: Missing, planned: list[hierarchy.Task], keys: list[str]) -> list[str]:
    """Check what the added Tasks build and release, as their beads will state it.

    Returns:
        Each problem: an unsized Task, a Task that builds nothing the record needs, and a
        release that is missing or not wanted.

    """
    new: list[hierarchy.Task] = [task for task in planned if task.key in keys]
    problems: list[str] = [f"{task.key} has no valid size" for task in new if not task.sizes]
    releasing: list[str] = [task.key for task in new if task.releases_package]
    wanted: int = 0 if missing["release"] == "none" else 1
    if len(releasing) != wanted:
        problems.append(f"the added Tasks must release {wanted} times, on the last of them; now on {releasing}")
    if missing["release"] == "only":
        return problems if len(new) == 1 else [*problems, "add one Task, which releases the finished code"]
    entries: set[str] = set(missing["entries"])
    built: dict[str, set[str]] = {task.key: {*task.builds_entries, *task.adds_to_entries} for task in new}
    building: set[str] = {key for key, names in built.items() if (names & entries if entries else names)}
    idle: list[str] = [key for key in keys if key not in building and key not in releasing]
    output: str = ", ".join(missing["entries"]) or "this Story"
    problems.extend(f"{key} builds nothing of {output}" for key in idle)
    return problems if building else [*problems, f"no added Task builds {output}"]


def _plan(missing: Missing, added: Added, record: str, folder: Path) -> tuple[Prepared, list[hierarchy.Task]]:
    """Write the Story's Tasks file with the added Tasks, and read it as the Task writer does.

    Returns:
        The prepared work, and every Task of the Story.

    """
    source: dict[str, JsonValue] = missing["source"]
    saved: str = check_type(source["files"], dict[str, str])[TASKS_FILE]
    document: Row = strict_json(Path(saved))
    target: Path = folder / "merged.json"
    write_json(target, _merged(missing, document, added, record))
    prepared: Prepared = {
        "missing": missing,
        "keys": [str(row["key"]) for row in added["tasks"]],
        "before": str(digest(Path(saved).read_bytes().decode("utf-8"))),
        "tasks": str(target),
    }
    return prepared, beadwrite.plan_tasks(writer_files(source, target), project_root())


def read_added(path: Path) -> Added:
    """Read added Tasks.

    Args:
        path: A file that its check accepted.

    Returns:
        The added Tasks, edges and scores.

    """
    document: Row = strict_json(path)
    return {
        "tasks": _rows(document, "tasks"),
        "edges": _rows(document, "edges"),
        "scores": _rows(document, "scores"),
    }


def tasks_check(missing: Missing, record: str, folder: Path) -> OutputValidator:
    """Build the check of added Tasks: their contract, then how they fit the Story and the record.

    Args:
        missing: The missing work.
        record: The record's id.
        folder: The folder the check may write the Story's new Tasks file in.

    Returns:
        A check that raises ``ValueError``, or ``jsonschema.ValidationError``; both send the
        session to its one correction.

    """
    saved: Row = strict_json(Path(check_type(missing["source"]["files"], dict[str, str])[TASKS_FILE]))

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        strictschema.validate(document, strict_json(TASKS_SCHEMA), location=TASKS_SCHEMA)
        added: Added = read_added(path)
        problems: list[str] = _new_problems(missing, saved, added)
        if not problems:
            prepared, planned = _plan(missing, added, record, folder)
            problems = _planned_problems(missing, planned, prepared["keys"])
        if problems:
            message: str = "; ".join(problems)
            raise ValueError(message)
        return document

    return check


def _prepare(run: StepRun, missing: Missing, path: Path) -> Completion:
    """Save checked Tasks as the work ``correction.apply`` writes.

    Returns:
        The prepared work.

    """
    prepared, _ = _plan(missing, read_added(path), record_file(run).stem, path.parent)
    target: Path = path.parent / "prepared.json"
    write_json(target, json_object(dict(prepared)))
    return Completion(artifacts=(file_artifact(WORK, target),))


def _carried(run: StepRun, missing: Missing, record: Correction, folder: Path) -> Path | None:
    """Take the Tasks a build had already authored for the record.

    Returns:
        Their file; None when there is none, or it no longer fits the Story or the record.

    """
    held: str | None = record["carried"]["draftTasks"] if record["carried"] else None
    if held is None or not Path(held).is_file():
        return None
    saved: str = check_type(missing["source"]["files"], dict[str, str])[TASKS_FILE]
    added: Added | None = _additions(strict_json(Path(saved)), strict_json(Path(held)))
    if added is None:
        return None
    target: Path = folder / "carried.json"
    write_json(target, json_object({**added, "notes": f"authored by a build: {held}"}))
    try:
        tasks_check(missing, record_file(run).stem, folder)(target)
    except ValueError, ValidationError:
        return None
    return target


def tasks(run: StepRun) -> Completion:
    """Find where the missing Tasks go, and take the ones a build authored or start the decomposer.

    Returns:
        The prepared work, or the decomposer's step. When no open Story states the work yet, the
        steps that write its text, and a new Story's other files, come first. Nothing when the
        design does not need the work.

    """
    if needs_no_work(run):
        return Completion()
    record: Correction = corrections.read(record_file(run))
    plan: Plan = check_type(dict(run.params()), Plan)
    facts: Facts = read_facts(run.tools, TASKS)
    code: list[str] = [task for task in finished_code(record, plan, facts) if task in facts.graph.beads]
    stated: JsonValue = latest(run, STORY)
    choice: StoryChoice = choose_story(run, record, facts) if stated is None else check_type(stated, StoryChoice)
    source: dict[str, JsonValue] | None = choice["source"]
    if source is None or (stated is None and not code and not _states_work(source, run)):
        return plan_steps(plan, [SPECIFICATION, TASKS])
    if not source["story"]:
        complete_story(run, source, facts)
    empty: Missing = {
        "source": source,
        "entries": choice["entries"],
        "release": "none",
        "package": None,
        "code": code,
        "releaseTask": None,
        "releaseKey": None,
        "earlierReleases": [],
        "takenKeys": sorted(taken_keys(facts, str(source["story"])).values()),
    }
    missing: Missing = _release(run, empty, facts, published=required_stage(record, facts) == "published")
    folder: Path = work_folder(run) / "tasks"
    ready: Path | None = _carried(run, missing, record, folder)
    if ready is not None:
        return _prepare(run, missing, ready)
    write_json(folder / "missing.json", json_object(dict(missing)))
    step: NewStep = NewStep(
        {
            "description": "Write the Tasks of the missing work",
            "purpose": "Only Tasks that do not exist yet are added",
            "agent": DECOMPOSER,
            "inputs": [],
        },
        {"missing": str(folder / "missing.json")},
    )
    return Completion(add=(StepGroup((step,)),))


def decomposer(run: StepRun) -> AgentLaunch:
    """Build the session that writes only the missing Tasks.

    Returns:
        The launch: the new Tasks as output, checked against the Story and the record; for a step
        planned with dependency loops, the re-split of the work of the Tasks on them.

    """
    if LOOPS_PARAM in run.params():
        return resplitter(run)
    path: Path = Path(check_type(run.params()["missing"], str))
    missing: Missing = check_type(strict_json(path), Missing)
    record: Correction = corrections.read(record_file(run))
    check: OutputValidator = tasks_check(missing, record["id"], path.parent)
    source: dict[str, str] = check_type(missing["source"]["files"], dict[str, str])
    held: dict[str, JsonValue] = {
        name: latest(run, name) for name in (SCOPE, DECISION, text_name("design"), text_name("specification"))
    }

    def accept(accepted: StepRun, output: Path) -> Completion:
        return _prepare(accepted, missing, output)

    return AgentLaunch(
        output=path.parent / "new-tasks.json",
        validate=check,
        outcome="Only the Tasks that the missing work needs.",
        accept=accept,
        request="Write only the missing Tasks of this correction, as your assignment for missing work says",
        add_dirs=(Path(str(missing["source"]["repoPath"])),),
        files=(
            (PROBLEM, problem_file(run, record)),
            (MISSING, path),
            *((name, Path(file)) for name, file in source.items()),
            *((name, Path(file)) for name, file in held.items() if isinstance(file, str)),
        ),
    )


def attach(registry: Registry) -> None:
    """Register the Tasks step and the decomposer's session.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(TASKS)(tasks)
    registry.agent_step(DECOMPOSER)(decomposer)
