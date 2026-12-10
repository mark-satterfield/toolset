"""The dependency edges between the Tasks of an Epic's Stories, as steps of the Epic's journal.

The Task edges container is created with its first step, which derives the edges that the
matrix's dependency relationships between what the Tasks build make between Tasks of different
Stories; the span step wrote those relationships into the items as what each requires. That step
plans the rest: the dependency listing, the mapper's session when the span has more than one
repository, and the edge write. Each step reads every repository's Story document and Tasks file
from the artifacts the Specs and Stories container and the Tasks container hold.

The mapper's edges are never written into the matrix: the matrix's architecture side is what
arc42 states, and the beads edge alone carries build order. The mapper's output check refuses an
edge that closes a cycle with the same-Story or closure edges and names the loop, so the mapper
withdraws it. An edge the write still leaves out for a cycle is routed to the Story's
decomposer as a ``missing-work`` correction: split the producer Task so the part its consumer
needs is a Task of its own.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

# The Task dependency document is defined once, in the artifact-handoff skill.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "beads-contract" / "scripts"))
import beadgraph
import beadwrite
import strictschema
from bead_metadata import KEY_REPO_PATH
from task_deps_contract import TaskDepsError, empty_task_deps, parse_task_deps
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.driver_contracts import dispatch_arguments
from orchestrator.core.handback_contract import OTHER_CAUSE, warning_note
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import agent_step, script_step
from orchestrator.core.journal_steps import (
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
    value_artifact,
)
from orchestrator.core.step_findings import record_skipped_cycles
from orchestrator.flows.elaboration_files import (
    CLOSURE_EDGES,
    CLOSURE_EDGES_SCHEMA,
    EDGE_CLOSURE,
    EDGE_LIST,
    EDGE_LISTING,
    EDGE_WRITE,
    EDGES_RESULT,
    LISTING_SCHEMA,
    MAPPER,
    SCHEMAS,
    TASK_DEPS,
    TASK_DEPS_SCHEMA,
    TASKS_FILE,
    span_stories,
    write_contract,
)
from orchestrator.flows.elaboration_support import TASK_EDGES_PHASE, emit_event, enter_phase

if TYPE_CHECKING:
    from collections.abc import Sequence

    import hierarchy
    from step_journal_contract import StepPlan

    from orchestrator.core.models import OutputValidator

TASK_EDGES: Final = "task edges written"
SPLIT_KEY: Final = re.compile(r"[^a-z0-9]+")
"""What an output key replaces with a hyphen: it is lower-case letters and digits in hyphenated words."""
CYCLE_HEADLINE: Final = "edges that close a dependency cycle over the Tasks"
"""The headline of the mapper's correction when its edges close a cycle."""
SEVERAL: Final = 2
"""The number of repositories from which Tasks of different Stories can depend on each other."""


@script_step(EDGE_CLOSURE)
def closure(run: StepRun) -> Completion:
    """Derive the edges the items' requirements make between Tasks of different Stories.

    An item requires another where the matrix holds a dependency relationship between what the
    two build (``atw-matrix deps --of``), as the span step wrote into the elements file. A
    requirement no Task builds fails the step.

    Returns:
        The closure edges file, with the listing, the mapper's step when the span has more than
        one repository, and the edge write planned after this step.

    """
    enter_phase(run.context, run.agents.emit, TASK_EDGES_PHASE, EDGE_CLOSURE)
    span: hierarchy.SpanStories = span_stories(run, None)
    found: dict[str, JsonValue] = json_object(run.tools.portfolio(EDGE_CLOSURE, beadwrite.closure_task_edges, span))
    path: Path = write_contract(run.context.work / "closure-edges.json", found, CLOSURE_EDGES_SCHEMA)
    if found.get("ok") is False or found.get("warnings") or json_object(found.get("summary", {})).get("warnings"):
        raise run.tools.failure(EDGE_CLOSURE, OTHER_CAUSE, found)
    handed: list[str] = list(run.step.get("inputs", []))
    listing: StepPlan = {
        "ref": "listing",
        "description": "List the Tasks of every Story for the dependency mapper",
        "purpose": "The Tasks and the edges already known are in one file",
        "script": EDGE_LISTING,
        "inputs": handed,
    }
    steps: list[NewStep] = [NewStep(listing, {})]
    written: list[str] = ["listing", *handed]
    if len(span.stories) >= SEVERAL:
        mapper: StepPlan = {
            "ref": "mapper",
            "description": "Map the dependencies between Tasks of different Stories",
            "purpose": "A Task that needs another Story's Task built first is known",
            "agent": MAPPER,
            "inputs": ["listing", *handed],
        }
        steps.append(NewStep(mapper, {}))
        written.insert(0, "mapper")
    write: StepPlan = {
        "description": "Write the edges between Tasks of different Stories",
        "purpose": "A Task that needs another Story's Task built first is blocked by it",
        "script": EDGE_WRITE,
        "inputs": written,
    }
    return Completion(artifacts=(file_artifact(CLOSURE_EDGES, path),), add=(StepGroup((*steps, NewStep(write, {}))),))


