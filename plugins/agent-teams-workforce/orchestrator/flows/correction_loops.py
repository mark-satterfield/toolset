"""Re-split the work of Tasks whose dependency would close a cycle, so the dependency is acyclic.

A consumer that needs a producer's output while the producer already waits for it, directly or
through other Tasks, means the Tasks' split of work is wrong: each needs something the other
provides. ``correction.resolve`` finds each such loop before anything is written. The
``task-dependency-mapper`` judges every edge on the loop by the edge test; an edge whose dependent
consumes nothing from its blocker is removed, and when that alone opens every loop no other session
runs. Otherwise the ``task-decomposer`` moves work between the open Tasks of the loop and of their
Stories: the work of the consumer that needs the output goes to a Task that is built after the
producer, or the provided piece goes to a Task built before the consumer. ``correction.apply``
writes the moved text, removes and adds the dependencies in one acyclic write, and serves a
consumer whose work that needed the output moved out without a dependency.
"""

from __future__ import annotations

from collections import deque
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

import beadwrite
import strictschema
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.corrections import MovedWork
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import (
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
)
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_copies import FIELD_SEPARATOR, QUOTING_FIELDS
from orchestrator.flows.correction_state import PROBLEM, problem_file, read_facts, record_file, work_folder
from orchestrator.flows.correction_text import Change, Draft, Place, Text, proposed, read_places, save_places
from orchestrator.flows.elaboration_files import DECOMPOSER, MAPPER

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    import beadgraph
    from step_journal_contract import StepPlan

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.models import OutputValidator

SCHEMAS: Final[Path] = Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas"
MAP_SCHEMA: Final[Path] = SCHEMAS / "correction-loop-map.schema.json"
RESPLIT_SCHEMA: Final[Path] = SCHEMAS / "correction-resplit.schema.json"
LOOPS: Final = "dependency loops"
"""The artifact and label of the file that names each loop, the Tasks a re-split may change and their texts."""
LOOP_MAP: Final = "loop map"
"""The file artifact of the mapper's judgment of each edge on the loops."""
RESPLIT: Final = "re-split"
"""The file artifact of the checked re-split that ``correction.apply`` writes."""
LOOPS_PARAM: Final = "loops"
"""The parameter of the mapper's and the decomposer's step that names the loops file."""
FOLDER: Final = "loops"

type Pair = tuple[str, str]
type Waits = dict[str, set[str]]


class LoopEdge(TypedDict):
    """One standing dependency on a loop: ``dependent`` waits for ``blocker``."""

    dependent: str
    blocker: str


class Loop(TypedDict):
    """A dependency a consumer needs that would close a cycle.

    ``edges`` are every standing dependency on a chain from the producer to the consumer. ``judge``
    are those the mapper judges: the shortest chain's, every one the consumer is waited for by and
    every one the producer waits by, so removing those that consume nothing can open every chain.
    """

    consumer: str
    producer: str
    cycle: list[str]
    edges: list[LoopEdge]
    judge: list[LoopEdge]


class LoopsFile(TypedDict):
    """What the loops file holds: the attempt that found them, the loops, the Tasks to change, and their places.

    The Tasks are the open Tasks a re-split may change. A re-split is decided on the texts and
    dependencies of one attempt, so only that attempt applies it.
    """

    attempt: str
    loops: list[Loop]
    tasks: list[str]
    places: str


class MappedEdge(TypedDict):
    """The mapper's judgment of one edge on a loop; ``consumes`` is null when the dependent consumes nothing."""

    dependent: str
    blocker: str
    consumes: str | None
    evidence: str


class ReasonedEdge(TypedDict):
    """A dependency a re-split removes or adds, with the reason."""

    dependent: str
    blocker: str
    reason: str


class Resplit(TypedDict):
    """The re-split: the text changes of the open Tasks, the work moved, and the dependencies removed and added."""

    changes: list[Change]
    moved: list[MovedWork]
    removedEdges: list[ReasonedEdge]
    addedEdges: list[ReasonedEdge]
    summary: str


def waits_of(graph: beadgraph.Graph) -> Waits:
    """Read every bead's blockers.

    Args:
        graph: The tracker.

    Returns:
        Bead id -> the ids it waits for.

    """
    return {bead.id: set(bead.blockers) for bead in graph.beads.values()}


def _reach(links: Mapping[str, Collection[str]], start: str) -> set[str]:
    """Name every bead reachable from one along the links.

    Returns:
        The beads, ``start`` included.

    """
    found: set[str] = {start}
    queue: deque[str] = deque([start])
    while queue:
        fresh: set[str] = set(links.get(queue.popleft(), ())) - found
        found |= fresh
        queue.extend(sorted(fresh))
    return found


