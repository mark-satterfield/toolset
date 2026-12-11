"""``correction.apply``: write everything a correction prepared, read it back, and finish its record.

Each stage finds what it already wrote, by its hash or in the tracker, so a stopped apply goes on
and repeats nothing. No closed bead, accepted review or finished step is changed. A re-split
(``correction_loops``) writes its moved text with the other texts, and its dependencies with the
others in one write that refuses a cycle; a dependency that would close a cycle is re-split first.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
from bead_metadata import ARTIFACT_KINDS, KEY_SEQ_CONTENT_HASH, KEY_WSJF_CONTENT_HASH, artifact_key
from beads_contract import content_hash
from matrix_contract import EntryId
from matrixstore import Matrix, matrix_path, update_matrix
from matrixsync import sync_documents, vault_root
from typeguard import check_type
from vaultgit import commit_paths

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import CONTENTION_CAUSE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import Completion, StepRun
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import LockTimeoutError, file_lock, seconds
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_copies import live_bead, live_document
from orchestrator.flows.correction_design import is_home, read_decision
from orchestrator.flows.correction_loops import (
    LOOPS,
    RESPLIT,
    LoopsFile,
    Resplit,
    excused,
    final_waits,
    find_loops,
    needed_edges,
    read_loops,
    read_resplit,
    resplit_texts,
    waits_of,
)
from orchestrator.flows.correction_matrix import Element, add_elements
from orchestrator.flows.correction_new_story import own_stories
from orchestrator.flows.correction_replaced import needs_no_work, record_replaced
from orchestrator.flows.correction_resolve import JOURNALS, Plan, edge_plan, own_tasks, provided
from orchestrator.flows.correction_review import places_name, text_name
from orchestrator.flows.correction_state import (
    APPLY,
    DECISION,
    attempt_artifact,
    read_facts,
    record_file,
    runs_folder,
    starts_writing,
)
from orchestrator.flows.correction_story import STORY
from orchestrator.flows.correction_text import Place, proposed, read_places, read_text
from orchestrator.flows.correction_work import SUFFIX, hold, unwritten_stories, unwritten_work, write_work
from orchestrator.flows.correction_writes import (
    EDGES,
    WRITTEN,
    Copies,
    Write,
    bead_field,
    digest,
    prepare,
    read_writes,
    write_all,
)
from orchestrator.flows.elaboration_files import control_repository

if TYPE_CHECKING:
    from orchestrator.core.corrections import Attempt, ChangedFile, Correction, EdgeKey, Facts, MovedWork, Result
    from orchestrator.core.journal_registry import Registry
    from orchestrator.flows.correction_review import Part

APPLIED: Final = "applied"
"""The folder, beside a correction's journal, of each attempt's backups and writes."""
RESPLIT_SUFFIX: Final = "-resplit"
"""The suffix of the folder, beside an attempt's own, of the backups and writes of its re-split's texts."""
HASHES: Final = "hashes.json"
LOCK: Final = ".apply.lock"
LOCK_CALLS: Final = 4
"""How many tracker calls a waiter allows the process that holds the lock."""
WORK_PLANS: Final = frozenset({"specified", "unspecified"})
HASH_KEYS: Final = (KEY_WSJF_CONTENT_HASH, KEY_SEQ_CONTENT_HASH)
CONTENTION_SIGNS: Final = ("index.lock", "did not answer in")
"""What a vault commit's failure says when another process held the vault's git, not when the commit is wrong."""


@dataclass(frozen=True)
class Texts:
    """What a correction's settled texts say.

    Attributes:
        contents: What each place says after the correction.
        places: The places.
        design: The design documents.
        resplit: Whether they are a re-split's texts, kept apart from the attempt's own.

    """

    contents: dict[str, str] = field(default_factory=dict)
    places: dict[str, Place] = field(default_factory=dict)
    design: list[str] = field(default_factory=list)
    resplit: bool = False


@dataclass(frozen=True)
class Split:
    """The re-split of an attempt: its loops and what it changes."""

    loops: LoopsFile
    resplit: Resplit


@dataclass(frozen=True)
class Work:
    """What a correction wrote, the Tasks its consumers depend on, and the Tasks finished now with their blockers."""

    stories: list[str] = field(default_factory=list)
    tasks: list[str] = field(default_factory=list)
    producers: list[str] = field(default_factory=list)
    made: dict[str, list[str]] = field(default_factory=dict)


def _attempt(run: StepRun) -> Attempt:
    return corrections.read(record_file(run))["attempts"][-1]


def _folder(run: StepRun) -> Path:
    return run.journal_path.parent / APPLIED / _attempt(run)["startedAt"].replace(":", "")


def _resplit_folder(run: StepRun) -> Path:
    folder: Path = _folder(run)
    return folder.with_name(f"{folder.name}{RESPLIT_SUFFIX}")


def _tasks_folder(run: StepRun) -> Path:
    folder: Path = _folder(run)
    return folder.with_name(f"{folder.name}{SUFFIX}")


def _refused(owners: Owners, record: Correction, texts: Texts) -> list[str]:
    """Check again that a correction may write each copy of its texts.

    Returns:
        Each copy it may not write: an owner's document, a document or a saved revision that is
        no longer live, and a closed bead.

    """
    changed: set[str] = {target for place in texts.places.values() for target in (place["paths"] or [place["place"]])}
    beads: set[str] = {target for target in changed if bead_field(target)[0]}
    return sorted(
        target
        for target in changed
        if not (
            live_bead(owners, bead_field(target)[0])
            if target in beads
            else is_home(Path(target), owners.facts.architecture)
            if target in texts.design
            else live_document(owners, record, Path(target))
        )
    )


def _split(run: StepRun) -> Split | None:
    """Read the re-split this attempt decided.

    Returns:
        It; None when the attempt's dependencies close no cycle, or the re-split is an earlier
        attempt's, decided on texts and dependencies that may have changed since.

    """
    loops, resplit = latest(run, LOOPS), latest(run, RESPLIT)
    if not isinstance(loops, str) or not isinstance(resplit, str):
        return None
    held: LoopsFile = read_loops(Path(loops))
    if held["attempt"] != _attempt(run)["startedAt"]:
        return None
    return Split(held, read_resplit(Path(resplit)))


def _texts(run: StepRun, split: Split | None, *, corrects: bool) -> tuple[Texts, Texts]:
    """Read a correction's settled texts and its re-split's; a new Story's documents are written with its other files.

    Args:
        run: The apply step.
        split: The attempt's re-split, if it has one.
        corrects: Whether the attempt corrects the record; an attempt that only serves later
            consumers writes no design or specification text, only its own re-split's.

    Returns:
        The design's and the specification's texts together, and the re-split's texts; any can be
        absent. The re-split's are written apart, since an apply that wrote the settled texts plans
        the re-split and the apply after it.

    Raises:
        StepError: Two parts change the same place.

    """
    found: Texts = _settled(run) if corrects else Texts()
    if split is None:
        return found, Texts()
    contents, moved = resplit_texts(split.resplit, split.loops)
    if set(moved) & set(found.places):
        raise StepError(APPLY, OTHER_CAUSE, tuple(sorted(set(moved) & set(found.places))))
    return found, Texts(contents=contents, places=moved, resplit=True)


def _together(settled: Texts, moved: Texts) -> Texts:
    """Join the settled texts and the re-split's.

    Returns:
        Every place either changes.

    """
    return Texts(
        contents={**settled.contents, **moved.contents},
        places={**settled.places, **moved.places},
        design=list(settled.design),
    )


def _settled(run: StepRun) -> Texts:
    """Read the design's and the specification's settled texts.

    Returns:
        Both together; either can be absent.

    Raises:
        StepError: Both parts change the same place.

    """
    found: Texts = Texts()
    chosen: JsonValue = latest(run, STORY)
    new: bool = chosen is not None and not json_object(json_object(chosen)["source"])["story"]
    parts: tuple[Part, ...] = ("design",) if new else ("design", "specification")
    for part in parts:
        text, held = latest(run, text_name(part)), latest(run, places_name(part))
        places: dict[str, Place] = read_places(Path(held)) if isinstance(held, str) else {}
        if set(places) & set(found.places):
            raise StepError(APPLY, OTHER_CAUSE, tuple(sorted(set(places) & set(found.places))))
        found.contents.update(proposed(read_text(Path(text)), places) if isinstance(text, str) else {})
        found.places.update(places)
        found.design.extend(path for place in places.values() if part == "design" for path in place["paths"])
    return found


def _save_hashes(folder: Path, writes: list[Write], facts: Facts) -> None:
    """Save which content hashes matched their bead before its text changes; one that did not stays stale."""
    beads: list[str] = sorted({bead for row in writes if (bead := bead_field(row["target"])[0])})
    current: list[list[str]] = [
        [bead, key]
        for bead in beads
        for key in HASH_KEYS
        if facts.graph.beads[bead].metadata.get(key) == content_hash(facts.records[bead])
    ]
    write_json(folder / HASHES, json_object({"current": current}))


def _write_texts(run: StepRun, record: Correction, texts: Texts, added: list[Element], copies: Copies) -> list[Write]:
    """Write every copy of the texts, or none.

    Returns:
        The writes this attempt made.

    Raises:
        StepError: A copy may not be written, or is not as its correction expects.

    """
    folder: Path = _resplit_folder(run) if texts.resplit else _folder(run)
    writes: list[Write] | None = read_writes(folder)
    if writes is None or not (folder / HASHES).is_file():
        facts: Facts = read_facts(run.tools, APPLY)
        refused: list[str] = _refused(Owners(facts), record, texts)
        if refused:
            raise StepError(APPLY, OTHER_CAUSE, tuple(f"no correction may write {target}" for target in refused))
        run.tools.portfolio_read(APPLY, add_elements, Matrix(facts.matrix.document()), added)
        writes = prepare(folder, texts.contents, texts.places, copies)
        _save_hashes(folder, writes, facts)
    if writes:
        starts_writing(run)
        write_all(folder, writes, copies)
    return writes


def _write_matrix(run: StepRun, added: list[Element], design: list[str], architecture: Path) -> None:
    """Add the design's elements, and record the new hashes and headings of exactly its documents."""
    if not added and not design:
        return

    def change(matrix: Matrix) -> None:
        add_elements(matrix, added)
        if design:
            sync_documents(matrix, architecture, paths=design)

    starts_writing(run)
    run.tools.portfolio(APPLY, update_matrix, matrix_path(None, os.environ), change)


