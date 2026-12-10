"""Hold a Task with no build slot and no failure while the elaboration lane corrects what it needs.

``build:correction-ready`` stands where the failing step's diagnosis recorded what the Task waits
for (``correctionWait``). Its check starts no agent. While a record is not settled for the Task, or
an open Task blocks it, the Task is handed back ``stopped-until-changed`` and the gate stays
planned. Then the same gate brings the finished work in and the build continues at the step that
failed. A failure this Task cannot change is held the same way, at ``build:prerequisites-suite``:
each later dispatch runs the suite again, and an agent judges it only when its result or the
Task's inputs changed; one that waits for another Story's deployment also ends its hold when that
Story closes (:func:`stop_awaiting`). A Task whose repository the elaboration lane has not finished creating is
held before its worktree exists (:func:`hold_for_repository`). A record that has left the Task
waiting longer than ``ATW_CORRECTION_STALL_HOURS`` (default 24) gets one ``correction-stalled``
finding that names it and its lane state; nothing is dispatched for it (:func:`report_stalled`).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
import gitutils
from matrixstore import matrix_path, read_matrix
from typeguard import check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.findings import finding, findings_file, record_finding
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import (
    build_hooks,
    build_integrate,
    build_prerequisite_round,
    build_reported,
    build_waits,
    build_workspace,
    repository_creation,
)
from orchestrator.flows.build_sessions import accepted_steps, latest
from orchestrator.flows.build_state import in_dispatch, new_step, workspace_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from finding_contract import Finding, FindingKind
    from matrixstore import Matrix
    from step_journal_contract import Journal

    from orchestrator.core.handback_contract import HoldInputs
    from orchestrator.core.journal_steps import NewStep
    from orchestrator.core.models import RunContext
    from orchestrator.core.tools import Tools

GATE: Final = "build:correction-ready"
WAIT: Final = "correctionWait"
CORRECTED: Final = "correctedText"
REFUSED: Final = "refusedDependencies"
"""The dependencies on other Tasks the elaboration lane refused this Task because each would close a cycle."""
HELD_PARAM: Final = "held"
"""The parameter of ``build:prerequisites-suite`` that names the held failure's inputs fingerprint."""
AWAITED_PARAM: Final = "awaited"
"""The parameter of ``build:prerequisites-suite`` that names the Stories whose deployment the held failure awaits."""
SUITE_HELD: Final = "its suite fails for a cause this Task cannot change"
SUITES: Final = frozenset({"redRun", "greenRun"})
STALL_HOURS_ENV: Final = "ATW_CORRECTION_STALL_HOURS"
STALL_HOURS_DEFAULT: Final = "24"
"""How long a correction may leave a Task waiting before it gets its ``correction-stalled`` finding."""
STALLED: Final[FindingKind] = "correction-stalled"
DETAIL_LIMIT: Final = 300
"""The most characters of a record's last attempt detail a stalled finding quotes."""


def _recorded(journal: Journal, name: str) -> JsonValue:
    """Read the latest value a journal's steps recorded under one name.

    Returns:
        The value.

    """
    return [
        artifact["value"] if artifact["kind"] == "value" else artifact["path"]
        for step in step_journal.steps_in_order(journal)
        if step["status"] in {"done", "running"}
        for artifact in step["artifacts"]
        if artifact["name"] == name
    ][-1]


def _unsettled(records: Iterable[Path], task: str) -> list[Path]:
    """List the records a Task still waits for; one that cannot be read is not settled.

    A record that no longer exists holds nothing: the suite runs again and shows what is needed.

    Returns:
        Their files.

    """
    waited: list[Path] = []
    for path in records:
        if not path.is_file():
            continue
        try:
            done: bool = corrections.settled(corrections.read(path), task)
        except corrections.CorrectionError:
            done = False
        if not done:
            waited.append(path)
    return waited


def _waited(wait: dict[str, JsonValue], runs: Path, task: str) -> list[Path]:
    """List the records a wait names, and those they turned into.

    Returns:
        Their files, each once.

    """
    named: list[Path] = [Path(name) for name in check_type(wait["records"], list[str])]
    return list(dict.fromkeys([*named, *corrections.replacing(runs, named, task)]))