def _path(waits: Mapping[str, Collection[str]], start: str, goal: str) -> list[str] | None:
    """Find a shortest chain of waits from one bead to another.

    Returns:
        The ids from ``start`` to ``goal``, both included; None when ``start`` never reaches ``goal``.

    """
    came: dict[str, str] = {start: start}
    queue: deque[str] = deque([start])
    while queue and goal not in came:
        current: str = queue.popleft()
        fresh: list[str] = sorted(set(waits.get(current, ())) - came.keys())
        came.update(dict.fromkeys(fresh, current))
        queue.extend(fresh)
    if goal not in came:
        return None
    chain: list[str] = [goal]
    while chain[-1] != start:
        chain.append(came[chain[-1]])
    return chain[::-1]


def _loop(waits: Waits, consumer: str, producer: str) -> Loop | None:
    """Find the loop a consumer's dependency on a producer would close.

    Returns:
        The loop with every standing edge that lies on a chain from the producer to the consumer;
        None when the dependency closes none.

    """
    back: list[str] | None = _path(waits, producer, consumer)
    if back is None:
        return None
    before: Waits = {}
    for dependent, blocker in ((dependent, blocker) for dependent, blockers in waits.items() for blocker in blockers):
        before.setdefault(blocker, set()).add(dependent)
    behind: set[str] = _reach(before, consumer)
    edges: list[LoopEdge] = [
        {"dependent": dependent, "blocker": blocker}
        for dependent in sorted(_reach(waits, producer))
        for blocker in sorted(waits.get(dependent, set()) & behind)
    ]
    chain: list[LoopEdge] = [{"dependent": dependent, "blocker": blocker} for dependent, blocker in pairwise(back)]
    ends: list[LoopEdge] = [row for row in edges if consumer == row["blocker"] or producer == row["dependent"]]
    judge: list[LoopEdge] = [row for number, row in enumerate([*chain, *ends]) if row not in [*chain, *ends][:number]]
    return {"consumer": consumer, "producer": producer, "cycle": [consumer, *back], "edges": edges, "judge": judge}


def find_loops(graph: beadgraph.Graph, consumers: Sequence[str], producers: Sequence[str]) -> list[Loop]:
    """Find each dependency an open consumer lacks that would close a cycle.

    Args:
        graph: The tracker.
        consumers: The Tasks that need the producers' output.
        producers: The Tasks they come to depend on.

    Returns:
        One loop for each consumer and producer whose dependency would close one.

    """
    waits: Waits = waits_of(graph)
    lacking: list[Pair] = [
        (consumer, producer)
        for consumer in consumers
        if consumer in graph.beads and not graph.beads[consumer].closed
        for producer in producers
        if producer not in waits.get(consumer, set())
    ]
    found: list[Loop | None] = [_loop(waits, consumer, producer) for consumer, producer in lacking]
    return [loop for loop in found if loop is not None]


def _scope(graph: beadgraph.Graph, loops: Sequence[Loop]) -> list[str]:
    """Name the open Tasks a re-split may change.

    Returns:
        The open Tasks on a loop, and the open Tasks of their Stories.

    """
    members: set[str] = {name for loop in loops for name in loop["cycle"] if name in graph.beads}
    stories: set[str] = {story for name in members if (story := graph.beads[name].parent) is not None}
    return sorted(
        bead.id
        for bead in graph.beads.values()
        if bead.kind == "task" and not bead.closed and (bead.id in members or bead.parent in stories)
    )


def loops_step(run: StepRun, facts: Facts, loops: Sequence[Loop]) -> tuple[Path, NewStep]:
    """Save the loops with the texts of the Tasks a re-split may change, and plan the mapper's session.

    Args:
        run: The step that found the loops.
        facts: The tracker it found them in.
        loops: The loops.

    Returns:
        The loops file, and the step of the mapper that judges each edge on them.

    """
    folder: Path = work_folder(run) / FOLDER
    tasks: list[str] = _scope(facts.graph, loops)
    drafts: list[Draft] = [
        Draft(f"{task}{FIELD_SEPARATOR}{name}", (), content, must_change=False)
        for task in tasks
        for name in QUOTING_FIELDS
        if isinstance(content := facts.records.get(task, {}).get(name), str)
    ]
    places: Path = save_places(folder, drafts)
    path: Path = folder / "loops.json"
    attempt: str = corrections.read(record_file(run))["attempts"][-1]["startedAt"]
    held: LoopsFile = {"attempt": attempt, "loops": list(loops), "tasks": tasks, "places": str(places)}
    write_json(path, json_object(dict(held)))
    plan: StepPlan = {
        "description": "Judge each dependency on the loop",
        "purpose": "Only a dependency whose Task consumes what the other provides stays",
        "agent": MAPPER,
        "inputs": [],
    }
    return path, NewStep(plan, {LOOPS_PARAM: str(path)})


