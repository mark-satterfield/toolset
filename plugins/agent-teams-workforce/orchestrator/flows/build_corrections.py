"""Record what only the elaboration lane corrects: missing dependencies and work, and wrong specification text.

The build writes no dependency, Task, score or specification. It writes a correction record
(``core.corrections``), which the elaboration lane acts on. Each entry of a diagnosis or a review
stands by itself: one that cannot be recorded is a finding and never drops the others. The same
entry always gives the same record, so a step that runs again records nothing twice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import beadgraph
import beads_contract
from driver_surface_types import ARCH_PATH_ENV
from matrixsync import vault_root
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import env_path
from orchestrator.flows import build_packages, producers
from orchestrator.flows.build_state import artifact_file

if TYPE_CHECKING:
    from orchestrator.core.journal_steps import StepRun

CONTRACT: Final = "contract"
SPECIFICATION: Final = "specification"
"""The member of a review finding that names exact wrong text."""
OWNER_CLASSES: Final = frozenset({"business-requirement", "technical-requirement", "prd", "constraint"})
"""The document classes whose text only the owner changes."""
CONSTRAINTS: Final = ("arc42", "02-architecture-constraints")
CLASS_LINE: Final = re.compile(r"^document_class:\s*[\"']?([\w-]+)", re.MULTILINE)
FRONT_MATTER: Final = re.compile(r"\A---\n(.*?)\n---", re.DOTALL)


class RefusedError(ValueError):
    """One entry cannot be recorded; its message says why."""


@dataclass(frozen=True)
class Consumer:
    """The Task whose build found a problem, and where it records it."""

    run: StepRun
    graph: beadgraph.Graph
    bead: beadgraph.Bead
    runs: Path
    evidence: str

    def record(self, problem: corrections.Problem, *, blocking: bool = True) -> Path:
        """Record a problem for this Task.

        Returns:
            The record's file.

        """
        row = corrections.waiting(self.bead.id, self.bead.parent or "", self.evidence, blocking=blocking)
        return corrections.record_problem(self.runs, problem, row)

    def sources(self, stated: JsonValue) -> list[str]:
        """Keep the evidence files that exist, after the result that names them.

        Returns:
            Absolute paths, each once.

        """
        listed: list[JsonValue] = stated if isinstance(stated, list) else [stated]
        found: list[str] = [path for path in listed if isinstance(path, str) and _is_file(path)]
        return list(dict.fromkeys((self.evidence, *found)))


@dataclass
class Wait:
    """What a diagnosis makes a Task wait for."""

    records: list[str] = field(default_factory=list)
    producers: list[str] = field(default_factory=list)

    def artifact(self) -> dict[str, JsonValue]:
        """Render the value ``build:correction-ready`` reads.

        Returns:
            The records' files and the producer Tasks, each sorted and once.

        """
        return {"records": [*sorted(set(self.records))], "producers": [*sorted(set(self.producers))]}


def _is_file(path: str) -> bool:
    return Path(path).is_absolute() and Path(path).is_file()


def consumer_of(run: StepRun, evidence: str) -> Consumer:
    """Read the Task a step builds, and the tracker it is in.

    Args:
        run: The step.
        evidence: The absolute path of the result that shows the problem.

    Returns:
        The consumer.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(run.step["script"], beadgraph.load, control_repo())
    return Consumer(run, graph, graph.beads[str(run.bead)], run.journal_path.parent.parent, evidence)


def _producer(consumer: Consumer, row: dict[str, JsonValue]) -> beadgraph.Bead:
    """Find the real Task a producer row names.

    Returns:
        The Task.

    Raises:
        RefusedError: It is no Task, it is this Task, or its parent is not the Story named.

    """
    beads: dict[str, beadgraph.Bead] = consumer.graph.beads
    task: beadgraph.Bead | None = beads.get(str(row["task"]))
    story: beadgraph.Bead | None = beads.get(str(row["story"]))
    if task is None or task.kind != "task" or task.id == consumer.bead.id:
        message: str = f"producer {row['task']} is no other Task"
        raise RefusedError(message)
    if story is None or story.kind != "story" or task.parent != story.id:
        message = f"producer Task {task.id} is not under Story {row['story']}"
        raise RefusedError(message)
    return task


