#!/usr/bin/env python3
"""Read the tracker once and normalize it into a graph that sequencing and scoring reason over.

The tracker is read live through `bd`, and only through `bd`. The `.beads/issues.jsonl`
export is never read: `bd` exports only after a state-changing command, at most once per
`export.interval`, and the export can be blocked, so it can lag the tracker by hours.
Every live `bd` command has a timeout. The shared Dolt server takes concurrent writers itself;
the one lock a `bd` call takes is the edge lock around `Writer.write_blocks` (`tool_locks.edge_lock`).
Failures carry structured causes; the orchestrator owns retries of keyed operations.

Two dependency types carry order, one per level. An Epic-to-Epic dependency is a `tracks`
edge: it orders ELABORATION, and `tracks` is non-blocking in beads, so it never removes an
Epic, or anything beneath one, from `bd ready`. A Task-to-Task dependency is a `blocks` edge:
it orders the BUILD, and the driver releases the dependent Task when its blocker is built or
closed (`bd ready` alone waits for the close, which only the owner makes, on acceptance).
`parent-child` also appears in a record's `dependencies`; it is hierarchy and is never read
as a dependency.
"""

from __future__ import annotations

import functools
import json
import math
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Serialized bd transport uses argv without a shell.
import sys
import tempfile
import time
from collections import deque
from collections.abc import Mapping, Sequence  # ruff: ignore[typing-only-standard-library-import] - typeguard @typechecked resolves these at runtime.
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, TypedDict

import contracts

# isort: split
import portfolio_path  # ruff: ignore[unused-import] - Standalone imports need the bundled plugin path before orchestrator imports.

# The bead metadata keys are generated from the beads-contract schema, their one definition.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "beads-contract" / "scripts"))

# isort: split

import beads_contract
from bead_metadata import KEY_SEQ_OWNED_BLOCKERS
from beadcontracts import PlannedWrite
from contracts import JsonObject, JsonValue
from orchestrator.core import handback_contract
from orchestrator.core import tool_locks as locks
from story_dependencies import IDS_QUERY, STORIES_QUERY, full_ids, refusal, story_refusal
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type, typechecked

_ARGUMENT_ERROR: str = "Arguments violate the beadgraph input contract"


#: The `beads-contract` CLI — the one writer of this pipeline's bead metadata. Going
#: through it is what keeps ONE statement of which keys exist and how they merge; a
#: hand-rolled `bd update --metadata` here would be a second, silently divergent one.

#: The dependency type of a Task-to-Task edge: a build prerequisite, met once its blocker is built or closed.
BLOCKS = "blocks"

#: The dependency type of an Epic-to-Epic edge: an elaboration prerequisite. Non-blocking in
#: beads, so it never holds an Epic's Stories or Tasks out of `bd ready`.
TRACKS = "tracks"


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def edge_type(kind: str) -> str:
    """Return the dependency type for an edge onto this issue type.

    Args:
        kind: The issue type of the dependent bead.

    Returns:
        `tracks` for an Epic, `blocks` for everything else.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(kind, str)):
        raise TypeError(_ARGUMENT_ERROR)
    return TRACKS if kind == "epic" else BLOCKS


#: The status only the owner sets, on acceptance; `bd` counts only it as a met blocker.
CLOSED: Final = "closed"
#: An Epic's status when it is released to the pipeline and ready to elaborate.
EPIC_READY: Final = "ready"
#: An Epic's status while its elaboration runs.
EPIC_IN_PROGRESS: Final = "in_progress"
#: An Epic's status once its elaboration has completed.
EPIC_DONE: Final = "done"
#: The Epic statuses the pipeline elaborates.
EPIC_ELABORABLE: Final[frozenset[str]] = frozenset({EPIC_READY, EPIC_IN_PROGRESS})
#: Statuses that mean the bead's work is finished, as blueprint/requirements/pipelines.md "Statuses, and the
#: owner's acceptance" defines them. An edge onto one of these is inert.
FINISHED: Final[frozenset[str]] = frozenset({CLOSED, "built", "deployed", EPIC_DONE})


#: The cause of a failure the beads server or its connection made, not the command.
BD_TIMEOUT: Final[str] = handback_contract.BD_TIMEOUT_CAUSE
#: The cause of a failure another writer's lock made: the command collided, it did not fail.
CONTENTION: Final[str] = handback_contract.CONTENTION_CAUSE
#: The causes a write is made again for.
RETRIED_CAUSES: Final[frozenset[str]] = frozenset({BD_TIMEOUT, CONTENTION})
#: The cause of any other failure.
OTHER_CAUSE: Final[str] = handback_contract.OTHER_CAUSE
#: What `bd` prints when it exits because its Dolt server dropped or refused the connection.
DOLT_CONNECTION_FAILURES: Final[tuple[str, ...]] = (
    "i/o timeout",
    "invalid connection",
    "bad connection",
    "connection refused",
    "failed to open database",
)


class GraphError(RuntimeError):
    """The tracker could not be read, or answered with something unusable.

    `cause` is CONTENTION when acquiring the edge lock timed out or `bd` reported a conflict that
    applied nothing (`beads_contract.LOCK_CONTENTION`, a child id another create took first), BD_TIMEOUT when the
    subprocess timed out or `bd` exited because its Dolt server connection failed
    (DOLT_CONNECTION_FAILURES), and OTHER_CAUSE for other failures.
    """

    def __init__(self, message: str, cause: str = OTHER_CAUSE) -> None:
        """Keep the message and the cause.

        Args:
            message: What failed.
            cause: CONTENTION, BD_TIMEOUT or OTHER_CAUSE.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(message, str)) or not (isinstance(cause, str)):
            raise TypeError(_ARGUMENT_ERROR)
        super().__init__(message)
        self.cause: str = cause


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
@dataclass(frozen=True)
class Bead:
    """One tracker record, reduced to the fields sequencing reasons about."""

    id: str
    title: str
    kind: str
    status: str
    parent: str | None
    metadata: dict[str, str]
    blockers: tuple[str, ...]
    tracked: tuple[str, ...] = ()
    description: str = ""

    @property
    def closed(self) -> bool:
        """Whether the bead's work is finished: it is closed, built, deployed or done (``FINISHED``)."""
        return self.status in FINISHED

    @property
    def depends_on(self) -> tuple[str, ...]:
        """The beads this one depends on, read from the edge type its level is stored as.

        An Epic's dependencies are its `tracks` edges; every other bead's are its `blocks`
        edges.
        """
        return self.tracked if edge_type(self.kind) == TRACKS else self.blockers

    @property
    def owned_blockers(self) -> tuple[str, ...]:
        """The Epic edges on this bead that this system created, per its own record."""
        return tuple(split_ids(self.metadata.get(KEY_SEQ_OWNED_BLOCKERS, "")))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