def _write_work(run: StepRun, record: Correction, plan: Plan, copies: Copies) -> Work:
    """Write what is left of the record's Tasks, and name the Tasks its consumers depend on.

    Returns:
        What the record's attempts wrote, and the producers. The plan's producers were read before
        the Tasks and their dependencies were finished, so finished Tasks name them again.

    Raises:
        StepError: No Task provides the missing work.

    """
    folder: Path = _folder(run)
    made: dict[str, list[str]] = write_work(run, folder.parent, _tasks_folder(run), copies)
    facts: Facts = read_facts(run.tools, APPLY)
    producers: list[str] = plan["producers"]
    if made or (plan["plan"] in WORK_PLANS and not producers):
        producers = provided(facts, record, runs_folder(run) / JOURNALS)
    if plan["plan"] in WORK_PLANS and not producers:
        raise StepError(APPLY, OTHER_CAUSE, (f"no Task provides what {record['id']} needs",))
    tasks: list[str] = own_tasks(facts, record)
    return Work(stories=own_stories(facts, tasks, record["id"]), tasks=tasks, producers=producers, made=made)


def _open(facts: Facts, task: str) -> bool:
    return task in facts.graph.beads and not facts.graph.beads[task].closed


def _missing(facts: Facts, consumers: list[str], producers: list[str]) -> dict[str, list[str]]:
    """Find the dependencies that open consumers still lack.

    Returns:
        The producers each needs; a closed Task needs none.

    """
    lacking: dict[str, list[str]] = {
        task: [name for name in producers if name not in facts.graph.beads[task].blockers]
        for task in consumers
        if _open(facts, task)
    }
    return {task: names for task, names in lacking.items() if names}


