"""Keep what the elaboration lane must correct, one file per problem.

The build lane never writes a Task, a specification or a dependency. What it finds missing or wrong
is a correction record, ``corrections/<id>.json`` beside the step journals' folder, and only the
elaboration lane acts on it. The id comes from the record's kind and key, so finding the same
problem again adds to its record and never makes a second one. Only :func:`remove_defunct` deletes
a record: one whose every waiting Task is gone from the tracker and that no Epic can own. The shape
is ``correction-request.schema.json``; every read checks it and that its parts agree.

Every change reads the record again under the folder's lock and replaces the file in one move, so
a writer that dies leaves the earlier record. Readers take no lock.

A problem gets one attempt for each set of relevant inputs (:func:`relevant_inputs`). Every
attempt is kept in the record, so neither a new dispatch nor a restart forgets one:

- :func:`action` says whether a record has anything to run, and :func:`begin` starts it.
- An attempt that was interrupted is unfinished. It is the same attempt: :func:`begin` returns it.
- A failed record runs again only when its relevant inputs are ones no attempt worked from or left
  behind, or once after :func:`release`, which every supervisor start calls.
- A Task recorded as waiting after a result exists needs only its dependency (``apply``).
"""

from __future__ import annotations

import fcntl
import functools
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from operator import itemgetter
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict

# isort: split
import beads_contract
import buildowner
import declaredtasks
import strictschema
from bead_metadata import KEY_REPO_PATH
from matrix_contract import REL_DESCRIBED_BY, EntryId
from matrixstore import ATTR_REPOSITORY, ID_SEPARATOR, Matrix
from matrixtraverse import ATTR_APP, holder
from typeguard import CollectionCheckStrategy, check_type

from .io import JsonValue, json_object, write_json

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence

    import beadgraph
    from bead_metadata import BuildContract
    from jsonschema.protocols import Validator
    from matrix_contract import Entry, Relationship

FOLDER: Final = "corrections"
LOCK_FILE: Final = ".lock"
RECORD_PATTERN: Final = "*.json"
FORMAT_VERSION: Final = 1
ID_LENGTH: Final = 16
SCHEMA: Final[Path] = (
    Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas" / "correction-request.schema.json"
)

type Kind = Literal["edge", "missing-work", "wrong-spec", "release", "repository", "architecture"]
type Status = Literal["open", "done", "failed"]
type Outcome = Literal["done", "failed"]
type Action = Literal["correct", "apply"]


class EdgeKey(TypedDict):
    """One dependency: the Task that waits, and the Task it waits for."""

    consumer: str
    producer: str


class MissingWorkKey(TypedDict):
    """The output nothing builds."""

    repository: str | None
    matrixIds: list[str]
    outputKey: str


class WrongSpecKey(TypedDict):
    """The wrong text of one file."""

    file: str
    textHash: str


class ReleaseKey(TypedDict):
    """The finished code that needs a release Task."""

    repository: str
    tasks: list[str]


class Need(TypedDict):
    """The output an ``edge`` or ``missing-work`` record needs, and how that was found."""

    output: str
    requiredStage: Literal["built", "published"]
    matrixIds: list[str]
    repository: str | None
    statement: str
    evidence: list[str]


class Authority(TypedDict):
    """The exact text that proves other text wrong."""

    path: str
    heading: str
    text: str


class WrongSpecNeed(TypedDict):
    """The text that is wrong, and what proves it."""

    file: str
    wrongText: str
    reason: str
    authority: Authority
    matrixIds: list[str]
    evidence: list[str]


class ReleaseNeed(TypedDict):
    """The release finished code needs."""

    tasks: list[str]
    output: str
    requiredStage: Literal["published"]
    matrixIds: list[str]
    repository: str
    statement: str
    evidence: list[str]


class RepositoryKey(TypedDict):
    """Identify a repository whose creation is unfinished."""

    repository: str


class RepositoryNeed(TypedDict):
    """Describe a repository whose creation is unfinished."""

    epic: str
    repository: str
    matrixIds: list[str]
    statement: str
    evidence: list[str]


class ArchitectureKey(TypedDict):
    """Identify one matrix problem of one Epic's architecture."""

    epic: str
    problem: str


class ArchitectureNeed(TypedDict):
    """Describe a matrix problem the architecture check reports, and the Epic whose architecture corrects it."""

    epic: str
    problem: str
    matrixIds: list[str]
    statement: str
    evidence: list[str]


type Key = EdgeKey | MissingWorkKey | WrongSpecKey | ReleaseKey | RepositoryKey | ArchitectureKey
type AnyNeed = Need | WrongSpecNeed | ReleaseNeed | RepositoryNeed | ArchitectureNeed
WHOLE: Final[frozenset[Kind]] = frozenset({"wrong-spec", "repository", "architecture"})
"""The kinds whose done record serves every Task at once."""


class Waiting(TypedDict):
    """A Task the problem concerns, and whether it waits for the correction."""

    task: str
    story: str
    blocking: bool
    evidence: str
    recordedAt: str


