#!/usr/bin/env python3
"""Read the tracker once and normalize it into a graph that sequencing and scoring reason over.

The tracker is read live through the `atw.ports.Beads` port (`bd_port`, the `bd` adapter), and
only through it. The `.beads/issues.jsonl` export is never read: `bd` exports only after a
state-changing command, at most once per `export.interval`, so it can lag the tracker by hours.
The adapter bounds every call, retries a call the server was too busy for, and takes no lock: the
shared Dolt server takes concurrent writers itself, and `bd` checks the whole graph for a cycle
before it commits added edges.

Two dependency types carry order, one per level. An Epic-to-Epic dependency is a `tracks`
edge: it orders ELABORATION, and `tracks` is non-blocking in beads, so it never removes an
Epic, or anything beneath one, from `bd ready`. A Task-to-Task dependency is a `blocks` edge:
it orders the BUILD, and the driver releases the dependent Task when its blocker is built or
closed (`bd ready` alone waits for the close, which only the owner makes, on acceptance).
`parent-child` also appears in a record's `dependencies`; it is hierarchy and is never read
as a dependency.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import sys
from collections import deque
from collections.abc import Callable, Mapping, Sequence  # ruff: ignore[typing-only-standard-library-import] - typeguard @typechecked resolves these at runtime.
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
from atw.adapters.bd import BdCli
from atw.beads.model import Bead as PortBead
from atw.beads.model import BeadChange, Edge
from atw.ports import Beads
from bead_metadata import KEY_SEQ_OWNED_BLOCKERS
from beadcontracts import PlannedWrite
from contracts import JsonObject, JsonValue, json_object
from orchestrator.core import handback_contract
from story_dependencies import STORIES_QUERY, story_refusal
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


#: The cause of every failure this module raises itself: the command's input, not the server.
OTHER_CAUSE: Final[str] = handback_contract.OTHER_CAUSE


class GraphError(RuntimeError):
    """The tracker could not be read, or answered with something unusable.

    `cause` is OTHER_CAUSE: an edge that names a Story, an edge that would close a cycle, or a
    record that is not a bead. A failure of the `bd` call itself is the adapter's
    `atw.adapters.bd.BdError`, raised after its own retries.
    """

    def __init__(self, message: str, cause: str = OTHER_CAUSE) -> None:
        """Keep the message and the cause.

        Args:
            message: What failed.
            cause: OTHER_CAUSE, or a cause of `handback_contract`.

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
def bd_port(repo: Path | None = None) -> Beads:
    """Return the beads port for a central repository.

    Args:
        repo: The central repository, or None for the `CONTROL_REPO_ENV` repository
            (`beads_contract.central_repo`), else the working directory.

    Returns:
        The ``bd`` adapter that runs in that repository.

    """
    central: str = str(repo) if repo is not None else beads_contract.central_repo("")
    return BdCli(cwd=Path(central) if central else None)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def blocking_edges(beads: Beads) -> dict[str, set[str]]:
    """Read every blocking edge the tracker holds in one query.

    Returns:
        Bead id -> the ids it waits for.

    """
    rows: list[Mapping[str, object]] = await beads.sql(BLOCKING_EDGES_QUERY)
    waits: dict[str, set[str]] = {}
    for row in rows:
        waits.setdefault(str(row["waiting"]), set()).add(str(row["waited"]))
    return waits


async def _refuse_story_edges(beads: Beads, named: set[str]) -> None:
    """Refuse edges either end of which is a Story; only Epics and Tasks have dependencies.

    Args:
        beads: The beads port.
        named: Every bead an edge names, by its full id.

    Raises:
        GraphError: An edge names a Story.

    """
    if not named:
        return
    stories: set[str] = {str(row["id"]) for row in await beads.sql(STORIES_QUERY)}
    refused: str = story_refusal(named & stories)
    if refused:
        raise GraphError(refused, OTHER_CAUSE)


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
async def write_metadata(beads: Beads, bead_id: str, pairs: dict[str, str]) -> None:
    """Merge pipeline metadata onto one bead in one `bd update`.

    Args:
        beads: The beads port.
        bead_id: The bead to write.
        pairs: The keys and values to merge onto its metadata.

    """
    await beads.update(bead_id, BeadChange(set_metadata=pairs))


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