def read_loops(path: Path) -> LoopsFile:
    """Read a loops file.

    Args:
        path: The file.

    Returns:
        Its loops, Tasks and places file.

    """
    return check_type(strict_json(path), LoopsFile)


def read_resplit(path: Path) -> Resplit:
    """Read a re-split that its check accepted.

    Args:
        path: The file.

    Returns:
        The re-split.

    """
    return check_type(strict_json(path), Resplit)


def resplit_texts(resplit: Resplit, held: LoopsFile) -> tuple[dict[str, str], dict[str, Place]]:
    """Work out the text of every Task field a re-split changes.

    Args:
        resplit: The re-split.
        held: Its loops file.

    Returns:
        What each changed place says after it, and those places.

    Raises:
        ValueError: A change names no place, or does not fit its original.

    """
    changed: set[str] = {row["place"] for row in resplit["changes"]}
    known: dict[str, Place] = read_places(Path(held["places"]))
    if not changed <= known.keys():
        message: str = f"a change names a field of no Task the re-split may change: {sorted(changed - known.keys())}"
        raise ValueError(message)
    places: dict[str, Place] = {name: known[name] for name in sorted(changed)}
    edits: Text = {"changes": resplit["changes"], "newDocuments": [], "alreadyCorrect": [], "summary": ""}
    return proposed(edits, places), places


def final_waits(waits: Waits, resplit: Resplit) -> Waits:
    """Apply a re-split's removed and added dependencies to the standing ones.

    Args:
        waits: The standing dependencies.
        resplit: The re-split.

    Returns:
        The waits after them.

    """
    final: Waits = {dependent: set(blockers) for dependent, blockers in waits.items()}
    for row in resplit["removedEdges"]:
        final.get(row["dependent"], set()).discard(row["blocker"])
    for row in resplit["addedEdges"]:
        final.setdefault(row["dependent"], set()).add(row["blocker"])
    return final


def _moved_away(loop: Loop, moved: Sequence[MovedWork], waits: Waits) -> bool:
    """Tell whether a re-split opened a loop by moving work instead of adding the dependency.

    Returns:
        True when the consumer's work moved to the producer or to a Task that waits for it, or the
        producer's work moved to the consumer or to a Task the consumer waits for.

    """
    reached: set[str] = _reach(waits, loop["consumer"])
    return any(
        (row["from"] == loop["consumer"] and loop["producer"] in _reach(waits, row["to"]))
        or (row["from"] == loop["producer"] and row["to"] in reached)
        for row in moved
    )


def excused(loops: Sequence[Loop], moved: Sequence[MovedWork], waits: Waits) -> set[Pair]:
    """Name the dependencies a re-split made unneeded.

    Args:
        loops: The loops.
        moved: The work the re-split moved.
        waits: The dependencies after the re-split.

    Returns:
        Each consumer and producer that need no dependency, because the work moved.

    """
    return {(loop["consumer"], loop["producer"]) for loop in loops if _moved_away(loop, moved, waits)}


def needed_edges(loops: Sequence[Loop], resplit: Resplit, waits: Waits) -> dict[str, list[str]]:
    """Name every dependency a re-split writes.

    Args:
        loops: The loops.
        resplit: The re-split.
        waits: The standing dependencies, before it.

    Returns:
        Dependent -> its new blockers: the re-split's own, and each consumer's on its producer
        that moved work does not make unneeded.

    """
    final: Waits = final_waits(waits, resplit)
    free: set[Pair] = excused(loops, resplit["moved"], final)
    pairs: list[Pair] = [
        *((row["dependent"], row["blocker"]) for row in resplit["addedEdges"]),
        *((loop["consumer"], loop["producer"]) for loop in loops if (loop["consumer"], loop["producer"]) not in free),
    ]
    added: dict[str, list[str]] = {}
    for dependent, blocker in pairs:
        named: list[str] = added.setdefault(dependent, [])
        named.extend([blocker] if blocker not in named and blocker not in waits.get(dependent, set()) else [])
    return added