class Attempt(TypedDict):
    """One attempt; unfinished while ``finishedAt`` and ``outcome`` are null."""

    action: Action
    tasks: list[str]
    consumers: list[str]
    inputs: str
    leftInputs: str | None
    startedAt: str
    finishedAt: str | None
    outcome: Outcome | None
    detail: str
    journal: str


class ChangedFile(TypedDict):
    """A file a correction changed, with the SHA-256 of its content before and after."""

    file: str
    before: str | None
    after: str


class RefusedEdge(TypedDict):
    """A dependency a correction refused because it would close a cycle.

    The producer already waits, directly or through other Tasks, for the consumer, so the consumer is
    built first and the work of it that needs the producer's output belongs to the producer.
    """

    consumer: str
    producer: str
    cycle: list[str]


class Result(TypedDict):
    """What a correction wrote, the dependencies it refused, and the waiting Tasks that need nothing more."""

    tasks: list[str]
    stories: list[str]
    edges: list[EdgeKey]
    refused: list[RefusedEdge]
    files: list[ChangedFile]
    documents: list[str]
    served: list[str]


class Carried(TypedDict):
    """Finished output the build lane had already authored for the problem."""

    draftTasks: str | None
    producers: list[str]


class Correction(TypedDict):
    """One correction record."""

    formatVersion: int
    id: str
    createdAt: str
    updatedAt: str
    kind: Kind
    key: Key
    need: AnyNeed
    waiting: list[Waiting]
    status: Status
    releasedAt: str | None
    attempts: list[Attempt]
    result: Result | None
    carried: Carried | None


class TaskState(TypedDict):
    """What one record means for one Task; nothing another waiting Task changes is in it."""

    id: str
    status: Status
    result: str | None


class _Named(TypedDict, total=False):
    """The parts of a key and a need that name Tasks or files, whatever their kind."""

    producer: str
    tasks: list[str]
    file: str
    authority: Authority


class CorrectionError(ValueError):
    """A correction record is unreadable, or a change does not fit its state."""


@dataclass(frozen=True)
class Problem:
    """One problem, with the key that identifies it."""

    kind: Kind
    key: Key
    need: AnyNeed


@dataclass(frozen=True)
class Loaded:
    """Every record of one folder; one that cannot be read costs only itself."""

    records: tuple[Correction, ...]
    unreadable: dict[Path, str]


@dataclass(frozen=True)
class Facts:
    """What relevant inputs are read from, as one caller read it once.

    Attributes:
        graph: The tracker, with descriptions.
        builders: Which Tasks build each matrix entry (``buildowner.builders``).
        matrix: The matrix.
        project: The folder a Task's specification paths are relative to.
        architecture: The folder a document entry's path is relative to.

    """

    graph: beadgraph.Graph
    builders: buildowner.BuilderIndex
    matrix: Matrix
    project: Path
    architecture: Path

    def __post_init__(self) -> None:
        """Refuse a tracker read without descriptions, which would give every Task other inputs.

        Raises:
            ValueError: No record of the graph has a description.

        """
        if self.graph.records and not any(record.get("description") for record in self.graph.records):
            message: str = "relevant inputs need the tracker read with its descriptions"
            raise ValueError(message)

    @functools.cached_property
    def records(self) -> dict[str, dict[str, JsonValue]]:
        """Every tracker record by its bead id."""
        return {str(record.get("id")): record for record in self.graph.records}


def edge(key: EdgeKey, need: Need) -> Problem:
    """Describe a dependency that is missing between two existing Tasks.

    Returns:
        The problem.

    """
    return Problem("edge", key, need)


def missing_work(output_key: str, need: Need) -> Problem:
    """Describe an output nothing builds.

    Args:
        output_key: The output's short kebab-case name, reused from an open record for the same output.
        need: What is needed.

    Returns:
        The problem.

    """
    key: MissingWorkKey = {
        "repository": need["repository"],
        "matrixIds": sorted(set(need["matrixIds"])),
        "outputKey": output_key,
    }
    return Problem("missing-work", key, need)


def wrong_spec(need: WrongSpecNeed) -> Problem:
    """Describe wrong text in one file.

    Returns:
        The problem.

    """
    key: WrongSpecKey = {"file": need["file"], "textHash": _digest(need["wrongText"])}
    return Problem("wrong-spec", key, need)


def release_needed(need: ReleaseNeed) -> Problem:
    """Describe finished code that needs a release Task.

    Returns:
        The problem.

    """
    key: ReleaseKey = {"repository": need["repository"], "tasks": sorted(set(need["tasks"]))}
    return Problem("release", key, need)


def unfinished_repository(need: RepositoryNeed) -> Problem:
    """Describe a repository whose creation is unfinished.

    Args:
        need: The Epic that needs it, its name, and the stacks that name it.

    Returns:
        The problem: one for each repository, whichever Epic or Task finds it.

    """
    key: RepositoryKey = {"repository": need["repository"]}
    return Problem("repository", key, need)