@dataclass
class Graph:
    """Every bead in the tracker, indexed, plus the source it was read from."""

    beads: dict[str, Bead]
    source: str
    records: list[JsonObject] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def of_kind(self, *kinds: str) -> list[Bead]:
        """Select beads of the given issue types.

        Returns:
            Matching beads in id order.

        """
        wanted: set[str] = set(kinds)
        return [b for _, b in sorted(self.beads.items()) if b.kind in wanted]

    def ancestors(self, bead_id: str) -> list[Bead]:
        """Walk the parent chain, stopping at a cycle.

        Returns:
            Ancestors nearest first.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(bead_id, str)):
            raise TypeError(_ARGUMENT_ERROR)
        chain: list[Bead] = []
        seen: set[str] = {bead_id}
        current: Bead | None = self.beads.get(bead_id)
        while current is not None and current.parent:
            if current.parent in seen:
                break
            seen.add(current.parent)
            parent: Bead | None = self.beads.get(current.parent)
            if parent is None:
                break
            chain.append(parent)
            current = parent
        return chain

    def epic_of(self, bead_id: str) -> Bead | None:
        """Find the nearest Epic above a bead.

        Returns:
            The closest Epic ancestor, or None.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        ancestor: Bead
        if not (isinstance(bead_id, str)):
            raise TypeError(_ARGUMENT_ERROR)
        for ancestor in self.ancestors(bead_id):
            if ancestor.kind == "epic":
                return ancestor
        return None

    def descendants(self, bead_id: str) -> list[Bead]:
        """Find every descendant at any depth.

        Returns:
            Descendants in id order.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        bead: Bead
        if not (isinstance(bead_id, str)):
            raise TypeError(_ARGUMENT_ERROR)
        children: dict[str, list[Bead]] = {}
        for bead in self.beads.values():
            if bead.parent:
                children.setdefault(bead.parent, []).append(bead)
        out: list[Bead] = []
        stack: list[Bead] = list(children.get(bead_id, []))
        seen: set[str] = set()
        while stack:
            bead = stack.pop()
            if bead.id in seen:
                continue
            seen.add(bead.id)
            out.append(bead)
            stack.extend(children.get(bead.id, []))
        return sorted(out, key=lambda b: b.id)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def split_ids(raw: str) -> list[str]:
    """Parse a comma-separated bead-id list.

    Returns:
        Nonempty stripped bead identifiers.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(raw, str)):
        raise TypeError(_ARGUMENT_ERROR)
    return [part.strip() for part in raw.split(",") if part.strip()]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def join_ids(ids: list[str] | set[str] | tuple[str, ...]) -> str:
    """Render identifiers in the comma-separated metadata form.

    Returns:
        Sorted unique identifiers separated by commas.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not isinstance(ids, (list, set, tuple)):
        raise TypeError(_ARGUMENT_ERROR)
    return ",".join(sorted(set(ids)))


#: Every edge that makes a bead wait for another: its own blockers and its parent.
BLOCKING_EDGES_QUERY: Final[str] = (
    "SELECT issue_id AS waiting, depends_on_issue_id AS waited FROM dependencies "
    "WHERE type IN ('blocks', 'parent-child') AND depends_on_issue_id IS NOT NULL"
)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def blocking_edges(repo: Path | None) -> dict[str, set[str]]:
    """Read every blocking edge the tracker holds in one query.

    Returns:
        Bead id -> the ids it waits for.

    Raises:
        GraphError: The query failed or returned no rows list.

    """
    message: str
    rows: JsonValue = _bd_json(["--readonly", "sql", "--json", BLOCKING_EDGES_QUERY], repo)
    if not isinstance(rows, list):
        message = f"{BLOCKING_EDGES_QUERY} returned {type(rows).__name__}, not rows"
        raise GraphError(message, OTHER_CAUSE)
    waits: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            message = f"{BLOCKING_EDGES_QUERY} returned a row that is not an object"
            raise GraphError(message, OTHER_CAUSE)
        waits.setdefault(str(row["waiting"]), set()).add(str(row["waited"]))
    return waits


def _stories_among(named: set[str], repo: Path | None) -> set[str]:
    """Read which of the given beads are Stories.

    Args:
        named: The bead ids; at least one.
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.

    Returns:
        The ones that are Stories.

    """

    def lookup(name: str) -> str:
        rows: JsonValue = _bd_json(["--readonly", "show", name, "--json"], repo)
        row: JsonValue = rows[0] if isinstance(rows, list) and rows else rows
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            message: str = f"`bd` finds no bead {name}"
            raise GraphError(message, OTHER_CAUSE)
        return str(row["id"])

    return full_ids(named, _ids(IDS_QUERY, repo), lookup) & _ids(STORIES_QUERY, repo)


def _ids(query: str, repo: Path | None) -> set[str]:
    """Run one read-only query that selects bead ids.

    Returns:
        The ids.

    Raises:
        GraphError: The tracker could not be read.

    """
    rows: JsonValue = _bd_json(["--readonly", "sql", "--json", query], repo)
    if not isinstance(rows, list):
        message: str = f"{query} returned {type(rows).__name__}, not rows"
        raise GraphError(message, OTHER_CAUSE)
    return {str(row["id"]) for row in rows if isinstance(row, dict)}


def _refuse_story_command(args: list[str], stdin: str | None, repo: Path | None) -> None:
    """Refuse a `bd` command that would give a Story a dependency, whatever type of edge it adds.

    Args:
        args: The `bd` arguments.
        stdin: The text the command reads on its standard input, or None.
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.

    Raises:
        GraphError: The command would add such an edge, or the tracker's Stories could not be read.

    """
    refused: str = refusal(args, stdin or "", lambda named: _stories_among(named, repo))
    if refused:
        raise GraphError(refused, OTHER_CAUSE)


def _refuse_story_edges(added: Mapping[str, list[str]], repo: Path | None) -> None:
    """Refuse edges either end of which is a Story; only Epics and Tasks have dependencies.

    Args:
        added: Dependent bead -> the beads it comes to wait for.
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.

    Raises:
        GraphError: An edge names a Story.

    """
    named: set[str] = {*added, *(blocker for blockers in added.values() for blocker in blockers)}
    if not named:
        return
    refused: str = story_refusal(_stories_among(named, repo))
    if refused:
        raise GraphError(refused, OTHER_CAUSE)


@functools.cache
def _central() -> Path | None:
    """Resolve the central repository or use the working directory.

    The repository comes from `beads_contract.central_repo`, which reads the environment
    variable the pipeline-contracts skill defines as `CONTROL_REPO_ENV`.

    Returns:
        The repository, or None.

    """
    central: str = beads_contract.central_repo("")
    return Path(central) if central else None


#: central repository -> {fleet-filed bead id: the repository it was filed in}.
_HOMES: dict[str, dict[str, str]] = {}


def _target(args: list[str], repo: Path | None) -> Path | None:
    """Resolve the repository for a `bd` command by the beads-contract rule.

    Every command runs against the central database (`repo`, else the `CONTROL_REPO_ENV` repository),
    except a write to a bead filed in a fleet repository's own database, which runs there:
    the one-way fleet sync would copy the fleet copy back over a central edit.

    Args:
        args: The `bd` arguments.
        repo: The central repository the caller named, or None.

    Returns:
        The repository, or None for the working directory.

    """
    rows: int | float | str | list[JsonValue] | dict[str, JsonValue] | None
    central: Path | None = repo if repo is not None else _central()
    bead_id: str = beads_contract.bead_operand(args)
    if not bead_id or beads_contract.is_read(args):
        return central
    key: str = str(central or "")
    if key not in _HOMES:
        rows = _bd_json(["--readonly", "sql", "--json", beads_contract.FLEET_QUERY], central)
        _HOMES[key] = beads_contract.fleet_homes(rows, key)
    home: str | None = _HOMES[key].get(bead_id)
    return Path(home) if home else central


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def run_bd(args: list[str], repo: Path | None, stdin: str | None = None) -> str:
    """Make one bounded bd call with a cause from structured facts.

    A command the workspace gate refused (beads_contract.MAINTENANCE_GATE, judged on stdout and
    stderr) never ran, so it is run again after each pause in beads_contract.MAINTENANCE_BACKOFF.
    A conflict that applied nothing (a lock or transaction conflict the server reported, or a child
    id another create took first) fails with CONTENTION, and the orchestrator retries the enclosing
    keyed operation, which rereads existing beads. No other command output is interpreted to guess
    whether a failed write is safe to repeat.

    Returns:
        The command stdout.

    Raises:
        TypeError: An argument violates the declared input contract.
        GraphError: The process or tracker command failed.

    """
    if (
        not (isinstance(args, list))
        or not (isinstance(repo, Path) or repo is None)
        or not (isinstance(stdin, str) or stdin is None)
    ):
        raise TypeError(_ARGUMENT_ERROR)
    command: list[str] = ["bd", *args]
    where: Path | None = _target(args, repo)
    if where is not None:
        command += ["-C", str(where)]

    for pause in (*beads_contract.MAINTENANCE_BACKOFF, None):
        done: subprocess.CompletedProcess[str] = _attempt_bd(command, stdin)
        if not done.returncode:
            return done.stdout
        msg: str = f"`{' '.join(command)}` exited {done.returncode}: {done.stdout} {done.stderr}"
        printed: str = f"{done.stdout}\n{done.stderr}"
        if beads_contract.MAINTENANCE_GATE.search(printed):
            holder: str = beads_contract.gate_holder(printed)
            if pause is None:
                msg += f" ({holder} held the workspace gate for {sum(beads_contract.MAINTENANCE_BACKOFF)}s)"
                raise GraphError(msg, CONTENTION)
            sys.stderr.write(
                f"[beadgraph] waiting for {holder}; retrying in {pause}s because {beads_contract.MAINTENANCE_REASON}\n",
            )
            time.sleep(pause)
            continue
        if beads_contract.LOCK_CONTENTION.search(printed) or _child_id_taken(args, printed):
            raise GraphError(msg, CONTENTION)
        dropped: bool = any(failure in printed.lower() for failure in DOLT_CONNECTION_FAILURES)
        raise GraphError(msg, BD_TIMEOUT if dropped else OTHER_CAUSE)
    unreached: str = f"`{' '.join(command)}` was never run"
    raise GraphError(unreached)


def _child_id_taken(args: list[str], printed: str) -> bool:
    """Whether `bd create --parent` lost the race for the child id it chose.

    `bd` reads the parent's highest child number and inserts the next one; a create under the same
    parent committed in between makes the insert fail with `already exists` and nothing is created,
    so the keyed operation that rereads the children and creates again is safe to repeat.

    Returns:
        True for that collision.

    """
    return bool(args) and args[0] == "create" and "--parent" in args and "already exists" in printed


def _attempt_bd(command: list[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
    """Run one `bd` process with its timeout.

    Returns:
        The finished process.

    Raises:
        GraphError: The process start or its timeout failed.

    """
    try:
        return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - bd argv and separate repository argument; shell disabled.
            command,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=locks.seconds("ATW_BD_TIMEOUT", 180),
        )
    except subprocess.TimeoutExpired as exc:
        raise GraphError(str(exc), BD_TIMEOUT) from exc
    except (OSError, ValueError) as exc:
        raise GraphError(str(exc), OTHER_CAUSE) from exc


def _bd_json(args: list[str], repo: Path | None) -> JsonValue:
    """Run a read-only `bd` command and parse its JSON stdout.

    A failed read raises its structured cause to the caller, which owns retry policy.

    Args:
        args: The `bd` arguments.
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.

    Returns:
        The parsed stdout.

    Raises:
        GraphError: `bd` failed or printed no JSON.

    """
    out: str = run_bd(args, repo)
    try:
        value: JsonValue = json.loads(out or "null")
    except json.JSONDecodeError as exc:
        msg: str = f"`bd {' '.join(args)}` printed no JSON: {exc}: {out.strip()[:400]}"
        raise GraphError(msg) from exc
    return value


def _records(payload: JsonValue) -> list[JsonObject]:
    """Check the shape of what `bd list --json` printed, the one check of `bd` output at entry.

    Args:
        payload: The parsed stdout.

    Returns:
        The records.

    Raises:
        GraphError: The output is not an array of objects.

    """
    if not isinstance(payload, list):
        msg: str = "`bd list --json` did not return an array"
        raise GraphError(msg)
    records: list[JsonObject] = [record for record in payload if isinstance(record, dict)]
    if len(records) != len(payload):
        not_objects: str = "`bd list --json` returned an entry that is not an object"
        raise GraphError(not_objects)
    return records


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def now_iso() -> str:
    """Format the current instant in UTC.

    Returns:
        The ISO 8601 timestamp to the second.

    """
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def same_value(stored: JsonValue, wanted: str) -> bool:
    """Whether a value read back from the tracker is the value that was written.

    `bd` hands numbers back as JSON numbers, so `3.00` returns as `3`; two values that
    parse to the same number are the same value. It hands a JSON object or list back
    parsed, so two values that both parse as the same object or list are the same value.

    Args:
        stored: The value the read-back reported.
        wanted: The value written.

    Returns:
        True when the read-back holds the written value.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(wanted, str)):
        raise TypeError(_ARGUMENT_ERROR)
    structured: contracts.JsonObject | list[contracts.JsonValue] | None = _structured(stored)
    if structured is not None:
        return structured == _structured(wanted)
    # `bd` hands a `true`/`false` value back as a JSON boolean.
    if isinstance(stored, bool):
        return str(stored).lower() == wanted.strip().lower()
    text: str = "" if stored is None else str(stored)
    if text == wanted:
        return True
    try:
        return math.isclose(float(text), float(wanted), rel_tol=0.0, abs_tol=0.0)
    except ValueError:
        return False