@script_step(EDGE_LISTING)
def listing(run: StepRun) -> Completion:
    """Name each Story's Tasks file for the dependency mapper, in span order.

    The listing points to the Tasks files and the closure edges file and copies none of them
    (``task-dependency-listing.schema.json``).

    Returns:
        The listing file.

    """
    enter_phase(run.context, run.agents.emit, TASK_EDGES_PHASE, EDGE_LISTING)
    span: hierarchy.SpanStories = span_stories(run, None)
    rows: list[JsonValue] = [
        {"story": f"S{index}", "repoPath": files.repo, "tasksFile": str(files.tasks_file)}
        for index, files in enumerate(span.stories, 1)
    ]
    path: Path = write_contract(
        run.context.work / "task-deps-inputs.json",
        {"stories": rows, "closureEdgesPath": str(run.inputs.file(CLOSURE_EDGES))},
        LISTING_SCHEMA,
    )
    return Completion(artifacts=(file_artifact(EDGE_LIST, path),))


def task_deps_check(span: hierarchy.SpanStories) -> OutputValidator:
    """Build the check of the mapper's dependency file: its contract, then the Task keys it names.

    Args:
        span: The Stories of the span with their Tasks files.

    Returns:
        A check that validates the file against ``task-deps.schema.json``
        (``jsonschema.ValidationError``) and raises ``ValueError`` naming every ``from`` or
        ``to`` that is no Task key of the span, and every edge that closes a cycle with the
        same-Story or closure edges, with its loop; each sends the session to its corrections.

    """
    contract: Path = SCHEMAS / TASK_DEPS_SCHEMA
    keys: frozenset[str] = frozenset(beadwrite.span_tasks(span)[0])
    standing: list[tuple[str, str]] = beadwrite.standing_task_edges(span)

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        strictschema.validate(document, strict_json(contract), location=contract)
        edges: list[dict[str, JsonValue]] = check_type(document["edges"], list[dict[str, JsonValue]])
        named: list[str] = [str(end) for edge in edges for end in (edge["from"], edge["to"]) if end not in keys]
        if named:
            message: str = f"not a Task key of the span: {', '.join(dict.fromkeys(named))}"
            raise ValueError(message)
        loops: list[list[str]] = beadwrite.closed_cycles(standing, [(str(e["from"]), str(e["to"])) for e in edges])
        if loops:
            raise ValueError("\n".join([CYCLE_HEADLINE, *(_loop_line(loop) for loop in loops)]))
        return document

    return check


def _loop_line(loop: list[str]) -> str:
    """State one edge that closes a cycle, and its loop, for the mapper's correction.

    Returns:
        The line.

    """
    return (
        f"edge {loop[0]} -> {loop[1]} closes the cycle {' -> '.join(loop)} with same-Story or closure edges; "
        "withdraw the false edge"
    )


@agent_step(MAPPER)
def mapper(run: StepRun) -> AgentLaunch:
    """Build the session that maps the dependencies between Tasks of different Stories.

    Accepting the mapper's result writes nothing into the matrix: the edges reach beads in the
    edge write, and the beads edge alone carries build order.

    Returns:
        The launch: the dependency file as output, checked against ``task-deps.schema.json`` and
        the span's Task keys.

    """
    enter_phase(run.context, run.agents.emit, TASK_EDGES_PHASE, MAPPER)
    span: hierarchy.SpanStories = span_stories(run, None)

    def accept(accepted: StepRun, output: Path) -> Completion:
        try:
            parse_task_deps(strict_json(output))
        except TaskDepsError as exc:
            raise accepted.tools.failure(MAPPER, OTHER_CAUSE, {"taskDeps": str(output), "error": str(exc)}) from None
        return Completion(artifacts=(file_artifact(TASK_DEPS, output),))

    return AgentLaunch(
        output=run.context.work / "task-deps.json",
        validate=run.tools.portfolio(MAPPER, task_deps_check, span),
        outcome="Cross-Story Task dependencies for the supplied Stories.",
        accept=accept,
        add_dirs=(run.context.work,),
        files=(
            *((TASKS_FILE, files.tasks_file) for files in span.stories),
            (CLOSURE_EDGES, run.inputs.file(CLOSURE_EDGES)),
            (EDGE_LIST, run.inputs.file(EDGE_LIST)),
        ),
        hand_inputs=False,
    )