def _cycles(waits: Waits, added: Mapping[str, Sequence[str]]) -> list[str]:
    """Check that no added dependency closes a cycle.

    Returns:
        Each one that does, with its loop.

    """
    final: Waits = {dependent: set(blockers) for dependent, blockers in waits.items()}
    for dependent, blockers in added.items():
        final.setdefault(dependent, set()).update(blockers)
    found: list[tuple[str, str, list[str] | None]] = [
        (dependent, blocker, _path(final, blocker, dependent))
        for dependent, blockers in added.items()
        for blocker in blockers
    ]
    return [
        f"{dependent} waiting for {blocker} closes {' -> '.join(back)}" for dependent, blocker, back in found if back
    ]


def _edge_problems(held: LoopsFile, resplit: Resplit, graph: beadgraph.Graph) -> list[str]:
    """Check the dependencies a re-split removes and adds.

    Returns:
        A removed one that is on no loop, and an added one between beads it may not join.

    """
    on_loops: set[Pair] = {(row["dependent"], row["blocker"]) for loop in held["loops"] for row in loop["edges"]}
    allowed: set[str] = set(held["tasks"])
    return [
        *(
            f"{row['dependent']} waiting for {row['blocker']} is no dependency on the loops"
            for row in resplit["removedEdges"]
            if (row["dependent"], row["blocker"]) not in on_loops
        ),
        *(
            f"{row['dependent']} cannot wait for {row['blocker']}: both must be open Tasks of the loops' Stories"
            for row in resplit["addedEdges"]
            if not {row["dependent"], row["blocker"]} <= allowed or row["dependent"] == row["blocker"]
        ),
        *(
            f"{row['blocker']} is not a Task"
            for row in resplit["addedEdges"]
            if row["blocker"] not in graph.beads or graph.beads[row["blocker"]].kind != "task"
        ),
    ]


def _changed_tasks(resplit: Resplit) -> set[str]:
    return {row["place"].partition(FIELD_SEPARATOR)[0] for row in resplit["changes"]}


def _move_problems(record: Correction, held: LoopsFile, resplit: Resplit, graph: beadgraph.Graph) -> list[str]:
    """Check the work a re-split moves against the text it changes.

    Returns:
        A move that is not between two changed Tasks, a changed Task no move names, and a Task that
        takes work after its build started, unless it waits for this record.

    """
    allowed: set[str] = set(held["tasks"])
    changed: set[str] = _changed_tasks(resplit)
    ends: set[str] = {name for row in resplit["moved"] for name in (row["from"], row["to"])}
    waiting: set[str] = {row["task"] for row in record["waiting"]}
    taking: set[str] = {row["to"] for row in resplit["moved"]}
    return [
        *(
            f"the work moved from {row['from']} to {row['to']} must be between two Tasks it changes"
            for row in resplit["moved"]
            if row["from"] == row["to"] or not {row["from"], row["to"]} <= changed & allowed
        ),
        *(f"{task} changes, and no moved work names it" for task in sorted(changed - ends)),
        *(
            f"{task} cannot take work: its build has started"
            for task in sorted(taking - waiting)
            if task in graph.beads and beadwrite.task_started(graph.beads[task])
        ),
    ]


def resplit_problems(record: Correction, facts: Facts, held: LoopsFile, resplit: Resplit) -> list[str]:
    """Check a re-split against the loops, the tracker and the Tasks' texts.

    Args:
        record: The record whose dependency closes the loops.
        facts: The tracker now.
        held: The loops file.
        resplit: The re-split.

    Returns:
        Each problem; none when its texts fit, it changes only the Tasks it may, every loop is open
        and no dependency it writes closes a cycle.

    """
    try:
        resplit_texts(resplit, held)
    except ValueError as error:
        return [str(error)]
    waits: Waits = waits_of(facts.graph)
    trimmed: Waits = final_waits(waits, {**resplit, "addedEdges": []})
    return [
        *_move_problems(record, held, resplit, facts.graph),
        *_edge_problems(held, resplit, facts.graph),
        *_cycles(trimmed, needed_edges(held["loops"], resplit, waits)),
    ]


def _validated(path: Path, schema: Path) -> dict[str, JsonValue]:
    document: dict[str, JsonValue] = strict_json(path)
    strictschema.validate(document, strict_json(schema), location=schema)
    return document