def _record_producer(consumer: Consumer, row: dict[str, JsonValue], wait: Wait) -> None:
    """Record the dependency a producer row needs, or the release of its code.

    Code of the same repository needs only its Task. Code of another repository reaches this one in
    a published package, so the Task that releases it is the producer, whichever stage the row names.

    Raises:
        RefusedError: A ``built`` row names code of another repository that no Task releases.

    """
    task: beadgraph.Bead = _producer(consumer, row)
    home: str = build_packages.repository_of(consumer.graph, consumer.bead)
    away: str = build_packages.repository_of(consumer.graph, task)
    local: bool = away == home or (not away and row["requiredStage"] == "built")
    found: str | None = (
        task.id
        if local
        else producers.releasing(consumer.graph, task, consumer.run.journal_path.parent, (consumer.bead.id,))
    )
    stated: str = f"{consumer.bead.id} consumes {row['output']}, which {task.id} builds"
    if found is None:
        if row["requiredStage"] != "published":
            message: str = f"{stated}; it is in another repository, and no Task releases it"
            raise RefusedError(message)
        wait.records.append(str(consumer.record(_release(consumer, task, row, stated))))
        return
    wait.producers.append(found)
    if found in consumer.bead.blockers:
        return
    need: corrections.Need = {
        "output": str(row["output"]),
        "requiredStage": "built" if local else "published",
        "matrixIds": [],
        "repository": away or home or None,
        "statement": f"{stated}, and no dependency says so",
        "evidence": consumer.sources(row["evidence"]),
    }
    key: corrections.EdgeKey = {"consumer": consumer.bead.id, "producer": found}
    wait.records.append(str(consumer.record(corrections.edge(key, need))))


def _release(
    consumer: Consumer,
    task: beadgraph.Bead,
    row: dict[str, JsonValue],
    stated: str,
) -> corrections.Problem:
    """Describe the release a Task's code needs, when no Task makes it.

    Returns:
        The problem.

    """
    held: dict[str, JsonValue] = next((row for row in consumer.graph.records if row.get("id") == task.id), {})
    need: corrections.ReleaseNeed = {
        "tasks": [task.id],
        "output": str(row["output"]),
        "requiredStage": "published",
        "matrixIds": sorted(set(beads_contract.read_contract(held).get("matrix_elements", []))),
        "repository": Path(build_packages.repository_of(consumer.graph, task)).name,
        "statement": f"{stated}, and no Task releases it",
        "evidence": consumer.sources(row["evidence"]),
    }
    return corrections.release_needed(need)


def _record_missing(consumer: Consumer, entry: dict[str, JsonValue], wait: Wait) -> None:
    """Record an output nothing builds."""
    stage: Literal["built", "published"] = "published" if entry["requiredStage"] == "published" else "built"
    repository: JsonValue = entry["repository"]
    need: corrections.Need = {
        "output": str(entry["output"]),
        "requiredStage": stage,
        "matrixIds": sorted(set(check_type(entry["matrixIds"], list[str]))),
        "repository": Path(repository).name if isinstance(repository, str) else None,
        "statement": str(entry["statement"]),
        "evidence": consumer.sources(entry["evidence"]),
    }
    wait.records.append(str(consumer.record(corrections.missing_work(str(entry["outputKey"]), need))))


def _is_owners(file: Path) -> bool:
    """Tell whether only the owner changes a document.

    Returns:
        True in arc42 section 2, and for a requirements document by its class.

    """
    if CONSTRAINTS in zip(file.parts, file.parts[1:], strict=False):
        return True
    front: re.Match[str] | None = FRONT_MATTER.match(file.read_text(encoding="utf-8"))
    stated: re.Match[str] | None = None if front is None else CLASS_LINE.search(front[1])
    return stated is not None and stated[1] in OWNER_CLASSES


def _document(path: JsonValue, text: JsonValue, roots: tuple[Path, ...]) -> Path:
    """Find a specification or design document that holds a text exactly.

    Returns:
        Its real path.

    Raises:
        RefusedError: It is outside the given folders, does not exist, or does not hold the text.

    """
    stated: Path = Path(str(path))
    file: Path = stated.resolve()
    if not stated.is_absolute() or not any(file.is_relative_to(root) for root in roots) or not file.is_file():
        message: str = f"{path} is no document of the vault or of the pipeline's runs"
        raise RefusedError(message)
    if not isinstance(text, str) or not text.strip() or text not in file.read_text(encoding="utf-8"):
        message = f"{path} does not hold this text exactly: {text}"
        raise RefusedError(message)
    return file