def waiting(context: RunContext, path: Path, journal: Journal, tools: Tools) -> dict[str, JsonValue] | None:
    """Hand the Task back while its journal stands at the gate and what it waits for is not there.

    Args:
        context: The dispatch context.
        path: The Task's journal file.
        journal: The journal.
        tools: The command boundary.

    Returns:
        The ``stopped-until-changed`` handback; None when the next step can run.

    """
    next_step = step_journal.next_step(journal)
    if next_step is None or next_step.get("script") != GATE:
        return None
    wait: dict[str, JsonValue] = json_object(_recorded(journal, WAIT))
    records: list[Path] = _waited(wait, path.parent.parent, context.bead)
    tree: Path = Path(check_type(_recorded(journal, "worktree"), str))
    graph: beadgraph.Graph = tools.portfolio_read(GATE, beadgraph.load, control_repo(), with_description=True)
    inputs: HoldInputs = build_waits.hold_inputs(graph, context.bead, tree, records)
    unsettled: list[Path] = _unsettled(records, context.bead)
    blockers: list[str] = [
        task for task in graph.beads[context.bead].blockers if task in graph.beads and not graph.beads[task].closed
    ]
    if not unsettled and not blockers:
        return None
    report_stalled(context, unsettled)
    headline: str = f"{context.bead} waits for " + ", ".join(
        [*(f"correction {name.stem}" for name in unsettled), *sorted(blockers)],
    )
    cause: StepError = StepError(GATE, OTHER_CAUSE, (headline,))
    held: build_hooks.TaskHeldError = build_hooks.TaskHeldError(
        headline,
        cause,
        {"worktree": str(tree), "refs": []},
        inputs,
    )
    return build_hooks.held_handback(context, path, held)


def report_stalled(context: RunContext, unsettled: Sequence[Path]) -> None:
    """Record one ``correction-stalled`` finding for each record that has left the Task waiting too long.

    The finding names the record and its lane state: its status, its attempts and the last one's
    outcome. It is recorded once per record and Task, and it dispatches nothing.

    Args:
        context: The dispatch context of the waiting Task.
        unsettled: The records the Task still waits for.

    """
    limit: datetime = datetime.now(UTC) - timedelta(hours=float(os.environ.get(STALL_HOURS_ENV, STALL_HOURS_DEFAULT)))
    known: set[str] = _reported(context)
    readable: list[tuple[Path, corrections.Correction]] = [
        (path, record) for path in unsettled if str(path) not in known and (record := _readable(path)) is not None
    ]
    entries: list[Finding] = [
        finding(
            context.bead,
            context.bead,
            stage=GATE,
            kind=STALLED,
            detail=_lane_state(record, context.bead),
            evidence=(str(path),),
        )
        for path, record in readable
        if _waiting_since(record, context.bead) < limit
    ]
    for entry in entries:
        record_finding(context.work.parent, entry, None)


def _readable(path: Path) -> corrections.Correction | None:
    """Read a record, or nothing when it cannot be read.

    Returns:
        The record; None when it cannot be read.

    """
    try:
        return corrections.read(path)
    except corrections.CorrectionError:
        return None


def _reported(context: RunContext) -> set[str]:
    """List the records this Task already has a ``correction-stalled`` finding for.

    Returns:
        The records' files, as the findings name them.

    """
    path: Path = findings_file(context.work.parent, context.bead)
    lines: list[str] = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    found: list[dict[str, JsonValue]] = [json_object(json.loads(line)) for line in lines if STALLED in line]
    return {
        str(evidence)
        for entry in found
        if entry.get("kind") == STALLED and entry.get("owner") == context.bead
        for evidence in check_type(entry.get("evidence", []), list[JsonValue])
    }


def _waiting_since(record: corrections.Correction, task: str) -> datetime:
    """Read when a record began to leave a Task waiting.

    Returns:
        When the Task's row was recorded, else when the record was created.

    """
    stated: str = next((row["recordedAt"] for row in record["waiting"] if row["task"] == task), record["createdAt"])
    return datetime.fromisoformat(stated)


def _lane_state(record: corrections.Correction, task: str) -> str:
    """Describe where a record stands in the elaboration lane, for its stalled finding.

    Returns:
        The record, how long it has left the Task waiting, its status and its last attempt.

    """
    attempts: list[corrections.Attempt] = record["attempts"]
    last: str = (
        "no attempt yet"
        if not attempts
        else f"last attempt {attempts[-1]['outcome'] or 'unfinished'}: {attempts[-1]['detail'][:DETAIL_LIMIT]}"
    )
    return (
        f"correction {record['id']} ({record['kind']}) has left {task} waiting since "
        f"{_waiting_since(record, task).isoformat()}: status {record['status']}, {len(attempts)} attempts, {last}"
    )