def _map_check(held: LoopsFile) -> OutputValidator:
    """Build the check of the mapper's judgment: its contract, then exactly one row for each edge on the loops.

    Returns:
        A check that raises ``ValueError`` or ``jsonschema.ValidationError``.

    """
    wanted: list[Pair] = sorted({(row["dependent"], row["blocker"]) for loop in held["loops"] for row in loop["judge"]})

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = _validated(path, MAP_SCHEMA)
        rows: list[MappedEdge] = check_type(document["edges"], list[MappedEdge])
        stated: list[Pair] = sorted((row["dependent"], row["blocker"]) for row in rows)
        if stated != wanted:
            message: str = f"judge each dependency the loops name to judge once, exactly these: {wanted}"
            raise ValueError(message)
        return document

    return check


def _from_map(rows: Sequence[MappedEdge]) -> Resplit:
    """Remove every dependency whose Task consumes nothing from the other, and change no text.

    Returns:
        The re-split.

    """
    removed: list[ReasonedEdge] = [
        {"dependent": row["dependent"], "blocker": row["blocker"], "reason": row["evidence"]}
        for row in rows
        if row["consumes"] is None
    ]
    summary: str = "removed the dependencies on the loops whose Tasks consume nothing from the other"
    return {"changes": [], "moved": [], "removedEdges": removed, "addedEdges": [], "summary": summary}


def loop_mapper(run: StepRun) -> AgentLaunch:
    """Build the session that judges each dependency on a correction's loops.

    Returns:
        The launch. When removing the dependencies that consume nothing opens every loop, that is
        the re-split; otherwise the decomposer re-splits the work.

    """
    path: Path = Path(check_type(run.params()[LOOPS_PARAM], str))
    held: LoopsFile = read_loops(path)
    record: Correction = corrections.read(record_file(run))

    def accept(accepted: StepRun, output: Path) -> Completion:
        rows: list[MappedEdge] = check_type(strict_json(output)["edges"], list[MappedEdge])
        resplit: Resplit = _from_map(rows)
        facts: Facts = read_facts(accepted.tools, MAPPER)
        mapped = file_artifact(LOOP_MAP, output)
        if resplit["removedEdges"] and not resplit_problems(record, facts, held, resplit):
            target: Path = output.with_name("resplit-from-map.json")
            write_json(target, json_object(dict(resplit)))
            return Completion(artifacts=(mapped, file_artifact(RESPLIT, target)))
        plan: StepPlan = {
            "description": "Re-split the work of the Tasks on the loop",
            "purpose": "Each Task needs only what is built before it, so the dependency closes no cycle",
            "agent": DECOMPOSER,
            "inputs": [],
        }
        return Completion(artifacts=(mapped,), add=(StepGroup((NewStep(plan, {LOOPS_PARAM: str(path)}),)),))

    return AgentLaunch(
        output=path.with_name("loop-map.json"),
        validate=_map_check(held),
        outcome="What each dependency on the loop consumes, if anything.",
        accept=accept,
        request=(
            f"Judge each dependency on the loops of {LOOPS} by the edge test: what its dependent "
            "consumes that its blocker provides, or nothing. The whole record, with its evidence, is "
            f"{record_file(run)}."
        ),
        files=((PROBLEM, problem_file(run, record)), (LOOPS, path)),
    )


def resplitter(run: StepRun) -> AgentLaunch:
    """Build the session that moves work between the Tasks on a correction's loops.

    Returns:
        The launch: the re-split as output, checked against the loops, the tracker and the texts.

    """
    path: Path = Path(check_type(run.params()[LOOPS_PARAM], str))
    held: LoopsFile = read_loops(path)
    record: Correction = corrections.read(record_file(run))
    facts: Facts = read_facts(run.tools, DECOMPOSER)
    mapped: JsonValue = latest(run, LOOP_MAP)

    def check(output: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = _validated(output, RESPLIT_SCHEMA)
        problems: list[str] = resplit_problems(record, facts, held, check_type(document, Resplit))
        if problems:
            message: str = "; ".join(problems)
            raise ValueError(message)
        return document

    def accept(_: StepRun, output: Path) -> Completion:
        return Completion(artifacts=(file_artifact(RESPLIT, output),))

    return AgentLaunch(
        output=path.with_name("resplit.json"),
        validate=check,
        outcome="The Tasks' work split so that every dependency is acyclic.",
        accept=accept,
        request=(
            f"Re-split the work of the Tasks on the loops of {LOOPS}, as your assignment for a dependency "
            f"loop says. The whole record, with its evidence, is {record_file(run)}."
        ),
        files=(
            (PROBLEM, problem_file(run, record)),
            (LOOPS, path),
            *(((LOOP_MAP, Path(mapped)),) if isinstance(mapped, str) else ()),
        ),
    )