def _edges(
    missing: dict[str, list[str]],
    split: Split | None,
    facts: Facts,
) -> tuple[dict[str, list[str]], list[EdgeKey]]:
    """Name the dependencies to add, and those a re-split removes.

    Returns:
        Each dependent's new blockers, less those the moved work made unneeded and with the
        re-split's own; and the dependencies it removes that are still there.

    """
    if split is None:
        return missing, []
    waits: dict[str, set[str]] = waits_of(facts.graph)
    resplit: Resplit = split.resplit
    extra: dict[str, list[str]] = needed_edges(split.loops["loops"], resplit, waits)
    free: set[tuple[str, str]] = excused(split.loops["loops"], resplit["moved"], final_waits(waits, resplit))
    added: dict[str, list[str]] = {
        task: [name for name in names if (task, name) not in free] for task, names in missing.items()
    }
    for task, names in extra.items():
        added.setdefault(task, []).extend(name for name in names if name not in added[task])
    removed: list[EdgeKey] = [
        {"consumer": row["dependent"], "producer": row["blocker"]}
        for row in resplit["removedEdges"]
        if row["blocker"] in waits.get(row["dependent"], set())
    ]
    return {task: names for task, names in added.items() if names}, removed


def _write_edges(run: StepRun, missing: dict[str, list[str]], split: Split | None, facts: Facts) -> None:
    """Add the missing dependencies and a re-split's, and remove those it removes, in one write.

    A dependency that would close a cycle fails the write, and nothing is written.
    """
    added, removed = _edges(missing, split, facts)
    planned: Path = _folder(run) / EDGES
    if not planned.is_file():
        rows: list[dict[str, str]] = [
            {"consumer": task, "producer": name} for task, names in added.items() for name in names
        ]
        write_json(planned, json_object({"edges": rows}))
    if not added and not removed:
        return
    starts_writing(run)
    writer: beadgraph.Writer = beadgraph.Writer(control_repository())
    pairs: list[tuple[str, str]] = [(row["consumer"], row["producer"]) for row in removed]
    run.tools.portfolio(APPLY, writer.write_blocks, added, pairs)