def architecture_problem(need: ArchitectureNeed) -> Problem:
    """Describe a matrix problem an Epic's architecture corrects, found by another Epic's check or by its own.

    The key is the Epic and the problem's sentence, which names the link and the heading, so the
    same problem found again adds to its record and never makes a second one.

    Returns:
        The problem.

    """
    key: ArchitectureKey = {"epic": need["epic"], "problem": need["problem"]}
    return Problem("architecture", key, need)


def waiting(task: str, story: str, evidence: str, *, blocking: bool) -> Waiting:
    """Describe a Task a problem concerns.

    Args:
        task: The Task.
        story: Its Story.
        evidence: The absolute path of what shows the problem in this Task's build.
        blocking: Whether the Task waits for the correction.

    Returns:
        The row, recorded now.

    """
    return {"task": task, "story": story, "blocking": blocking, "evidence": evidence, "recordedAt": _now()}


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hashed(value: object) -> str:
    return _digest(json.dumps(value, sort_keys=True))


def identity(kind: Kind, key: Key) -> str:
    """Name the record of one problem.

    Returns:
        The record's id.

    """
    return _hashed([kind, key])[:ID_LENGTH]


@functools.cache
def _schema() -> dict[str, JsonValue]:
    return json_object(json.loads(SCHEMA.read_text(encoding="utf-8")))


@functools.cache
def _validator() -> Validator:
    return strictschema.validator(_schema(), location=SCHEMA)


def _expected_key(record: Correction) -> Key:
    """Derive the key a record's need gives it.

    Returns:
        The key; an ``edge`` key, and the output's name in a ``missing-work`` key, are stated only there.

    """
    stated: dict[str, JsonValue] = json_object(record["key"])
    match record["kind"]:
        case "edge":
            return record["key"]
        case "missing-work":
            return missing_work(str(stated["outputKey"]), check_type(record["need"], Need)).key
        case "wrong-spec":
            return wrong_spec(check_type(record["need"], WrongSpecNeed)).key
        case "release":
            return release_needed(check_type(record["need"], ReleaseNeed)).key
        case "repository":
            return unfinished_repository(check_type(record["need"], RepositoryNeed)).key
        case "architecture":
            return architecture_problem(check_type(record["need"], ArchitectureNeed)).key


def _status_of(finished: Sequence[Attempt]) -> Status:
    """Derive a record's status from its finished attempts.

    Returns:
        The outcome of the last one; ``open`` when none has finished.

    """
    outcome: Outcome | None = finished[-1]["outcome"] if finished else None
    return "open" if outcome is None else outcome


def _unserved(record: Correction, consumers: Sequence[str]) -> list[str]:
    """Name the given Tasks a record's result does not serve.

    Returns:
        Those Tasks, sorted. A kind that serves every Task at once (:data:`WHOLE`) leaves none.

    """
    if record["kind"] in WHOLE:
        return []
    result: Result | None = record["result"]
    return sorted(set(consumers) - set(result["served"] if result is not None else ()))


def _disagreements(record: Correction) -> list[str]:
    """Find what the parts of a well-formed record say against each other.

    Returns:
        One sentence for each disagreement.

    """
    attempts: list[Attempt] = record["attempts"]
    tasks: list[str] = [row["task"] for row in record["waiting"]]
    last: Attempt | None = attempts[-1] if attempts else None
    ended: bool = last is not None and last["outcome"] == "done"
    checks: tuple[tuple[bool, str], ...] = (
        (record["id"] != identity(record["kind"], record["key"]), "the id is not that of its kind and key"),
        (record["key"] != _expected_key(record), "the key is not the one its need gives"),
        (len(tasks) != len(set(tasks)), "a Task waits more than once"),
        (
            any((attempt["finishedAt"] is None) != (attempt["outcome"] is None) for attempt in attempts),
            "an attempt states only one of finishedAt and outcome",
        ),
        (any(attempt["outcome"] is None for attempt in attempts[:-1]), "an attempt before the last is unfinished"),
        (
            any(not set(attempt["consumers"]) <= set(attempt["tasks"]) for attempt in attempts),
            "an attempt has a consumer outside its Tasks",
        ),
        (record["status"] != _status_of(_finished(record)), "the status is not that of the last finished attempt"),
        (record["status"] == "done" and record["result"] is None, "it is done and has no result"),
        (
            record["status"] == "open" and record["result"] is not None,
            "it has a result and no finished attempt",
        ),
        (
            last is not None and ended and bool(_unserved(record, last["consumers"])),
            "it is done and a Task of its last attempt is not served",
        ),
        (
            record["releasedAt"] is not None and (record["status"] != "failed" or _unfinished(record) is not None),
            "it is released for another attempt and is not a failed record waiting for one",
        ),
    )
    return [problem for wrong, problem in checks if wrong]


