"""``correction.resolve``: decide, from what exists now, what one correction record still needs.

There are five plans. ``edge``: Tasks already provide the output, so only the dependencies are
missing. ``resplit``: they are missing, and one would close a cycle, so the work of the Tasks on
the loop is split again first (``correction_loops``). ``text``: one wrong text is corrected with
its copies. ``specified``: a specification already states the missing work. ``unspecified``: none
does. A repository whose creation is unfinished needs no plan: its creation is attempted at once.
A matrix problem of an Epic's architecture needs no plan either: one session of the solutions
architect corrects it (``correction_architecture``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict

import strictschema
from bead_metadata import KEY_ADDS_TO_ENTRIES, KEY_BUILDS_ENTRIES, KEY_ELAB_KEY, KEY_RELEASES_PACKAGE
from driver_surface_types import ARCH_PATH_ENV
from matrixsync import vault_root
from regression import criteria_ids
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import (
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
    value_artifact,
)
from orchestrator.core.models import StepError
from orchestrator.core.tools import env_path
from orchestrator.flows import correction_architecture, producers, repository_creation
from orchestrator.flows.correction_copies import still_wrong
from orchestrator.flows.correction_loops import LOOPS, LOOPS_PARAM, Loop, find_loops, loop_mapper, loops_step
from orchestrator.flows.correction_state import (
    APPLY,
    DESIGN,
    PLAN,
    PROBLEM,
    RESOLVE,
    SPECIFICATION,
    TASKS,
    attempt_artifact,
    problem_file,
    read_facts,
    record_file,
    runs_folder,
    work_folder,
)
from orchestrator.flows.elaboration_files import MAPPER

if TYPE_CHECKING:
    from collections.abc import Sequence

    import beadgraph
    from step_journal_contract import StepPlan

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import OutputValidator

SCOPE_SCHEMA: Final[Path] = (
    Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas" / "correction-scope.schema.json"
)
SCOPE: Final = "correction scope"
JOURNALS: Final = "step-journals"

type PlanName = Literal["edge", "resplit", "text", "specified", "unspecified"]

PURPOSES: Final[dict[str, tuple[str, str]]] = {
    DESIGN: ("Correct the design fact", "The design states what the correction needs"),
    SPECIFICATION: ("Write the specification text", "The specification states what the correction needs"),
    TASKS: ("Write the missing Task", "A Task builds the output"),
    APPLY: ("Apply the correction", "Everything the correction wrote is in place and the record is done"),
}


class Plan(TypedDict):
    """What a correction does: its plan, the Tasks that already provide the output, and its scope file."""

    plan: PlanName
    producers: list[str]
    builtBy: str | None
    scope: str | None


class Cited(TypedDict):
    """The existing text and Task a scope names."""

    existingTask: str | None
    designGap: str | None
    specificationCriteria: list[dict[str, str]]
    designHeadings: list[dict[str, str]]
    repository: str | None


def plan_steps(plan: Plan, keys: Sequence[str]) -> Completion:
    """Record a plan and plan its steps.

    Args:
        plan: The plan.
        keys: The keys of its steps, in order.

    Returns:
        The completion, without the artifacts of the step that decided the plan.

    """
    described: list[StepPlan] = [
        {"description": PURPOSES[key][0], "purpose": PURPOSES[key][1], "script": key, "inputs": []} for key in keys
    ]
    handed: dict[str, JsonValue] = json_object(dict(plan))
    return Completion(
        artifacts=(value_artifact(PLAN, handed),),
        add=(StepGroup(tuple(NewStep(step, handed) for step in described)),),
    )


def edge_plan(run: StepRun, facts: Facts, plan: Plan) -> Completion:
    """Plan the dependencies on Tasks that provide the output, and a re-split first when one closes a cycle.

    Args:
        run: The step that decides the plan.
        facts: The tracker it decides from.
        plan: The ``edge`` plan, with its producers.

    Returns:
        The plan and ``correction.apply``; for a dependency that would close a cycle, the ``resplit``
        plan, with the loops and the mapper's session before the apply.

    """
    consumers: list[str] = corrections.read(record_file(run))["attempts"][-1]["consumers"]
    loops: list[Loop] = find_loops(facts.graph, consumers, plan["producers"])
    if not loops:
        return plan_steps(plan, [APPLY])
    path, step = loops_step(run, facts, loops)
    planned: Completion = plan_steps({**plan, "plan": "resplit"}, [APPLY])
    steps: tuple[NewStep, ...] = tuple(new for group in planned.add for new in group.steps)
    return Completion(
        artifacts=(file_artifact(LOOPS, path), *planned.artifacts),
        add=(StepGroup((step, *steps)),),
    )


def required_stage(record: Correction, facts: Facts) -> str:
    """Read whether the work a record adds must be built or published.

    A published output of a repository that publishes no package yet is built first: the added Tasks
    make the repository declare the package, and its release follows through a ``release`` record
    once the Taskfile of the repository's integration branch declares a ``publish`` task.

    Args:
        record: The record.
        facts: The tracker, whose beads name each repository's clone.

    Returns:
        The stage; empty for a record that needs no output.

    """
    stage: str = str(json_object(record["need"]).get("requiredStage", ""))
    repository: JsonValue = json_object(record["need"]).get("repository")
    if stage != "published" or record["kind"] == "release" or not isinstance(repository, str):
        return stage
    return stage if corrections.publishes(facts.graph, Path(repository).name) else "built"


def finished_code(record: Correction, plan: Plan, facts: Facts) -> list[str]:
    """Name the finished code that needs nothing but its release.

    Args:
        record: The record.
        plan: Its plan.
        facts: The tracker, whose beads name each repository's clone.

    Returns:
        The Tasks a ``release`` record names, else the Task that already builds a published output.

    """
    if record["kind"] == "release":
        return check_type(json_object(record["key"])["tasks"], list[str])
    return [plan["builtBy"]] if plan["builtBy"] and required_stage(record, facts) == "published" else []


def _provider(facts: Facts, record: Correction, task: str, journals: Path) -> str | None:
    """Name the Task a consumer of a Task's output depends on.

    Returns:
        The Task itself, or for a published output the Task that releases it; None when none does.

    """
    found: beadgraph.Bead = facts.graph.beads[task]
    if required_stage(record, facts) != "published":
        return task
    return producers.releasing(facts.graph, found, journals, [row["task"] for row in record["waiting"]])


ADDED_PART: Final = ":correction-"
"""What the elaboration key of a Task that a correction added holds before its record's id."""