@script_step(EDGE_WRITE)
def write(run: StepRun) -> Completion:
    """Write every Task's edges to Tasks of the Epic's other Stories, and any edge within a Story beads lacks.

    The second covers a journal planned before the per-Story edge step existed, whose Task bead
    steps may have written no edges; for every other journal nothing differs.

    Returns:
        The written record's file and the edges as the dispatch reports them.

    """
    enter_phase(run.context, run.agents.emit, TASK_EDGES_PHASE, EDGE_WRITE)
    mapped: Path | None = run.inputs.optional_file(TASK_DEPS)
    span: hierarchy.SpanStories = span_stories(run, mapped)
    accepted: dict[str, JsonValue] = json_object(empty_task_deps()) if mapped is None else strict_json(mapped)
    try:
        parse_task_deps(accepted)
    except TaskDepsError as exc:
        raise run.tools.failure(EDGE_WRITE, OTHER_CAUSE, {"taskDeps": str(mapped), "error": str(exc)}) from None
    repo: Path = Path(check_type(run.context.args[dispatch_arguments().KEY_BEADS_REPO_PATH], str))

    def progress(detail: str) -> None:
        enter_phase(run.context, run.agents.emit, TASK_EDGES_PHASE, f"{EDGE_WRITE}: {detail}")

    writers: list[beadgraph.Writer] = []

    def attempt() -> dict[str, JsonValue]:
        graph: beadgraph.Graph = run.tools.portfolio_read(EDGE_WRITE, beadgraph.load, repo)
        progress(f"read {len(graph.beads)} beads")
        writer: beadgraph.Writer = run.tools.portfolio(EDGE_WRITE, beadgraph.Writer, repo, skip_cycles=True)
        writers.append(writer)
        return json_object(
            run.tools.portfolio(
                EDGE_WRITE,
                beadwrite.write_all_task_edges,
                graph,
                writer,
                run.bead,
                span,
                progress=progress,
            ),
        )

    written: dict[str, JsonValue] = run.tools.operation(EDGE_WRITE, attempt)
    record_skipped_cycles(run, writers[-1].skipped_cycles)
    _route_cycles(run, repo, writers[-1].skipped_cycles)
    path: Path = run.context.work / "task-edges" / "all.json"
    write_json(path, written)
    warning: str
    for warning in check_type(written.get("warnings", []), list[str]):
        emit_event(run.agents.emit, warning_note(EDGE_WRITE, warning))
    if written.get("ok") is False:
        raise run.tools.failure(EDGE_WRITE, OTHER_CAUSE, written)
    result: dict[str, JsonValue] = {
        "ok": True,
        "closureEdges": strict_json(run.inputs.file(CLOSURE_EDGES)),
        "crossStoryDependencies": accepted,
        "written": written,
    }
    return Completion(artifacts=(file_artifact(TASK_EDGES, path), value_artifact(EDGES_RESULT, result)))


def _route_cycles(run: StepRun, repo: Path, skipped: Sequence[beadgraph.SkippedCycle]) -> None:
    """Route each edge the write left out for a cycle to the producer's Story decomposer as missing work.

    The waiting Task needs part of its blocker's work, and the blocker already waits, directly or
    through other Tasks, for it. The part it needs becomes a Task of its own in the blocker's Story,
    with no wait on the waiting Task, and the waiting Task waits for that correction. Each pair has
    one record, however often the write finds it.

    Args:
        run: The edge write.
        repo: The control repository, whose tracker the edges are in.
        skipped: The edges the write left out, each with the loop it would close.

    """
    if not skipped:
        return
    graph: beadgraph.Graph = run.tools.portfolio_read(EDGE_WRITE, beadgraph.load, repo)
    evidence: str = str(run.journal_path)
    problems: list[tuple[corrections.Problem, corrections.Waiting]] = [
        (
            _split_need(graph, edge, evidence),
            corrections.waiting(
                edge["dependent"],
                graph.beads[edge["dependent"]].parent or "",
                evidence,
                blocking=True,
            ),
        )
        for edge in skipped
        if edge["dependent"] in graph.beads and edge["blocker"] in graph.beads
    ]
    for problem, row in problems:
        run.tools.portfolio(EDGE_WRITE, corrections.record_problem, run.journal_path.parents[1], problem, row)


def _split_need(graph: beadgraph.Graph, edge: beadgraph.SkippedCycle, evidence: str) -> corrections.Problem:
    """Describe the split of a blocker Task that an edge left out for a cycle needs.

    Returns:
        The ``missing-work`` problem, for the repository of the blocker's Story.

    """
    consumer, producer = edge["dependent"], edge["blocker"]
    story: beadgraph.Bead | None = graph.beads.get(graph.beads[producer].parent or "")
    repository: str = story.metadata.get(KEY_REPO_PATH, "") if story is not None else ""
    need: corrections.Need = {
        "output": f"the part of {producer} that {consumer} consumes, as a Task of its own that does not wait for "
        f"{consumer}",
        "requiredStage": "built",
        "matrixIds": [],
        "repository": repository or None,
        "statement": (
            f"Split Task {producer} so the part {consumer} consumes is separate: {consumer} needs it, and {producer} "
            f"already waits for {consumer} through the cycle {' -> '.join(edge['cycle'])}"
        ),
        "evidence": [evidence],
    }
    key: str = SPLIT_KEY.sub("-", f"split-{producer}-for-{consumer}".casefold()).strip("-")
    return corrections.missing_work(key, need)