def ready(run: StepRun) -> Completion:
    """Bring the finished work in and continue at the step that failed.

    The integration also plans the upgrade to a package its producers released. Corrected text is
    recorded, so the next judgment of the suite sends a test that holds the old text to its author;
    so is each dependency refused for a cycle, so it sends a test that needs that producer's output
    to its author too: the producer waits for this Task and builds that output after it.

    Returns:
        The integration, then the suite or the baseline again.

    """
    again: str = check_type(run.params()["again"], str)
    wait: dict[str, JsonValue] = json_object(latest(run, WAIT))
    paths: list[Path] = _waited(wait, run.journal_path.parent.parent, str(run.bead))
    found: list[corrections.Correction] = [corrections.read(path) for path in paths if path.is_file()]
    corrected: list[JsonValue] = [
        {"record": record["id"], **json_object(record["need"])} for record in found if record["kind"] == "wrong-spec"
    ]
    refused: list[JsonValue] = [
        {
            "record": record["id"],
            "producer": row["producer"],
            "output": json_object(record["need"]).get("output"),
            "cycle": list(row["cycle"]),
        }
        for record in found
        for row in (record["result"]["refused"] if record["result"] else [])
        if row["consumer"] == run.bead
    ]
    integration: NewStep = new_step(
        build_integrate.STAGE,
        "Bring in the work this Task waited for",
        {"again": again},
    )
    planned: Completion = build_prerequisite_round.continuation(run, again, integration)
    recorded: tuple[tuple[str, list[JsonValue]], ...] = ((CORRECTED, corrected), (REFUSED, refused))
    return Completion(
        artifacts=tuple(value_artifact(name, value) for name, value in recorded if value),
        add=planned.add,
    )


def stop(
    run: StepRun,
    again: str,
    finding: tuple[str, FindingKind, str],
    evidence: Sequence[str],
    fingerprint: str,
) -> Completion:
    """Stop at a failure no correction of this Task can change, with no implementer and no failure.

    Args:
        run: The current build step.
        again: The phase the diagnosis resumes.
        finding: The finding's owner bead, kind and detail.
        evidence: The finding's evidence.
        fingerprint: The inputs fingerprint of the failure.

    Returns:
        The suite step that holds the Task; for a failing setup, the baseline, which measures
        without it; for a report, the step that takes it.

    """
    owner, kind, detail = finding
    record_for_run(run, owner, kind=kind, detail=detail, evidence=tuple(evidence))
    return _held_suite(run, again, {"again": again, HELD_PARAM: fingerprint})


def stop_awaiting(
    run: StepRun,
    again: str,
    finding: tuple[str, FindingKind, str],
    evidence: Sequence[str],
    awaited: Sequence[str],
) -> Completion:
    """Stop at a failure that waits for other Stories' deployments, as :func:`stop` does.

    The held suite also names the Stories whose deployment creates what the failing tests need, so
    the hold ends when one of them closes (``build_waits.hold_inputs``).

    Args:
        run: The current build step, which follows a diagnosis.
        again: The phase the diagnosis resumes.
        finding: The finding's owner bead, kind and detail.
        evidence: The finding's evidence.
        awaited: The producer Stories.

    Returns:
        What :func:`stop` returns.

    """
    owner, kind, detail = finding
    record_for_run(run, owner, kind=kind, detail=detail, evidence=tuple(evidence))
    fingerprint: str = build_prerequisite_round.diagnosis_fingerprint(run)
    return _held_suite(run, again, {"again": again, HELD_PARAM: fingerprint, AWAITED_PARAM: [*awaited]})


def _held_suite(run: StepRun, again: str, params: dict[str, JsonValue]) -> Completion:
    """Plan the step that holds a stopped failure.

    Returns:
        The suite step that holds the Task; for a failing setup, the baseline, which measures
        without it; for a report, the step that takes it.

    """
    if again == build_prerequisite_round.BASELINE:
        return build_prerequisite_round.continuation(run, again)
    if again in build_reported.REPORTS:
        taken: NewStep = build_reported.take_again(again)
        return Completion(add=(build_prerequisite_round.round_group(run, (taken,), again),))
    held: NewStep = new_step(
        build_prerequisite_round.SUITE,
        "Run the suite again when something the failing tests depend on changes",
        params,
    )
    return Completion(add=(build_prerequisite_round.round_group(run, (held,), again),))


def before_suite(run: StepRun, again: str) -> Completion | None:
    """Prepare a held suite run: bring in work that arrived, or hold a failure this dispatch already measured.

    Args:
        run: The ``build:prerequisites-suite`` step.
        again: The phase it resumes.

    Returns:
        The integration and this step again; None when the suite runs now.

    """
    if HELD_PARAM not in run.params():
        return None
    integration: Completion | None = build_integrate.before(
        run,
        new_step(build_prerequisite_round.SUITE, "Run the suite with that work", dict(run.params())),
    )
    if integration is not None:
        return integration
    measured: bool = any(
        in_dispatch(run, step) and any(artifact["name"] in SUITES for artifact in step["artifacts"])
        for step in accepted_steps(run)
    )
    if measured:
        hold_if_same_inputs(run, again, run.params()[HELD_PARAM], SUITE_HELD)
    return None