def task_key(slug: str, record: str, key: str) -> str:
    """Name a Task that a correction adds, so its bead is found again whatever its record holds.

    Args:
        slug: Its Story's slug.
        record: The record's id.
        key: Its key in the Story's Tasks file.

    Returns:
        Its elaboration key, which no other Task takes.

    """
    return f"task:{slug}{ADDED_PART}{record}:{key}"


def own_tasks(facts: Facts, record: Correction) -> list[str]:
    """Find every Task a record's attempts wrote, even in an attempt that failed.

    Args:
        facts: The tracker.
        record: The record.

    Returns:
        The Tasks, in id order.

    """
    part: str = f"{ADDED_PART}{record['id']}:"
    return sorted(bead.id for bead in facts.graph.beads.values() if part in str(bead.metadata.get(KEY_ELAB_KEY, "")))


def _known(facts: Facts, record: Correction) -> list[str]:
    """Name the Tasks already known to provide the output.

    Returns:
        The Tasks the attempts wrote, else those the build lane had already written. For a built
        output, a Task that only releases a package is left out.

    """
    written: set[str] = {*(record["result"]["tasks"] if record["result"] else []), *own_tasks(facts, record)}
    known: list[str] = sorted(written) or (record["carried"]["producers"] if record["carried"] else [])
    if required_stage(record, facts) == "published":
        return known
    return [task for task in known if not _only_releases(facts, task)]


def _only_releases(facts: Facts, task: str) -> bool:
    held: dict[str, str] = facts.graph.beads[task].metadata if task in facts.graph.beads else {}
    built: list[str] = [held.get(key, "") for key in (KEY_BUILDS_ENTRIES, KEY_ADDS_TO_ENTRIES)]
    return bool(held.get(KEY_RELEASES_PACKAGE)) and all(entries in {"", "[]"} for entries in built)