def checked_wrong_spec(entry: dict[str, JsonValue], runs: Path, evidence: list[str]) -> corrections.Problem:
    """Describe wrong specification text once its place and wording are checked.

    Args:
        entry: ``file``, ``wrongText``, ``reason`` and ``authority``, and optionally ``matrixIds``.
        runs: The pipeline's runs folder; an authority there counts beside the vault's documents.
        evidence: The absolute paths that show the problem.

    Returns:
        The problem.

    Raises:
        RefusedError: A text is not where the entry says, or only the owner changes the document.

    """
    roots: tuple[Path, ...] = (vault_root(env_path(ARCH_PATH_ENV)), runs.resolve())
    authority: dict[str, JsonValue] = json_object(entry["authority"])
    file: Path = _document(entry["file"], entry["wrongText"], roots)
    proof: Path = _document(authority["path"], authority["text"], roots)
    if _is_owners(file):
        message: str = f"{file} is the owner's to correct: {entry['reason']}"
        raise RefusedError(message)
    need: corrections.WrongSpecNeed = {
        "file": str(file),
        "wrongText": str(entry["wrongText"]),
        "reason": str(entry["reason"]),
        "authority": {"path": str(proof), "heading": str(authority["heading"]), "text": str(authority["text"])},
        "matrixIds": sorted(set(check_type(entry.get("matrixIds", []), list[str]))),
        "evidence": evidence,
    }
    return corrections.wrong_spec(need)


def wrong_text(consumer: Consumer, entry: dict[str, JsonValue]) -> corrections.Problem:
    """Describe wrong specification text a Task's build found, once its place and wording are checked.

    Args:
        consumer: The Task whose build found it.
        entry: ``file``, ``wrongText``, ``reason`` and ``authority``, and optionally ``matrixIds`` and ``evidence``.

    Returns:
        The problem (:func:`checked_wrong_spec`).

    """
    return checked_wrong_spec(entry, consumer.runs, consumer.sources(entry.get("evidence")))


def _record_wrong(consumer: Consumer, entry: dict[str, JsonValue], wait: Wait) -> None:
    """Record wrong text; the Task waits for its correction only when the failing tests depend on it."""
    blocking: bool = entry["affectsSuite"] is True
    path: Path = consumer.record(wrong_text(consumer, entry), blocking=blocking)
    if blocking:
        wait.records.append(str(path))


def record_diagnosis(run: StepRun, diagnosis: dict[str, JsonValue]) -> Wait:
    """Record every problem a diagnosis names, whatever its route.

    Args:
        run: The step that applies the diagnosis.
        diagnosis: The accepted diagnosis.

    Returns:
        What the Task still waits for: the records not settled for it, and its open producers.

    """
    consumer: Consumer = consumer_of(run, str(artifact_file(run, "prerequisiteDiagnosis")))
    wait: Wait = Wait()
    writers = {"producers": _record_producer, "missing": _record_missing, "wrongSpecs": _record_wrong}
    entries = [(name, entry) for name in writers for entry in check_type(diagnosis.get(name, []), list[JsonValue])]
    for name, entry in entries:
        try:
            writers[name](consumer, json_object(entry), wait)
        except (RefusedError, corrections.CorrectionError) as error:
            _refused(consumer, "prerequisite-carried", str(error))
    return Wait(
        [path for path in wait.records if not corrections.settled(corrections.read(Path(path)), consumer.bead.id)],
        [task for task in wait.producers if not consumer.graph.beads[task].closed],
    )


def _refused(consumer: Consumer, kind: Literal["prerequisite-carried", "contract-finding"], detail: str) -> None:
    record_for_run(
        consumer.run,
        consumer.bead.parent or consumer.bead.id,
        kind=kind,
        detail=detail,
        evidence=(consumer.evidence,),
    )


def record_findings(run: StepRun, review: str, findings: list[JsonValue]) -> None:
    """Record the wrong text a review names exactly; the build goes on, and no Task waits for it.

    A contract finding that names no exact text stays a finding only, as does one whose text is
    not where it says.

    Args:
        run: The step that routes the review.
        review: The artifact name of the review.
        findings: Its findings, with the owners the review gave them.

    """
    stated: list[JsonValue] = [
        found[SPECIFICATION]
        for found in (json_object(finding) for finding in findings)
        if found.get("owner") == CONTRACT and SPECIFICATION in found
    ]
    if not stated:
        return
    consumer: Consumer = consumer_of(run, str(artifact_file(run, review)))
    for entry in stated:
        try:
            consumer.record(wrong_text(consumer, json_object(entry)), blocking=False)
        except (RefusedError, corrections.CorrectionError) as error:
            _refused(consumer, "contract-finding", str(error))