def _structured(value: JsonValue) -> JsonObject | list[JsonValue] | None:
    """Parse a value as a JSON object or list when possible.

    Args:
        value: A parsed object or list, or a string that may hold one.

    Returns:
        The object or list, or None.

    """
    if isinstance(value, (dict, list)):
        checked: JsonObject | list[JsonValue] = check_type(
            value,
            JsonObject | list[JsonValue],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        )
        return checked
    if not isinstance(value, str):
        return None
    try:
        parsed: object = json.loads(value)
    except ValueError:
        return None
    return (
        check_type(parsed, JsonObject | list[JsonValue], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        if isinstance(parsed, (dict, list))
        else None
    )


def _metadata_text(value: JsonValue) -> str:
    """Render a metadata value as the string a Bead holds.

    Args:
        value: The value as `bd` returned it.

    Returns:
        An object or list as compact JSON with sorted keys; a string unchanged; anything
        else as `str`.

    """
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return value if isinstance(value, str) else str(value)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def write_metadata(bead_id: str, pairs: dict[str, str], repo: Path | None) -> None:
    """Write pipeline metadata through the beads-contract functions and the shared transport.

    Args:
        bead_id: The bead to write.
        pairs: The keys and values to merge onto its metadata.
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.

    Raises:
        TypeError: An argument violates the declared input contract.
        GraphError: The contract refused the write or the shared bd transport failed.

    """
    if not (isinstance(bead_id, str)) or not (isinstance(pairs, dict)) or not (isinstance(repo, Path) or repo is None):
        raise TypeError(_ARGUMENT_ERROR)

    class LockedReader(beads_contract.Reader):
        """Describe the locked reader wire record."""

        def _bd(self, args: list[str], repo: str | None = None, stdin: str | None = None) -> str:
            where: str = self.route(args) if repo is None else repo
            return run_bd(args, Path(where) if where else None, stdin)

    reader: LockedReader = LockedReader(str(repo) if repo else "")
    try:
        beads_contract.metadata(reader, bead_id, "set", [f"{key}={value}" for key, value in pairs.items()])
    except (beads_contract.ContractError, beads_contract.BeadsError) as exc:
        raise GraphError(str(exc)) from exc


#: The `bd` request that adds many edges in one transaction after one plain read of the tables.
_BULK_DEP_ADD: Final[tuple[str, ...]] = ("dep", "add", "--file", "-", "--no-cycle-check")


def _removal_lines(removed: Sequence[tuple[str, str]]) -> str:
    """Render edge removals as the lines `bd batch` reads, applied in one transaction.

    Args:
        removed: The `(dependent, blocker)` edges to remove.

    Returns:
        One `dep remove` line per edge.

    """
    return "".join(f"dep remove {bead_id} {blocker}\n" for bead_id, blocker in removed)


def _dep_lines(edges: Mapping[str, list[str]]) -> str:
    """Render edges as the lines `bd dep add --file -` reads.

    Args:
        edges: Dependent bead -> the beads it waits for.

    Returns:
        One JSON line per `blocks` edge.

    """
    return "".join(
        json.dumps({"from": bead_id, "to": blocker, "type": BLOCKS}) + "\n"
        for bead_id, blockers in edges.items()
        for blocker in blockers
    )


class SkippedCycle(TypedDict):
    """One `blocks` edge left unwritten because it would close a dependency cycle.

    Attributes:
        dependent: The bead that would have waited.
        blocker: The bead it would have waited for.
        cycle: The loop the edge would close, as bead ids: the dependent, the blocker, the existing
            path from the blocker back to the dependent, and the dependent again.

    """

    dependent: str
    blocker: str
    cycle: list[str]


def _path(waits: dict[str, set[str]], start: str, goal: str) -> list[str] | None:
    """Find a shortest chain of waits from `start` to `goal`.

    Returns:
        The bead ids from `start` to `goal`, both included, or None when `start` never reaches `goal`.

    """
    came: dict[str, str] = {start: start}
    queue: deque[str] = deque([start])
    while queue:
        current: str = queue.popleft()
        if current == goal:
            chain: list[str] = [goal]
            while chain[-1] != start:
                chain.append(came[chain[-1]])
            return chain[::-1]
        for nxt in sorted(waits.get(current, set()) - came.keys()):
            came[nxt] = current
            queue.append(nxt)
    return None


def _admit_edges(
    waits: dict[str, set[str]],
    bead_id: str,
    blockers: list[str],
    *,
    skip_cycles: bool,
) -> tuple[list[str], list[SkippedCycle]]:
    """Add a bead's new edges to the waits, leaving out or refusing each one that closes a cycle.

    Args:
        waits: Bead id -> the ids it waits for; changed in place.
        bead_id: The dependent bead.
        blockers: The beads it comes to wait for.
        skip_cycles: True to leave a cycle-closing edge out and go on; False to refuse it.

    Returns:
        The blockers whose edges are written, and each edge left out with the loop it would close.

    Raises:
        GraphError: An edge would close a cycle and `skip_cycles` is False.

    """
    kept: list[str] = []
    skipped: list[SkippedCycle] = []
    for blocker in blockers:
        back: list[str] | None = [blocker] if blocker == bead_id else _path(waits, blocker, bead_id)
        if back is None:
            waits.setdefault(bead_id, set()).add(blocker)
            kept.append(blocker)
            continue
        if not skip_cycles:
            message: str = f"blocks edge {bead_id} -> {blocker} would close a dependency cycle"
            raise GraphError(message, OTHER_CAUSE)
        skipped.append({"dependent": bead_id, "blocker": blocker, "cycle": [bead_id, *back]})
    return kept, skipped


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
@dataclass
class Writer:
    """The one path for tracker writes; a dry-run writer records each write instead.

    Attributes:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        dry_run: True to record each write in `planned` and change nothing.
        planned: The writes a dry run would have made, in order.
        skip_cycles: True to leave out each `blocks` edge that would close a dependency cycle and
            write the others; False to refuse the whole write.
        skipped_cycles: Each edge this writer left out, with the loop it would close.

    """

    repo: Path | None
    dry_run: bool = False
    planned: list[PlannedWrite] = field(default_factory=list)
    skip_cycles: bool = False
    skipped_cycles: list[SkippedCycle] = field(default_factory=list)

    def bd(self, args: list[str], stdin: str | None = None) -> None:
        """Run a `bd` command that changes the tracker, or record it in a dry run.

        A command that would give a Story a dependency is refused with `GraphError`, unrun.

        Args:
            args: The `bd` arguments.
            stdin: The text the command reads on its standard input, or None.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(args, list)) or not (isinstance(stdin, str) or stdin is None):
            raise TypeError(_ARGUMENT_ERROR)
        if self.dry_run:
            self.planned.append({"op": "bd", "args": list(args), "stdin": stdin})
            return
        _refuse_story_command(args, stdin, self.repo)
        run_bd(args, self.repo, stdin)

    def create(self, args: list[str], key: str) -> str:
        """Run a `bd create`, or record it in a dry run.

        Args:
            args: The `bd create` arguments.
            key: The name a dry run gives the bead it would create.

        Returns:
            The new bead's id, or `(new:<key>)` in a dry run.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(args, list)) or not (isinstance(key, str)):
            raise TypeError(_ARGUMENT_ERROR)
        if self.dry_run:
            self.planned.append({"op": "bd", "args": list(args)})
            return f"(new:{key})"
        _refuse_story_command(args, None, self.repo)
        return run_bd(args, self.repo).strip().splitlines()[-1].strip()

    def add_blocks(self, bead_id: str, blockers: list[str]) -> None:
        """Make one bead blocked by each blocker, or record the edges in a dry run.

        Args:
            bead_id: The dependent bead.
            blockers: The beads it waits for, in order.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(bead_id, str)) or not (isinstance(blockers, list)):
            raise TypeError(_ARGUMENT_ERROR)
        self.write_blocks({bead_id: blockers})

    def write_blocks(self, added: Mapping[str, list[str]], removed: Sequence[tuple[str, str]] = ()) -> None:
        """Add and remove the `blocks` edges of many beads at once, or record them in a dry run.

        The cycle check runs here, over every blocking edge the tracker holds, read once, less the
        edges removed. An edge that would close a cycle refuses the whole write, or, with
        `skip_cycles`, is left out and recorded in `skipped_cycles` while every other edge is
        written. The removals then run in one `bd batch` transaction, and the edges are added
        in one `bd dep add --file - --no-cycle-check` request, each per database the beads were
        filed in. Only the bulk form skips the tracker's
        per-edge check: a positional `bd dep add` runs it whatever its flags, and that recursive
        query outgrows the database client's read timeout once the graph is dense, so it fails with
        `i/o timeout`. The read, the check and the writes hold the edge lock
        (`tool_locks.edge_lock`) once, so two processes cannot each add an edge that is safe alone
        and close a cycle together.

        Args:
            added: Dependent bead -> the beads it comes to wait for.
            removed: The `(dependent, blocker)` edges to remove.

        Raises:
            GraphError: An edge names a Story, an edge would close a cycle while `skip_cycles` is
                False, or the edge lock stayed held past its wait; no edge is added or removed.

        """
        wanted: dict[str, list[str]] = {bead_id: blockers for bead_id, blockers in added.items() if blockers}
        if not wanted and not removed:
            return
        if self.dry_run:
            if removed:
                self.planned.append({"op": "bd", "args": ["batch"], "stdin": _removal_lines(removed)})
            if wanted:
                self.planned.append({"op": "bd", "args": list(_BULK_DEP_ADD), "stdin": _dep_lines(wanted)})
            return
        try:
            with locks.edge_lock(f"bd dep add for {len(wanted)} beads, bd dep remove {len(removed)} edges"):
                self._write_acyclic(wanted, removed)
        except locks.LockTimeoutError as exc:
            raise GraphError(str(exc), CONTENTION) from exc

    def _write_acyclic(self, added: dict[str, list[str]], removed: Sequence[tuple[str, str]]) -> None:
        """Refuse a Story's edge, leave out or refuse one that closes a cycle, then make the changes.

        An edge that names a Story refuses the whole write, whatever `skip_cycles` says; a removal
        is always allowed. The caller holds the edge lock. Each bead's edges go to the database it was filed in.

        Args:
            added: Dependent bead -> the beads it comes to wait for; none is empty.
            removed: The `(dependent, blocker)` edges to remove.

        """
        _refuse_story_edges(added, self.repo)
        waits: dict[str, set[str]] = blocking_edges(self.repo)
        for bead_id, blocker in removed:
            waits.get(bead_id, set()).discard(blocker)
        admitted: dict[str, list[str]] = {}
        for bead_id, blockers in added.items():
            kept, skipped = _admit_edges(waits, bead_id, blockers, skip_cycles=self.skip_cycles)
            self.skipped_cycles.extend(skipped)
            if kept:
                admitted[bead_id] = kept
        dropped: dict[Path | None, list[tuple[str, str]]] = {}
        for bead_id, blocker in removed:
            dropped.setdefault(_target(["dep", "remove", bead_id], self.repo), []).append((bead_id, blocker))
        for home, pairs in dropped.items():
            run_bd(["batch"], home, stdin=_removal_lines(pairs))
        homes: dict[Path | None, dict[str, list[str]]] = {}
        for bead_id, blockers in admitted.items():
            homes.setdefault(_target(["dep", "add", bead_id], self.repo), {})[bead_id] = blockers
        for home, edges in homes.items():
            run_bd(list(_BULK_DEP_ADD), home, stdin=_dep_lines(edges))

    def create_many(self, nodes: list[JsonObject]) -> dict[str, str]:
        """Create many beads in one `bd create --graph` transaction, or record it in a dry run.

        Each node is a `bd create --graph` plan node keyed by `key`; the plan carries no edges.
        The transaction creates every bead or none, so a failed request leaves nothing to repair
        and the keyed operation that rereads the tracker can run again.

        Args:
            nodes: The plan nodes, each with a distinct `key`.

        Returns:
            Node key -> the new bead's id, or `(new:<key>)` in a dry run; empty for no node.

        Raises:
            TypeError: An argument violates the declared input contract.
            GraphError: `bd` failed, or did not name a bead for every node.

        """
        if not isinstance(nodes, list):
            raise TypeError(_ARGUMENT_ERROR)
        keys: list[str] = [str(node["key"]) for node in nodes]
        if not nodes:
            return {}
        plan: str = json.dumps({"nodes": nodes})
        if self.dry_run:
            self.planned.append({"op": "bd", "args": ["create", "--json", "--graph", "-"], "stdin": plan})
            return {key: f"(new:{key})" for key in keys}
        with tempfile.TemporaryDirectory(prefix="bd-graph-") as held:
            path: Path = Path(held) / "plan.json"
            path.write_text(plan, encoding="utf-8")
            printed: str = run_bd(["create", "--json", "--graph", str(path)], self.repo)
        try:
            ids: dict[str, str] = check_type(json.loads(printed)["ids"], dict[str, str])
        except (json.JSONDecodeError, KeyError, TypeError, TypeCheckError) as exc:
            message: str = f"`bd create --graph` printed no ids: {exc}: {printed.strip()[:400]}"
            raise GraphError(message) from exc
        missing: list[str] = [key for key in keys if key not in ids]
        if missing:
            message = f"`bd create --graph` named no bead for {', '.join(missing)}"
            raise GraphError(message)
        return ids

    def metadata(self, bead_id: str, pairs: dict[str, str]) -> None:
        """Write pipeline metadata onto one bead, or record it in a dry run.

        Args:
            bead_id: The bead to write.
            pairs: The keys and values to merge onto its metadata.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(bead_id, str)) or not (isinstance(pairs, dict)):
            raise TypeError(_ARGUMENT_ERROR)
        if self.dry_run:
            self.planned.append({"op": "metadata", "id": bead_id, "set": dict(pairs)})
            return
        write_metadata(bead_id, pairs, self.repo)

    def status(self, bead_id: str, status: str) -> None:
        """Set one bead's beads status, or record it in a dry run.

        `bd` refuses a status of the done category while the bead has open children, so an Epic's
        `done` is forced: it sets no closed time and changes no child.

        Args:
            bead_id: The bead to write.
            status: The status it takes.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(bead_id, str)) or not (isinstance(status, str)):
            raise TypeError(_ARGUMENT_ERROR)
        self.bd(["update", bead_id, "--status", status, *(["--force"] if status == EPIC_DONE else [])])


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def fingerprints(records: list[JsonObject]) -> dict[str, str]:
    """Compute every record fingerprint through the shared contract.

    The records are handed over rather than re-fetched, so the fingerprint is taken over
    exactly the sweep the caller reasons about.

    Args:
        records: Tracker records as `bd list --json` returned them, descriptions included.

    Returns:
        Bead id -> content fingerprint.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(records, list)):
        raise TypeError(_ARGUMENT_ERROR)
    latest: dict[str, dict[str, contracts.JsonValue]] = {str(record.get("id") or ""): record for record in records}
    return {
        bead_id: beads_contract.fingerprint_of(bead_id, record)["fingerprint"] for bead_id, record in latest.items()
    }