def _story_hashes(facts: Facts, writes: list[Write]) -> list[tuple[str, str, str]]:
    """Find the open Stories that record the hash a changed file had before.

    Returns:
        Each Story, its metadata key and the hash the file has now. A hash that was not current stays.

    """
    changed: dict[Path, Write] = {Path(row["target"]): row for row in writes if not bead_field(row["target"])[0]}
    stated: list[tuple[str, str, Path, str | None]] = [
        (bead.id, sha, (facts.project / path).resolve(), bead.metadata.get(sha))
        for bead in facts.graph.beads.values()
        if bead.kind == "story" and not bead.closed
        for kind in ARTIFACT_KINDS
        if (path := bead.metadata.get(artifact_key(kind, "path")))
        for sha in (artifact_key(kind, "sha256"),)
    ]
    return [
        (story, key, str(digest(path.read_bytes().decode("utf-8"))))
        for story, key, path, held in stated
        if path in changed and held == changed[path]["before"] and path.is_file()
    ]


def _refresh_hashes(run: StepRun, facts: Facts, writes: list[Write]) -> None:
    """Refresh the content hash of each changed bead, and the file hashes of open Stories, that were current."""
    paths: list[Path] = [folder / HASHES for folder in (_folder(run), _resplit_folder(run))]
    current: list[list[str]] = [
        row for path in paths if path.is_file() for row in check_type(strict_json(path)["current"], list[list[str]])
    ]
    owners: Owners = Owners(facts)
    wanted: list[tuple[str, str, str]] = [
        *((bead, key, content_hash(facts.records[bead])) for bead, key in current if live_bead(owners, bead)),
        *_story_hashes(facts, writes),
    ]
    writer: beadgraph.Writer = beadgraph.Writer(control_repository())
    for bead, key, value in wanted:
        if facts.graph.beads[bead].metadata.get(key) != value:
            run.tools.portfolio(APPLY, writer.metadata, bead, {key: value})


def _commit(run: StepRun, writes: list[Write], architecture: Path) -> None:
    """Commit and push the vault documents this attempt changed, and nothing else in the vault.

    Raises:
        StepError: The commit failed; its cause is ``contention`` when another process held the
            vault's git (its index lock, or a git command that did not answer), which clears with
            time and costs the record no attempt.

    """
    vault: Path = run.tools.portfolio_read(APPLY, vault_root, architecture).resolve()
    targets: list[Path] = [Path(row["target"]) for row in writes if not bead_field(row["target"])[0]]
    files: list[Path] = [target for target in targets if target.is_relative_to(vault)]
    if not files:
        return
    message: str = f"docs(corrections): apply correction {record_file(run).stem}"
    try:
        run.tools.portfolio(APPLY, commit_paths, vault, files, message)
    except StepError as error:
        if not any(sign in str(error) for sign in CONTENTION_SIGNS):
            raise
        raise StepError(APPLY, CONTENTION_CAUSE, error.evidence) from error