def hold_if_unchanged(run: StepRun, again: str, suite: dict[str, JsonValue], previous: dict[str, JsonValue]) -> None:
    """Hold a held Task whose suite fails as before on unchanged inputs, before any agent judges it.

    Args:
        run: The ``build:prerequisites-suite`` step.
        again: The phase it resumes.
        suite: The result it just measured.
        previous: The latest accepted result.

    """
    same: bool = all(suite.get(name) == previous.get(name) for name in ("exitCode", "failing"))
    if HELD_PARAM in run.params() and suite.get("exitCode") != 0 and same:
        hold_if_same_inputs(run, again, run.params()[HELD_PARAM], SUITE_HELD)


def hold_for_repository(run: StepRun, repository: Path, story: str) -> None:
    """Hold the Task, before its worktree exists, while its repository's creation is unfinished.

    The creation's record is written or gains the Task, and the elaboration lane runs it. What ends
    the hold is read before the record is checked, so no change falls between the two. A repository
    whose record is done, or that no stack names, is left to the worktree's own checks.

    Args:
        run: The ``build:workspace`` step.
        repository: The Task's repository.
        story: Its Story, whose worktree the hold names; it does not exist yet.

    Raises:
        TaskHeldError: The creation is unfinished.

    """
    stage: str = run.step["script"]
    task: str = str(run.bead)
    if not repository_creation.unfinished(repository_creation.inventory_row(run.tools, repository.name)):
        return
    graph: beadgraph.Graph = run.tools.portfolio_read(stage, beadgraph.load, control_repo(), with_description=True)
    epic: beadgraph.Bead | None = graph.epic_of(task)
    matrix: Matrix = run.tools.portfolio_read(stage, read_matrix, matrix_path(None, os.environ))
    path: Path | None = repository_creation.record_unfinished(
        matrix,
        run.journal_path,
        story if epic is None else epic.id,
        repository.name,
        corrections.waiting(task, story, str(run.journal_path), blocking=True),
    )
    if path is None:
        return
    tree: Path = Path(gitutils.planned_path(str(repository), build_workspace.tree_name(repository, story), None))
    records = corrections.blocking_records(run.journal_path.parent.parent, task)
    inputs: HoldInputs = build_waits.hold_inputs(graph, task, tree, records)
    if corrections.settled(corrections.read(path), task):
        return
    headline: str = f"{task} waits for correction {path.stem}: the creation of {repository.name} is unfinished"
    cause: StepError = StepError(stage, OTHER_CAUSE, (headline, str(path)))
    raise build_hooks.TaskHeldError(headline, cause, {"worktree": str(tree), "refs": []}, inputs)


def hold_if_same_inputs(run: StepRun, again: str, held: JsonValue, reason: str) -> None:
    """Hold the Task until one of its inputs changes, if none has.

    What ends the hold is read before the inputs are compared, so no change falls between the two.
    The Stories a held suite awaits (its ``awaited`` parameter, :func:`stop_awaiting`) are among
    those inputs: the hold ends when one of them closes.

    Args:
        run: The step that cannot go on.
        again: The phase its diagnosis resumes.
        held: The inputs fingerprint of that diagnosis.
        reason: Why the Task cannot go on.

    Raises:
        TaskHeldError: The inputs are unchanged.

    """
    tree: Path = workspace_of(run).tree
    graph: beadgraph.Graph = run.tools.portfolio_read(
        run.step["script"],
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    records = corrections.blocking_records(run.journal_path.parent.parent, str(run.bead))
    awaited: list[str] = check_type(run.params().get(AWAITED_PARAM, []), list[str])
    inputs: HoldInputs = build_waits.hold_inputs(graph, str(run.bead), tree, records, awaited)
    if build_prerequisite_round.problem_fingerprint(run, again)[0] != held:
        return
    headline: str = f"{run.bead} waits: {reason}, and nothing changed"
    cause: StepError = StepError(run.step["script"], OTHER_CAUSE, (headline, str(latest(run, "prerequisiteDiagnosis"))))
    raise build_hooks.TaskHeldError(
        headline,
        cause,
        {"worktree": str(tree), "refs": []},
        inputs,
    )


HANDLERS: Final = {GATE: ready}
"""The build script keys this module handles."""