def provided(facts: Facts, record: Correction, journals: Path) -> list[str]:
    """Name the Tasks beads already shows to provide the output.

    Args:
        facts: The tracker.
        record: The record.
        journals: The step journals' folder.

    Returns:
        Each Task to depend on, once; empty when that takes reading the owner's documents or new work.

    Raises:
        StepError: An ``edge`` record names a producer that is no Task.

    """
    named: dict[str, JsonValue] = json_object(record["key"])
    if record["kind"] == "edge":
        producer: str = str(named["producer"])
        if not _is_task(facts, producer):
            raise StepError(RESOLVE, OTHER_CAUSE, (f"the producer {producer} is no Task",))
        return [producer]
    tasks: list[str] = check_type(named["tasks"], list[str]) if record["kind"] == "release" else _known(facts, record)
    found: list[str | None] = [
        _provider(facts, record, task, journals) if _is_task(facts, task) else None for task in tasks
    ]
    serving: list[str] = [task for task in found if task is not None]
    return sorted(set(serving)) if len(serving) == len(found) else []


def _is_task(facts: Facts, task: str) -> bool:
    return task in facts.graph.beads and facts.graph.beads[task].kind == "task"


def resolve(run: StepRun) -> Completion:
    """Read the record, beads and the matrix again, and plan what the record still needs.

    Returns:
        The attempt with a plan and its steps; or with one mapper session, when only the owner's
        documents can say what exists; or alone, when it created the record's repository.

    Raises:
        StepError: The creation of the record's repository failed.

    """
    path: Path = record_file(run)
    record: Correction = corrections.read(path)
    attempt = attempt_artifact(run)
    if record["kind"] == "repository":
        tried: Correction = repository_creation.create(run.tools, path, str(run.bead)).record
        if tried["status"] != "done":
            raise StepError(RESOLVE, OTHER_CAUSE, (tried["attempts"][-1]["detail"],))
        return Completion(artifacts=(attempt,))
    if record["kind"] == "architecture":
        return Completion(artifacts=(attempt,), add=correction_architecture.fix_step().add)
    facts: Facts = read_facts(run.tools, RESOLVE)
    if record["kind"] == "wrong-spec":
        design: bool = Path(str(json_object(record["need"])["file"])).is_relative_to(facts.architecture)
        text: Plan = {"plan": "text", "producers": [], "builtBy": None, "scope": None}
        wrong: bool = still_wrong(Owners(facts), record, runs_folder(run), str(run.bead))
        writing: list[str] = [*([DESIGN] if design else []), SPECIFICATION] if wrong else []
        planned: Completion = plan_steps(text, [*writing, APPLY])
        return Completion(artifacts=(attempt, *planned.artifacts), add=planned.add)
    found: list[str] = provided(facts, record, runs_folder(run) / JOURNALS)
    if found:
        planned = edge_plan(run, facts, {"plan": "edge", "producers": found, "builtBy": None, "scope": None})
        return Completion(artifacts=(attempt, *planned.artifacts), add=planned.add)
    mapper: StepPlan = {
        "description": "Find what already exists for the missing output",
        "purpose": "Only work and text that do not exist yet are written",
        "agent": MAPPER,
        "inputs": [],
    }
    return Completion(artifacts=(attempt,), add=(StepGroup((NewStep(mapper),)),))


def _cited(stated: Sequence[dict[str, str]], name: str, roots: tuple[Path, ...]) -> list[str]:
    """Check that each cited text and its heading or criterion is in its file.

    Returns:
        What is wrong with each citation that is refused.

    """
    problems: list[str] = []
    for row in stated:
        file: Path = Path(row["file"]).resolve()
        inside: bool = file.is_file() and any(file.is_relative_to(root) for root in roots)
        content: str = file.read_text(encoding="utf-8") if inside else ""
        names: set[str] = criteria_ids(content) if name == "criterion" else set(content.splitlines())
        if row[name] not in names or row["text"] not in content:
            problems.append(f"{row['file']} is no document that holds {row[name]!r} and this exact text: {row['text']}")
    return problems