def _changed_files(applied: Path) -> list[ChangedFile]:
    """List every file the record's attempts changed, from before the first to after the last.

    Returns:
        One row for each file.

    """
    found: dict[str, ChangedFile] = {}
    rows: list[Write] = [
        row
        for folder in sorted(applied.iterdir() if applied.is_dir() else ())
        if (folder / WRITTEN).is_file()
        for row in read_writes(folder) or []
        if not bead_field(row["target"])[0]
    ]
    for row in rows:
        before: str | None = found[row["target"]]["before"] if row["target"] in found else row["before"]
        found[row["target"]] = {"file": row["target"], "before": before, "after": row["after"]}
    return list(found.values())


def _result(  # ruff: ignore[too-many-parameters, too-many-positional-parameters] - The parts the result is stated from.
    run: StepRun,
    record: Correction,
    work: Work,
    texts: Texts,
    facts: Facts,
    split: Split | None,
) -> Result:
    """State everything the record's attempts wrote and moved, from what is there now.

    Returns:
        The result; a consumer that lacks a dependency its moved work did not make unneeded is
        not served.

    """
    earlier: Result = record["result"] or {
        "tasks": [],
        "stories": [],
        "edges": [],
        "moved": [],
        "files": [],
        "documents": [],
        "served": [],
    }
    consumers: list[str] = _attempt(run)["consumers"]
    moved: list[MovedWork] = split.resplit["moved"] if split else []
    kept: list[MovedWork] = [*(row for row in earlier["moved"] if row not in moved), *moved]
    free: set[tuple[str, str]] = excused(split.loops["loops"], kept, waits_of(facts.graph)) if split else set()
    missing: dict[str, list[str]] = {
        task: lacking
        for task, names in _missing(facts, consumers, work.producers).items()
        if (lacking := [name for name in names if (task, name) not in free])
    }
    folder: Path = run.journal_path.parent / APPLIED
    rows: list[EdgeKey] = [
        row
        for path in sorted(folder.glob(f"*/{EDGES}"))
        for row in check_type(strict_json(path)["edges"], list[corrections.EdgeKey])
        if row["consumer"] in facts.graph.beads and row["producer"] in facts.graph.beads[row["consumer"]].blockers
    ]
    edges: list[EdgeKey] = [row for number, row in enumerate(rows) if row not in rows[:number]]
    documents: list[str] = [path for place in texts.places.values() for path in place["paths"]]
    return {
        "tasks": sorted({*earlier["tasks"], *work.tasks}),
        "stories": sorted({*earlier["stories"], *work.stories}),
        "edges": [*(row for row in earlier["edges"] if row not in edges), *edges],
        "moved": kept,
        "files": _changed_files(folder),
        "documents": sorted({*earlier["documents"], *documents}),
        "served": sorted({*earlier["served"], *(task for task in consumers if task not in missing)}),
    }


def _check_producers(facts: Facts, producers: list[str]) -> None:
    """Check the Tasks the consumers come to depend on.

    Raises:
        StepError: One is no Task.

    """
    beads = facts.graph.beads
    wrong: list[str] = [name for name in producers if name not in beads or beads[name].kind != "task"]
    if wrong:
        raise StepError(APPLY, OTHER_CAUSE, tuple(f"the producer {name} is no Task" for name in wrong))


def _read_back(run: StepRun, facts: Facts, work: Work, added: list[Element]) -> None:
    """Read back the matrix entries and the Tasks this attempt wrote; its texts were, as they were written.

    Raises:
        StepError: One is not there.

    """
    absent: list[str] = [
        *(f"the matrix lacks {row['id']}" for row in added if facts.matrix.find(EntryId(row["id"])) is None),
        *unwritten_work(facts, work.made, work.tasks),
        *unwritten_stories(run, facts, work.stories),
    ]
    if absent:
        raise StepError(APPLY, OTHER_CAUSE, tuple(absent))