def _edge_lines(edges: Sequence[Edge], verb: str) -> str:
    """Render edges as the `bd batch` lines a dry run records.

    Returns:
        One `dep <verb>` line per edge.

    """
    kind: Callable[[Edge], str] = (lambda edge: f" {edge.type}") if verb == "add" else (lambda _edge: "")
    return "".join(f"dep {verb} {edge.from_id} {edge.to_id}{kind(edge)}\n" for edge in edges)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
@dataclass
class Writer:
    """The one path for tracker writes; a dry-run writer records each write instead.

    Attributes:
        beads: The beads port every write goes through.
        dry_run: True to record each write in `planned` and change nothing.
        planned: The writes a dry run would have made, in order.
        skip_cycles: True to leave out each `blocks` edge that would close a dependency cycle and
            write the others; False to refuse the whole write.
        skipped_cycles: Each edge this writer left out, with the loop it would close.

    """

    beads: Beads
    dry_run: bool = False
    planned: list[PlannedWrite] = field(default_factory=list)
    skip_cycles: bool = False
    skipped_cycles: list[SkippedCycle] = field(default_factory=list)

    async def update(self, bead_id: str, change: BeadChange) -> None:
        """Apply one change to a bead, or record it in a dry run.

        Args:
            bead_id: The bead.
            change: What changes.

        """
        if self.dry_run:
            self.planned.append({"op": "bd", "args": ["update", bead_id, *change.arguments()]})
            return
        await self.beads.update(bead_id, change)

    async def delete(self, bead_ids: Sequence[str]) -> None:
        """Delete beads, or record the deletion in a dry run.

        Args:
            bead_ids: The beads.

        """
        if self.dry_run:
            self.planned.append({"op": "bd", "args": ["delete", *bead_ids, "--force"]})
            return
        await asyncio.gather(*(self.beads.delete(bead_id) for bead_id in bead_ids))

    async def add_edges(self, edges: Sequence[Edge]) -> None:
        """Add edges of any type in one transaction, or record them in a dry run; a Story's edge is refused.

        Args:
            edges: The edges.

        """
        if not edges:
            return
        if self.dry_run:
            self.planned.append({"op": "bd", "args": ["batch"], "stdin": _edge_lines(edges, "add")})
            return
        await _refuse_story_edges(self.beads, {end for edge in edges for end in (edge.from_id, edge.to_id)})
        await self.beads.add_edges(edges)

    async def remove_edges(self, edges: Sequence[Edge]) -> None:
        """Remove edges in one transaction, or record them in a dry run.

        Args:
            edges: The edges.

        """
        if not edges:
            return
        if self.dry_run:
            self.planned.append({"op": "bd", "args": ["batch"], "stdin": _edge_lines(edges, "remove")})
            return
        await self.beads.remove_edges(edges)

    async def add_blocks(self, bead_id: str, blockers: list[str]) -> None:
        """Make one bead blocked by each blocker, or record the edges in a dry run.

        Args:
            bead_id: The dependent bead.
            blockers: The beads it waits for, in order.

        """
        await self.write_blocks({bead_id: blockers})

    async def write_blocks(self, added: Mapping[str, list[str]], removed: Sequence[tuple[str, str]] = ()) -> None:
        """Add and remove the `blocks` edges of many beads at once, or record them in a dry run.

        The cycle check runs here first, over every blocking edge the tracker holds, read once,
        less the edges removed. An edge that would close a cycle refuses the whole write, or, with
        `skip_cycles`, is left out and recorded in `skipped_cycles` while every other edge is
        written. The removals then run in one transaction and the edges are added in another; `bd`
        checks the whole graph once more before it commits the additions, so two writers that each
        add an edge safe alone cannot close a cycle together.

        Args:
            added: Dependent bead -> the beads it comes to wait for.
            removed: The `(dependent, blocker)` edges to remove.

        An edge that names a Story, or one that would close a cycle while `skip_cycles` is False,
        raises `GraphError` before any edge is added or removed.

        """
        wanted: dict[str, list[str]] = {bead_id: blockers for bead_id, blockers in added.items() if blockers}
        dropped: list[Edge] = list(itertools.starmap(Edge, removed))
        if self.dry_run:
            await self.remove_edges(dropped)
            await self.add_edges([
                Edge(bead_id, blocker) for bead_id, blockers in wanted.items() for blocker in blockers
            ])
            return
        if not wanted:
            await self.remove_edges(dropped)
            return
        await _refuse_story_edges(
            self.beads,
            {*wanted, *(blocker for blockers in wanted.values() for blocker in blockers)},
        )
        waits: dict[str, set[str]] = await blocking_edges(self.beads)
        for bead_id, blocker in removed:
            waits.get(bead_id, set()).discard(blocker)
        admitted: list[Edge] = []
        for bead_id, blockers in wanted.items():
            kept, skipped = _admit_edges(waits, bead_id, blockers, skip_cycles=self.skip_cycles)
            self.skipped_cycles.extend(skipped)
            admitted.extend(Edge(bead_id, blocker) for blocker in kept)
        await self.beads.remove_edges(dropped)
        await self.beads.add_edges(admitted)

    async def metadata(self, bead_id: str, pairs: dict[str, str]) -> None:
        """Write pipeline metadata onto one bead, or record it in a dry run.

        Args:
            bead_id: The bead to write.
            pairs: The keys and values to merge onto its metadata.

        """
        if self.dry_run:
            self.planned.append({"op": "metadata", "id": bead_id, "set": dict(pairs)})
            return
        await write_metadata(self.beads, bead_id, pairs)

    async def status(self, bead_id: str, status: str) -> None:
        """Set one bead's beads status, or record it in a dry run.

        `bd` refuses a status of the done category while the bead has open children, so an Epic's
        `done` is forced: it sets no closed time and changes no child.

        Args:
            bead_id: The bead to write.
            status: The status it takes.

        """
        await self.update(bead_id, BeadChange(status=status, force=status == EPIC_DONE))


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