def _wrong_task(task: str | None, facts: Facts, record: Correction) -> list[str]:
    """Check the Task a scope says builds the output.

    Returns:
        Why it cannot be that Task; empty when it can, or when the scope names none.

    """
    if task is None:
        return []
    if not _is_task(facts, task) or task in {row["task"] for row in record["waiting"]}:
        return [f"existingTask {task} is no Task, or it waits for this record"]
    entries: list[str] = record["need"]["matrixIds"]
    building: set[str] = {found.task for entry in entries for found in facts.builders.get(entry, [])}
    if entries and task not in building:
        return [f"existingTask {task} builds none of {', '.join(entries)}"]
    return []


def scope_check(record: Correction, facts: Facts, roots: tuple[Path, ...]) -> OutputValidator:
    """Build the check of the mapper's scope: its contract, then every file, text and Task it cites.

    Args:
        record: The record.
        facts: The tracker and the matrix the cited Task is checked against.
        roots: The real folders a cited document may be in.

    Returns:
        A check that raises ``ValueError``, or ``jsonschema.ValidationError``; both send the
        session to its one correction.

    """

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        strictschema.validate(document, strict_json(SCOPE_SCHEMA), location=SCOPE_SCHEMA)
        scope: Cited = _scope(document)
        problems: list[str] = [
            *_cited(scope["designHeadings"], "heading", roots),
            *_cited(scope["specificationCriteria"], "criterion", roots),
            *_wrong_task(scope["existingTask"], facts, record),
        ]
        if problems:
            message: str = "; ".join(problems)
            raise ValueError(message)
        return document

    return check


def _scope(document: dict[str, JsonValue]) -> Cited:
    return check_type({name: document[name] for name in Cited.__annotations__}, Cited)


def planned_from(scope: Cited, provider: str | None, path: Path) -> tuple[Plan, list[str]]:
    """Choose the plan and the steps that follow from a checked scope.

    Args:
        scope: The scope.
        provider: The Task a consumer of the existing Task's output depends on, if there is one.
        path: The scope's file.

    Returns:
        The plan, and the keys of its steps in order.

    """
    plan: Plan = {
        "plan": "edge",
        "producers": [provider] if provider else [],
        "builtBy": scope["existingTask"],
        "scope": str(path),
    }
    if provider:
        return plan, [APPLY]
    if scope["designGap"] is None and scope["specificationCriteria"]:
        return {**plan, "plan": "specified"}, [TASKS, APPLY]
    design: list[str] = [DESIGN] if scope["designGap"] else []
    return {**plan, "plan": "unspecified"}, [*design, SPECIFICATION, TASKS, APPLY]


def mapper(run: StepRun) -> AgentLaunch:
    """Build the session that finds what already exists for a record's output.

    Returns:
        The launch: the scope as output, checked against its contract, the documents, beads and
        the matrix; for a step planned with dependency loops, the judgment of their dependencies.

    """
    if LOOPS_PARAM in run.params():
        return loop_mapper(run)
    path: Path = record_file(run)
    record: Correction = corrections.read(path)
    facts: Facts = read_facts(run.tools, MAPPER)
    roots: tuple[Path, ...] = (
        vault_root(env_path(ARCH_PATH_ENV)).resolve(),
        runs_folder(run).resolve(),
    )

    def accept(accepted: StepRun, output: Path) -> Completion:
        scope: Cited = _scope(strict_json(output))
        task: str | None = scope["existingTask"]
        provider: str | None = (
            None if task is None else _provider(facts, record, task, runs_folder(accepted) / JOURNALS)
        )
        plan, keys = planned_from(scope, provider, output)
        planned: Completion = edge_plan(accepted, facts, plan) if provider else plan_steps(plan, keys)
        return Completion(artifacts=(file_artifact(SCOPE, output), *planned.artifacts), add=planned.add)

    return AgentLaunch(
        output=work_folder(run) / "scope.json",
        validate=scope_check(record, facts, roots),
        outcome="What already exists for the output this correction record needs.",
        accept=accept,
        request=f"Find what already exists for the missing output. The whole record, with its evidence, is {path}.",
        files=((PROBLEM, problem_file(run, record)),),
    )


def attach(registry: Registry) -> None:
    """Register the first step and the mapper's session.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(RESOLVE)(resolve)
    registry.agent_step(MAPPER)(mapper)