def _records_from_bd(repo: Path | None, *, with_description: bool) -> list[JsonObject]:
    """Read every issue, including closed ones.

    Returns:
        The tracker records.

    """
    args: list[str] = ["list", "--all", "--json", "-n", "0", "--readonly"]
    if not with_description:
        args.append("--brief")
    return _records(_bd_json(args, repo))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def children(repo: Path | None, parent: str, kind: str) -> list[JsonObject]:
    """Return every record of one issue type directly under a parent, from one `bd list` call.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        parent: The parent id.
        kind: The issue type.

    Returns:
        The records, closed ones included, as `bd list --json` returns them.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(repo, Path) or repo is None) or not (isinstance(parent, str)) or not (isinstance(kind, str)):
        raise TypeError(_ARGUMENT_ERROR)
    args: list[str] = ["list", "--parent", parent, "--type", kind, "--all", "--json", "-n", "0"]
    return _records(_bd_json([*args, "--readonly"], repo))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def listed(repo: Path | None, ids: list[str]) -> dict[str, Bead]:
    """Read the given beads from one `bd list` call.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        ids: The bead ids to look up.

    Returns:
        Each id the tracker holds, closed ones included, and its bead; empty when ``ids`` is.

    Raises:
        GraphError: `bd` failed or did not return an array.

    """
    if not ids:
        return {}
    payload: JsonValue = _bd_json(["list", "--id", ",".join(ids), "--all", "--json", "-n", "0", "--readonly"], repo)
    if not isinstance(payload, list):
        msg: str = "`bd list --json` did not return an array"
        raise GraphError(msg)
    beads: list[Bead] = [bead_of(record) for record in payload if isinstance(record, dict)]
    return {bead.id: bead for bead in beads if bead.id in ids}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def labels_of(repo: Path | None, bead_id: str) -> list[str]:
    """Read one bead's labels from one `bd list` call.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        bead_id: The bead.

    Returns:
        The bead's labels; empty when it has none.

    Raises:
        GraphError: `bd` failed, did not return an array, or holds no such bead.

    """
    payload: JsonValue = _bd_json(["list", "--id", bead_id, "--all", "--json", "-n", "0", "--readonly"], repo)
    record: JsonValue = (
        next(
            (item for item in payload if isinstance(item, dict) and item.get("id") == bead_id),
            None,
        )
        if isinstance(payload, list)
        else None
    )
    if not isinstance(record, dict):
        msg: str = f"`bd list --json` holds no bead {bead_id}"
        raise GraphError(msg)
    raw: JsonValue = record.get("labels")
    return [str(label) for label in raw] if isinstance(raw, list) else []


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def existing(repo: Path | None, ids: list[str]) -> set[str]:
    """Name which of the given ids are beads the tracker holds, from one `bd list` call.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository.
        ids: The bead ids to look up.

    Returns:
        The ids among ``ids`` that the tracker holds, closed ones included; empty when ``ids`` is.

    """
    return set(listed(repo, ids))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def bead_of(record: JsonObject) -> Bead:
    """Normalize one tracker record, allowing omitted unset fields.

    Returns:
        The normalized bead.

    Raises:
        GraphError: The record's metadata is not an object.

    """
    metadata: int | float | str | list[contracts.JsonValue] | dict[str, contracts.JsonValue] = (
        record.get("metadata") or {}
    )
    if isinstance(metadata, str):
        metadata = json.loads(metadata or "{}")
    if not isinstance(metadata, dict):
        message: str = f"the metadata of {record.get('id')} is not an object"
        raise GraphError(message)
    listed: JsonValue = record.get("dependencies") or []
    dependencies: list[JsonObject] = (
        [dep for dep in listed if isinstance(dep, dict)] if isinstance(listed, list) else []
    )

    def targets(kind: str) -> list[str]:
        return [
            str(dep.get("depends_on_id"))
            for dep in dependencies
            if dep.get("type") == kind and dep.get("depends_on_id")
        ]

    return Bead(
        id=str(record["id"]),
        title=str(record.get("title") or ""),
        kind=str(record.get("issue_type") or ""),
        status=str(record.get("status") or ""),
        parent=str(record["parent"]) if record.get("parent") else None,
        metadata={str(k): _metadata_text(v) for k, v in metadata.items()},
        blockers=tuple(sorted(set(targets(BLOCKS)))),
        tracked=tuple(sorted(set(targets(TRACKS)))),
        description=str(record.get("description") or ""),
    )


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def load(repo: Path | None = None, *, with_description: bool = False) -> Graph:
    """Read the whole tracker live through `bd` and normalize it.

    Returns:
        The normalized graph and its source records.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    record: JsonObject
    if not (isinstance(repo, Path) or repo is None) or not (isinstance(with_description, bool)):
        raise TypeError(_ARGUMENT_ERROR)
    records: list[contracts.JsonObject] = _records_from_bd(repo, with_description=with_description)
    beads: dict[str, Bead] = {}
    for record in records:
        bead: Bead = bead_of(record)
        beads[bead.id] = bead
    return Graph(beads=beads, source="bd list --all --json", records=records)