def _records(beads: Sequence[PortBead]) -> list[JsonObject]:
    """Return each bead's whole `bd` object as a JSON record, the one check of its shape.

    Args:
        beads: The beads the port read.

    Returns:
        The records.

    Raises:
        GraphError: A record is not JSON.

    """
    try:
        return [json_object(dict(bead.record)) for bead in beads]
    except (TypeError, TypeCheckError) as exc:
        message: str = f"`bd list --json` returned a record that is not JSON: {exc}"
        raise GraphError(message) from exc


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def children(beads: Beads, parent: str, kind: str) -> list[JsonObject]:
    """Return every record of one issue type directly under a parent, from one `bd list` call.

    Args:
        beads: The beads port.
        parent: The parent id.
        kind: The issue type.

    Returns:
        The records, closed ones included, as `bd list --json` returns them.

    """
    return _records(await beads.list(parent=parent, type=kind, include_closed=True))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def listed(beads: Beads, ids: list[str]) -> dict[str, Bead]:
    """Read the given beads from one `bd list` call.

    Args:
        beads: The beads port.
        ids: The bead ids to look up.

    Returns:
        Each id the tracker holds, closed ones included, and its bead; empty when ``ids`` is.

    """
    if not ids:
        return {}
    found: list[Bead] = [bead_of(record) for record in _records(await beads.list(ids=ids, include_closed=True))]
    return {bead.id: bead for bead in found if bead.id in ids}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def existing(beads: Beads, ids: list[str]) -> set[str]:
    """Name which of the given ids are beads the tracker holds, from one `bd list` call.

    Args:
        beads: The beads port.
        ids: The bead ids to look up.

    Returns:
        The ids among ``ids`` that the tracker holds, closed ones included; empty when ``ids`` is.

    """
    return set(await listed(beads, ids))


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
    dependencies_field: JsonValue = record.get("dependencies") or []
    dependencies: list[JsonObject] = (
        [dep for dep in dependencies_field if isinstance(dep, dict)] if isinstance(dependencies_field, list) else []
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
async def load(beads: Beads, *, with_description: bool = False) -> Graph:
    """Read the whole tracker live through `bd` and normalize it.

    Args:
        beads: The beads port.
        with_description: True to read the free-form text too.

    Returns:
        The normalized graph and its source records.

    """
    records: list[JsonObject] = _records(await beads.list(include_closed=True, brief=not with_description))
    normalized: dict[str, Bead] = {}
    for record in records:
        bead: Bead = bead_of(record)
        normalized[bead.id] = bead
    return Graph(beads=normalized, source="bd list --all --json", records=records)