def _added(run: StepRun) -> list[Element]:
    decided: JsonValue = latest(run, DECISION)
    return read_decision(strict_json(Path(decided)))["addedElements"] if isinstance(decided, str) else []


def _finish(run: StepRun, work: Work, result: Result, after: Facts) -> None:
    """Finish the record: done when every consumer is served, else failed for the others alone.

    A consumer whose work that needed the output moved to another Task needs no dependency on it.

    Raises:
        StepError: A consumer still lacks a dependency. The result still serves every other consumer.

    """
    unserved: list[str] = sorted(set(_attempt(run)["consumers"]) - set(result["served"]))
    if not unserved:
        moved: str = f"; {len(result['moved'])} pieces of work moved to open a cycle" if result["moved"] else ""
        detail: str = f"{len(result['files'])} files corrected; {len(result['served'])} Tasks served{moved}"
        corrections.finish(record_file(run), "done", detail, result)
        return
    detail = f"{', '.join(unserved)} still lacks a dependency on {', '.join(work.producers)}"
    corrections.finish(record_file(run), "failed", detail, result, left=after)
    raise StepError(APPLY, OTHER_CAUSE, (detail,))


def _apply(run: StepRun) -> Completion:
    """Write each stage, read it back and finish the record. The caller holds the correction lock.

    An attempt that serves only later consumers writes their dependencies and nothing else. When a
    consumer's dependency on the producers would close a cycle, whether the producers were found or
    written by this attempt, it first plans the re-split of the loop's work and an apply of that
    re-split, as ``correction.resolve`` does for producers it finds; what this apply already wrote
    is found again by that apply and not repeated.

    Returns:
        The attempt; with the loop's re-split and its apply planned when a consumer's dependency
        would close a cycle.

    """
    record: Correction = corrections.read(record_file(run))
    plan: Plan = check_type(dict(run.params()), Plan)
    if needs_no_work(run):
        plan = {**plan, "plan": "text"}
    copies: Copies = Copies(run.tools, control_repository())
    corrects: bool = _attempt(run)["action"] == "correct"
    split: Split | None = _split(run)
    settled, moved = _texts(run, split, corrects=corrects)
    added: list[Element] = _added(run) if corrects else []
    if corrects and plan["plan"] in WORK_PLANS:
        hold(run, _tasks_folder(run), copies)
    before: Facts = read_facts(run.tools, APPLY)
    _check_producers(before, plan["producers"])
    writes: list[Write] = [
        *(_write_texts(run, record, settled, added, copies) if settled.places else []),
        *(_write_texts(run, record, moved, [], copies) if moved.places else []),
    ]
    _write_matrix(run, added, settled.design, before.architecture)
    work: Work = _write_work(run, record, plan, copies)
    now: Facts = read_facts(run.tools, APPLY)
    missing: dict[str, list[str]] = _missing(now, _attempt(run)["consumers"], work.producers)
    if split is None and find_loops(now.graph, _attempt(run)["consumers"], work.producers):
        planned: Completion = edge_plan(run, now, {**plan, "producers": work.producers})
        return Completion(artifacts=(attempt_artifact(run), *planned.artifacts), add=planned.add)
    _write_edges(run, missing, split, now)
    _refresh_hashes(run, now, writes)
    _commit(run, writes, before.architecture)
    after: Facts = read_facts(run.tools, APPLY)
    _read_back(run, after, work, added)
    record_replaced(run, record)
    _finish(run, work, _result(run, record, work, _together(settled, moved), after, split), after)
    return Completion(artifacts=(attempt_artifact(run),))


def apply(run: StepRun) -> Completion:
    """Apply one correction at a time, since two Epics' corrections can change the same copy.

    Returns:
        The attempt, once its record is done.

    Raises:
        StepError: Another correction held the lock too long, or this one could not be applied.

    """
    lock: Path = runs_folder(run) / corrections.FOLDER / LOCK
    try:
        with file_lock(lock, LOCK_CALLS * seconds("ATW_BD_TIMEOUT", 180), f"{APPLY} {record_file(run).stem}"):
            return _apply(run)
    except LockTimeoutError as error:
        raise StepError(APPLY, CONTENTION_CAUSE, (str(error),)) from error


def attach(registry: Registry) -> None:
    """Register the step that applies a correction.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(APPLY)(apply)