def _checked(value: object, path: Path) -> Correction:
    """Check a decoded record.

    Args:
        value: The decoded record.
        path: Its file.

    Returns:
        The typed record.

    Raises:
        CorrectionError: It breaks the schema, its parts disagree, or the file has another name.

    """
    document: JsonValue = check_type(
        value,
        JsonValue,
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    if not _validator().is_valid(document):
        found: list[str] = strictschema.problems(document, _schema(), location=SCHEMA)
        message: str = "\n".join((f"{path} does not satisfy {SCHEMA.name}", *found))
        raise CorrectionError(message)
    record: Correction = check_type(
        value,
        Correction,
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    problems: list[str] = _disagreements(record)
    if path.stem != record["id"]:
        problems.append(f"the file is not named {record['id']}")
    if problems:
        message = f"{path}: {'; '.join(problems)}"
        raise CorrectionError(message)
    return record


def read(path: Path) -> Correction:
    """Read and check one record.

    Args:
        path: The record's file.

    Returns:
        The record.

    Raises:
        CorrectionError: The file cannot be read, is not JSON, or is not a valid record.

    """
    try:
        value: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        message: str = f"the correction record {path} cannot be read: {error}"
        raise CorrectionError(message) from error
    return _checked(value, path)


def load(runs: Path) -> Loaded:
    """Read every record.

    Args:
        runs: The folder that holds the step journals' folder.

    Returns:
        The readable records, oldest first, and why each other one cannot be read.

    """
    records: list[Correction] = []
    unreadable: dict[Path, str] = {}
    for path in sorted((runs / FOLDER).glob(RECORD_PATTERN)):
        try:
            records.append(read(path))
        except CorrectionError as error:
            unreadable[path] = str(error)
    return Loaded(tuple(sorted(records, key=itemgetter("createdAt", "id"))), unreadable)


def path_of(runs: Path, record: Correction) -> Path:
    """Name a record's file.

    Returns:
        The file's path.

    """
    return runs / FOLDER / f"{record['id']}.json"


@contextmanager
def _locked(folder: Path) -> Generator[None]:
    """Hold the one lock every change to the folder's records takes; the system frees it when its holder ends."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOCK_FILE).open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def _save(path: Path, record: Correction) -> Correction:
    """Check a changed record and put it in place of the file. The caller holds the lock.

    Returns:
        The saved record.

    """
    record["updatedAt"] = _now()
    checked: Correction = _checked(record, path)
    write_json(path, json_object(checked))
    return checked


def _merged_rows(held: Sequence[Waiting], row: Waiting) -> list[Waiting]:
    """Add a Task to the rows, or to its own row.

    Returns:
        The rows. A Task's first row keeps its evidence and moment, and once it waits it still does.

    """
    if all(other["task"] != row["task"] for other in held):
        return [*held, row]
    return [
        {**other, "blocking": other["blocking"] or row["blocking"]} if other["task"] == row["task"] else other
        for other in held
    ]


def record_problem(runs: Path, problem: Problem, row: Waiting | None) -> Path:
    """Record a problem in its one record, for a Task when one needs it.

    An existing record keeps its need, status, attempts and result, and gains the Task and the
    evidence it does not hold yet. With nothing to add, its file is left as it is.

    Args:
        runs: The folder that holds the step journals' folder.
        problem: The problem.
        row: The Task it concerns; None only for a ``repository`` problem the elaboration finds.

    Returns:
        The record's file.

    A ``CorrectionError`` means: the problem is not a valid record, or its existing record cannot be read.

    """
    name: str = identity(problem.kind, problem.key)
    path: Path = runs / FOLDER / f"{name}.json"
    with _locked(path.parent):
        if not path.is_file():
            moment: str = _now()
            new: Correction = {
                "formatVersion": FORMAT_VERSION,
                "id": name,
                "createdAt": moment,
                "updatedAt": moment,
                "kind": problem.kind,
                "key": problem.key,
                "need": problem.need,
                "waiting": [] if row is None else [row],
                "status": "open",
                "releasedAt": None,
                "attempts": [],
                "result": None,
                "carried": None,
            }
            _save(path, new)
            return path
        record: Correction = read(path)
        rows: list[Waiting] = record["waiting"] if row is None else _merged_rows(record["waiting"], row)
        evidence: list[str] = list(dict.fromkeys((*record["need"]["evidence"], *problem.need["evidence"])))
        if rows != record["waiting"] or evidence != record["need"]["evidence"]:
            record["waiting"] = rows
            record["need"]["evidence"] = evidence
            _save(path, record)
    return path


def carry(path: Path, draft_tasks: str | None, producers: Sequence[str]) -> Correction:
    """Give a record the output the build lane had already authored for it, so none is authored again.

    Args:
        path: The record's file.
        draft_tasks: The accepted Tasks file, or None.
        producers: The Tasks already written.

    Returns:
        The saved record.

    Raises:
        CorrectionError: The record cannot be read, or an attempt already started.

    """
    with _locked(path.parent):
        record: Correction = read(path)
        if record["attempts"]:
            message: str = f"{path} already has an attempt, so nothing can be carried into it"
            raise CorrectionError(message)
        record["carried"] = {"draftTasks": draft_tasks, "producers": sorted(set(producers))}
        return _save(path, record)


def _named(record: Correction) -> _Named:
    """Read the Tasks and files a record's key and need name.

    Returns:
        The producer or Tasks of the key, and the file and authority of the need.

    """
    values: dict[str, JsonValue] = {**json_object(record["need"]), **json_object(record["key"])}
    return check_type({name: values[name] for name in _Named.__optional_keys__ if name in values}, _Named)


def _closed(graph: beadgraph.Graph, tasks: Sequence[str]) -> dict[str, bool | None]:
    """Read whether each Task is closed.

    Returns:
        Each Task, and None for one the tracker does not hold.

    """
    return {task: graph.beads[task].closed if task in graph.beads else None for task in tasks}


def _task_facts(graph: beadgraph.Graph, held: dict[str, JsonValue] | None) -> dict[str, object] | None:
    """Read what a Task asks for and what it waits on, and nothing its ranking or its build changes.

    Returns:
        Its title, description, criteria and build contract, and whether each Task that blocks it
        is closed; None for one the tracker does not hold. ``buildPrerequisites`` is evidence of the
        blockers, so it is left out.

    """
    if held is None:
        return None
    contract: dict[str, JsonValue] = {
        name: value
        for name, value in json_object(beads_contract.read_contract(held)).items()
        if name != "buildPrerequisites"
    }
    return {
        "content": [held.get("title"), held.get("description"), held.get("acceptance_criteria"), contract],
        "blockers": _closed(graph, sorted(graph.beads[str(held["id"])].blockers)),
    }


def specification_files(held: dict[str, JsonValue], project: Path) -> set[Path]:
    """Name a Task's specification files.

    Args:
        held: The Task's tracker record.
        project: The folder its specification paths are relative to.

    Returns:
        The files of its ``spec_path`` and ``spec_paths`` and the source of its test strategy.

    """
    contract: BuildContract = beads_contract.read_contract(held)
    strategy: JsonValue = (contract.get("testStrategy") or {}).get("source")
    sources: list[str] = [strategy] if isinstance(strategy, str) else []
    stated: list[str] = [*contract.get("specPaths", []), contract.get("specPath", ""), *sources]
    return {project / path.partition("#")[0] for path in stated if path}


def _entry_facts(facts: Facts, name: str) -> dict[str, object] | None:
    """Read who builds a matrix entry, where, and whether its architecture is approved.

    Returns:
        The owner Task and whether it is closed, the repository and the approved mark; None for an
        entry the matrix does not hold.

    """
    found: Entry | None = facts.matrix.find(EntryId(name))
    if found is None:
        return None
    owner: buildowner.Builder | None = buildowner.owner(facts.builders.get(name, []))
    stack: EntryId | None = holder(facts.matrix, found.id)
    return {
        "owner": None if owner is None else _closed(facts.graph, [owner.task]),
        "repository": None if stack is None else facts.matrix.entry(stack).attributes.get(ATTR_REPOSITORY),
        "approved": found.approved,
    }


def _link_facts(matrix: Matrix, name: str) -> dict[str, object] | None:
    """Read a matrix entry's attributes and every relationship at either end of it.

    Returns:
        The attributes, and each relationship's start, kind, end, side and attributes; None for an
        entry the matrix does not hold.

    """
    found: Entry | None = matrix.find(EntryId(name))
    if found is None:
        return None
    links: list[Relationship] = [*matrix.outgoing(found.id), *matrix.incoming(found.id)]
    return {
        "attributes": dict(found.attributes),
        "links": sorted(
            json.dumps([link.start, link.kind, link.end, link.side, dict(link.attributes)], sort_keys=True)
            for link in links
        ),
    }


def _stack_facts(matrix: Matrix, name: str) -> list[object] | None:
    """Read what of a stack decides how its repository is created.

    Returns:
        Its app and repository; None for a stack the matrix does not hold.

    """
    found: Entry | None = matrix.find(EntryId(name))
    return None if found is None else [found.attributes.get(ATTR_APP), found.attributes.get(ATTR_REPOSITORY)]


def _design_documents(facts: Facts, name: str) -> set[Path]:
    """Name the design documents that describe a matrix entry.

    Returns:
        The files of the documents the matrix links to the entry.

    """
    return {
        facts.architecture / link.end.partition(ID_SEPARATOR)[2]
        for link in facts.matrix.outgoing(EntryId(name), (REL_DESCRIBED_BY,))
    }


def _content(path: Path) -> str | None:
    """Hash a file's content.

    Returns:
        The SHA-256 of its bytes; None when there is no such file.

    """
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def repository_clone(graph: beadgraph.Graph, repository: str) -> Path | None:
    """Find a repository's clone by its name, from the repository path its Stories and Tasks record.

    Returns:
        The clone; None when no bead records a path of that name.

    """
    paths: set[str] = {path for bead in graph.beads.values() if (path := bead.metadata.get(KEY_REPO_PATH, ""))}
    return next((Path(path) for path in sorted(paths) if Path(path).name == repository), None)


def publishes(graph: beadgraph.Graph, repository: str) -> bool:
    """Tell whether a repository publishes a package: its integration branch's Taskfile declares ``publish``.

    Returns:
        True when it does; False for a repository no bead records a clone of.

    """
    clone: Path | None = repository_clone(graph, repository)
    return clone is not None and declaredtasks.publishes(clone)


def relevant_inputs(record: Correction, facts: Facts, tasks: Sequence[str] | None = None) -> str:
    """Fingerprint only what can change the outcome of a record's correction.

    It covers the record's need, the waiting Tasks' content and blockers, whether each Task the
    record names is closed, the content of the specification, authority and design files, and for
    each matrix entry its owner Task, repository and approved mark. Evidence and waiting rows grow
    when the same problem is found again, and a Task's priority, scores, notes and claim change
    with no effect on the correction, so none of them is covered; neither is any other bead.
    For a record whose output must be published it also covers whether the repository publishes a
    package, so a repository whose Taskfile gains a ``publish`` task starts a new attempt. For a
    ``repository`` record it covers only the name and each stack's app and repository. For an
    ``architecture`` record it covers only the problem and each named entry's attributes and
    relationships (:func:`_link_facts`), so a changed link or heading starts a new attempt.

    Args:
        record: The record.
        facts: What the inputs are read from.
        tasks: The waiting Tasks to cover; None covers every one.

    Returns:
        The SHA-256 hex digest.

    """
    if record["kind"] == "repository":
        stacks: list[str] = sorted(record["need"]["matrixIds"])
        return _hashed([record["key"], {name: _stack_facts(facts.matrix, name) for name in stacks}])
    if record["kind"] == "architecture":
        named_entries: list[str] = sorted(record["need"]["matrixIds"])
        return _hashed([record["key"], {name: _link_facts(facts.matrix, name) for name in named_entries}])
    covered: list[str] = sorted([row["task"] for row in record["waiting"]] if tasks is None else tasks)
    need: dict[str, JsonValue] = {
        name: value for name, value in json_object(record["need"]).items() if name != "evidence"
    }
    named: _Named = _named(record)
    matrix_ids: list[str] = sorted(record["need"]["matrixIds"])
    stated: set[Path] = {Path(named["file"])} if "file" in named else set()
    authority: set[Path] = {Path(named["authority"]["path"])} if "authority" in named else set()
    files: set[Path] = stated | authority
    files.update(*(specification_files(facts.records.get(task, {}), facts.project) for task in covered))
    files.update(*(_design_documents(facts, name) for name in matrix_ids))
    producers: list[str] = [*named.get("tasks", []), *([named["producer"]] if "producer" in named else [])]
    covers: list[object] = [
        need,
        {task: _task_facts(facts.graph, facts.records.get(task)) for task in covered},
        _closed(facts.graph, producers),
        {str(path): _content(path) for path in files},
        {name: _entry_facts(facts, name) for name in matrix_ids},
    ]
    repository: JsonValue = need.get("repository")
    if need.get("requiredStage") == "published" and isinstance(repository, str):
        covers.append({"publishes": publishes(facts.graph, Path(repository).name)})
    return _hashed(covers)


def _finished(record: Correction) -> list[Attempt]:
    return [attempt for attempt in record["attempts"] if attempt["outcome"] is not None]


def _unfinished(record: Correction) -> Attempt | None:
    return next((attempt for attempt in record["attempts"] if attempt["outcome"] is None), None)


def _consumers(record: Correction) -> list[str]:
    return sorted(row["task"] for row in record["waiting"] if row["blocking"])


def _tried(record: Correction, facts: Facts) -> bool:
    """Tell whether an attempt already worked from the present inputs, or left them behind.

    Each attempt is compared over the Tasks it covered, so a Task recorded later is no new input.

    Returns:
        True when one did.

    """
    return any(
        relevant_inputs(record, facts, attempt["tasks"]) in {attempt["inputs"], attempt["leftInputs"]}
        for attempt in _finished(record)
    )


def _needs_dependency(record: Correction) -> bool:
    """Tell whether a result exists and a Task no attempt covered as waiting still needs its dependency.

    Returns:
        True when one does.

    """
    attempted: set[str] = {task for attempt in _finished(record) for task in attempt["consumers"]}
    later: list[str] = [task for task in _consumers(record) if task not in attempted]
    return record["result"] is not None and bool(_unserved(record, later))


def action(record: Correction, facts: Facts) -> Action | None:
    """Decide what a record has to run.

    Args:
        record: The record.
        facts: What its relevant inputs are read from.

    Returns:
        The action of its unfinished attempt. Else ``correct`` for an open record, and for a failed
        one that was released or whose relevant inputs no attempt has tried. Else ``apply`` when a
        later Task needs only its dependency. Else None: the record is not eligible.

    """
    unfinished: Attempt | None = _unfinished(record)
    if unfinished is not None:
        return unfinished["action"]
    if record["status"] == "open":
        return "correct"
    if record["status"] == "failed" and (record["releasedAt"] is not None or not _tried(record, facts)):
        return "correct"
    return "apply" if _needs_dependency(record) else None


def begin(path: Path, facts: Facts, journal: Path) -> Attempt | None:
    """Start the attempt a record is eligible for, or go on with its unfinished one.

    An interrupted or transient failure finishes no attempt, so the next call returns the same one,
    with the inputs and the journal it started with. Inputs that changed since are new inputs if
    it fails.

    Args:
        path: The record's file.
        facts: What its relevant inputs are read from.
        journal: The absolute path of the correction's journal, for a new attempt.

    Returns:
        The attempt; None when the record is not eligible, which no caller may override.

    A ``CorrectionError`` means: the record cannot be read, or the journal's path is not absolute.

    """
    with _locked(path.parent):
        record: Correction = read(path)
        unfinished: Attempt | None = _unfinished(record)
        chosen: Action | None = action(record, facts)
        if unfinished is not None or chosen is None:
            return unfinished
        attempt: Attempt = {
            "action": chosen,
            "tasks": sorted(row["task"] for row in record["waiting"]),
            "consumers": _consumers(record),
            "inputs": relevant_inputs(record, facts),
            "leftInputs": None,
            "startedAt": _now(),
            "finishedAt": None,
            "outcome": None,
            "detail": "",
            "journal": str(journal),
        }
        record["attempts"].append(attempt)
        record["releasedAt"] = None
        _save(path, record)
        return attempt


def finish(
    path: Path,
    outcome: Outcome,
    detail: str,
    result: Result | None = None,
    left: Facts | None = None,
) -> Correction:
    """Finish a record's attempt and set the record's status to its outcome.

    Finishing it again with the same outcome, after a stop between this write and the caller's
    own, changes nothing.

    Args:
        path: The record's file.
        outcome: ``done`` or ``failed``. An interrupted or transient failure is neither: do not call this.
        detail: What was corrected, or why it failed.
        result: Everything the record's attempts have written; None keeps the result it has.
        left: What the relevant inputs are read from after the attempt's own writes. Give it when a
            failed attempt wrote anything they cover, so its own writes are never new inputs.

    Returns:
        The record.

    Raises:
        CorrectionError: The record cannot be read, no attempt is unfinished, or a done record
            would have no result or leave a Task its attempt covered without its dependency.

    """
    with _locked(path.parent):
        record: Correction = read(path)
        attempt: Attempt | None = _unfinished(record)
        if attempt is None and record["attempts"] and record["status"] == outcome:
            return record
        if attempt is None:
            message: str = f"{path} has no unfinished attempt to finish as {outcome}"
            raise CorrectionError(message)
        attempt["finishedAt"] = _now()
        attempt["outcome"] = outcome
        attempt["detail"] = detail
        attempt["leftInputs"] = None if left is None else relevant_inputs(record, left, attempt["tasks"])
        record["status"] = outcome
        record["result"] = record["result"] if result is None else result
        return _save(path, record)


def release(runs: Path) -> list[Path]:
    """Allow each failed record one more attempt; every supervisor start calls this once.

    A record whose attempt was interrupted is left alone: going on with it is that attempt.

    Args:
        runs: The folder that holds the step journals' folder.

    Returns:
        The released records' files. An unreadable record is left as it is.

    """
    released: list[Path] = []
    with _locked(runs / FOLDER):
        waiting_records: list[Correction] = [
            record for record in load(runs).records if record["status"] == "failed" and _unfinished(record) is None
        ]
        for record in waiting_records:
            record["releasedAt"] = _now()
            path: Path = path_of(runs, record)
            _save(path, record)
            released.append(path)
    return released


def tasks_gone(record: Correction, graph: beadgraph.Graph) -> bool:
    """Tell whether every Task a record waits for is gone from the tracker.

    The graph must hold every tracker record, closed ones included, read by a listing that
    succeeded: a Task it does not hold was not found, which a failed read never says.

    Args:
        record: The record.
        graph: The whole tracker.

    Returns:
        True when the record waits for at least one Task and the tracker holds none of them.

    """
    return bool(record["waiting"]) and all(row["task"] not in graph.beads for row in record["waiting"])


def remove_defunct(path: Path, defunct: Callable[[Correction], bool]) -> bool:
    """Remove a record that nothing can run or wait for, judged again under the folder's lock.

    A record with an unfinished attempt is never removed: going on with it is that attempt.

    Args:
        path: The record's file.
        defunct: Tells whether the record, as read under the lock, is defunct.

    Returns:
        True when the file was removed.

    A ``CorrectionError`` means: the record cannot be read.

    """
    with _locked(path.parent):
        record: Correction = read(path)
        if _unfinished(record) is not None or not defunct(record):
            return False
        path.unlink()
        return True


def settled(record: Correction, task: str) -> bool:
    """Tell whether a Task needs nothing more from a record.

    Each Task is judged by itself, so one whose dependency is in beads never waits for another's.

    Args:
        record: The record.
        task: A Task.

    Returns:
        True when corrected text is in place or the result serves the Task.

    """
    if record["kind"] in WHOLE:
        return record["status"] == "done"
    return not _unserved(record, [task])


def state_for(record: Correction, task: str) -> TaskState:
    """Reduce a record to what it means for one Task, for a hold or a fingerprint to compare.

    Args:
        record: The record.
        task: A Task it lists.

    Returns:
        The record's id; ``done`` when the Task is settled, ``failed`` when the record failed, else
        ``open``; and the hash of the result without other Tasks' dependencies. Attempts, waiting
        rows and evidence are not in it.

    """
    result: Result | None = record["result"]
    own: Result | None = None
    if result is not None:
        own = {
            **result,
            "edges": [row for row in result["edges"] if row["consumer"] == task],
            "refused": [row for row in result["refused"] if row["consumer"] == task],
            "served": [name for name in result["served"] if name == task],
        }
    waits: Status = "failed" if record["status"] == "failed" else "open"
    return {
        "id": record["id"],
        "status": "done" if settled(record, task) else waits,
        "result": None if own is None else _hashed(own),
    }


def states(runs: Path, task: str) -> list[TaskState]:
    """Read what each record that lists a Task means for it.

    Args:
        runs: The folder that holds the step journals' folder.
        task: The Task.

    Returns:
        One state for each such readable record, in id order.

    """
    listing: list[Correction] = [
        record for record in load(runs).records if any(row["task"] == task for row in record["waiting"])
    ]
    return sorted((state_for(record, task) for record in listing), key=itemgetter("id"))


def blocking_records(runs: Path, task: str) -> dict[Path, Correction]:
    """Read the records a Task waits for, settled ones included.

    Args:
        runs: The folder that holds the step journals' folder.
        task: The Task.

    Returns:
        Each readable record with a blocking row of the Task, by its file, in id order.

    """
    found: list[Correction] = [
        record
        for record in load(runs).records
        if any(row["task"] == task and row["blocking"] for row in record["waiting"])
    ]
    return {path_of(runs, record): record for record in sorted(found, key=itemgetter("id"))}


def replacing(runs: Path, records: Iterable[Path], task: str) -> list[Path]:
    """Find the records of wrong text that a Task waits for since the design needed no new work.

    Args:
        runs: The folder that holds the step journals' folder.
        records: The records of missing work; a record that replaces one names it in its evidence.
        task: The Task.

    Returns:
        Their files, in id order.

    """
    names: set[str] = {path.name for path in records}
    return [
        path
        for path, record in blocking_records(runs, task).items()
        if record["kind"] == "wrong-spec" and names & {Path(source).name for source in record["need"]["evidence"]}
    ]


def task_inputs(graph: beadgraph.Graph, task: str, runs: Path, project: Path) -> str:
    """Fingerprint what, outside its worktree, can change the outcome of a Task's suite.

    It covers the Task's content and blockers, the content of its specification files, and each
    settled record the Task waited for. A record that is open or failed changed nothing yet, so
    recording a problem is no new input.

    Args:
        graph: The tracker, with descriptions.
        task: The Task.
        runs: The folder that holds the step journals' folder.
        project: The folder its specification paths are relative to.

    Returns:
        The SHA-256 hex digest.

    """
    held: dict[str, JsonValue] = next((record for record in graph.records if record.get("id") == task), {})
    records: list[Correction] = list(blocking_records(runs, task).values())
    return _hashed(
        [
            _task_facts(graph, held or None),
            {str(path): _content(path) for path in specification_files(held, project)},
            [state_for(record, task) for record in records if settled(record, task)],
        ],
    )


def held_state(
    graph: beadgraph.Graph,
    task: str,
    tasks: Sequence[str],
    files: Sequence[str],
    records: Sequence[str],
) -> str:
    """Fingerprint what a held Task waits to change, its own work left out.

    A failed record lets the Task go on no more than an open one, so one becoming the other is no
    change. A record that cannot be read counts by its content, and a missing file by its absence.

    Args:
        graph: The tracker, with descriptions; the Task, its blockers and ``tasks`` are enough.
        task: The held Task.
        tasks: Other Tasks it waits for.
        files: Its specification files.
        records: The correction records it waits for.

    Returns:
        The SHA-256 hex digest. ``OSError`` propagates when a file cannot be read.

    """
    held: dict[str, JsonValue] | None = next((record for record in graph.records if record.get("id") == task), None)
    return _hashed(
        [
            _task_facts(graph, held),
            _closed(graph, tasks),
            {path: _content(Path(path)) for path in files},
            {path: _held_record(Path(path), task) for path in records},
        ],
    )


def _held_record(path: Path, task: str) -> object:
    try:
        record: Correction = read(path)
    except CorrectionError:
        return _content(path)
    return [settled(record, task), state_for(record, task)["result"]]


def needed(runs: Path, consumer: str) -> list[str]:
    """List the Tasks whose work a Task needs, from its ``edge`` records that are not settled.

    Args:
        runs: The folder that holds the step journals' folder.
        consumer: The Task.

    Returns:
        The producer Tasks, sorted. A settled record's dependency is in the tracker.

    """
    edges: list[EdgeKey] = [
        check_type(record["key"], EdgeKey)
        for record in load(runs).records
        if record["kind"] == "edge" and not settled(record, consumer)
    ]
    return sorted(key["producer"] for key in edges if key["consumer"] == consumer)
