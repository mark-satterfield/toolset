"""Composite lifecycle, phase views and the deterministic completion rule."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
import traceback
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from functools import partial
from operator import itemgetter
from pathlib import Path
from typing import Concatenate, ParamSpec, TypeVar

# The driver surface is defined once, in the pipeline-contracts skill.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "scripts"))
import beadgraph
import elaboration
from elaborationcontracts import Refused, Started
from typeguard import CollectionCheckStrategy, check_type, typechecked

from orchestrator.core.events import EventSink
from orchestrator.core.handback import failure_for
from orchestrator.core.handback_contract import (
    CLASS_ORDER,
    EVENT_KEY,
    FATAL_CLASSES,
    INTERRUPTED_CLASS,
    ITEM_CLASS,
    OTHER_CAUSE,
    PRD_TO_SPEC_PHASES,
    QUOTA_CAUSE,
    RETRYABLE_CAUSES,
    TRANSIENT_CLASS,
    EventName,
    Failure,
    FailureClass,
    OrchestratorEvent,
    PrdToSpecPhase,
    RepositoryFailure,
    parse_diagnostic,
    parse_failure_class,
    phase_event,
)
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.item_args import KEYS, ArgumentKeys
from orchestrator.core.manifest import manifest_path, record_run
from orchestrator.core.models import RunContext, WaitMeter, session_cap, wait_meter
from orchestrator.core.tools import Tools

_ARGUMENT_ERROR: str = "Arguments violate the elaboration_support input contract"
UNCITED_REASON: str = "a thing the Story builds is cited by no Task"
"""The gap of a repository whose Tasks leave something its Story builds uncited."""

(
    ARCHITECTURE_PHASE,
    TRD_AUTHORING_PHASE,
    REPO_SCOPING_PHASE,
    SPEC_AUTHORING_PHASE,
    TASK_DECOMPOSITION_PHASE,
    TASK_EDGES_PHASE,
    FINISH_PHASE,
) = PRD_TO_SPEC_PHASES
"""The phases of one elaboration, in the order the handback contract lists them."""


_LOGGER = logging.getLogger(__name__)


P = ParamSpec("P")
R = TypeVar("R")


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def emit_event(sink: EventSink, event: OrchestratorEvent) -> None:
    """Send one contract-built event through an event sink.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not callable(sink) or not isinstance(event, dict):
        raise TypeError(_ARGUMENT_ERROR)
    name: EventName = event[EVENT_KEY]
    facts: dict[str, JsonValue] = {key: value for key, value in json_object(event).items() if key != EVENT_KEY}
    sink(name, **facts)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def enter_phase(
    context: RunContext,
    sink: EventSink,
    phase: PrdToSpecPhase,
    step: str,
    repository: str | None = None,
) -> None:
    """Record that a step of one phase begins: on the run context and as a phase event.

    Args:
        context: The run context; its stage becomes the phase, which names the phase of the
            sessions the step starts.
        sink: The dispatch's event sink.
        phase: The phase the step belongs to.
        step: What the step is called in the event.
        repository: The repository the step works on, when it works on one.

    """
    context.stage = phase
    emit_event(sink, phase_event(phase, step, repository))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def failed(stage: str, exc: Exception, repository: str = "", *, agent_started: bool = False) -> dict[str, JsonValue]:
    """Preserve and classify a failed phase of this item.

    The failure is the item's own: it is handed back for the driver to decide what it stops, and it
    never requests the run-wide stop (``ATW_STOP_FILE``).

    Returns:
        The phase result with the complete original diagnostic.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(stage, str))
        or not (isinstance(exc, Exception))
        or not (isinstance(repository, str))
        or not (isinstance(agent_started, bool))
    ):
        raise TypeError(_ARGUMENT_ERROR)
    failure: Failure = failure_for(stage, exc, agent_started=agent_started)
    if failure["classification"] == INTERRUPTED_CLASS:
        stage = failure["stage"]
    return json_object({
        "ok": False,
        "stage": stage,
        "headline": str(exc),
        "repository": repository,
        "failure": failure,
    })


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def parallel[T](context: RunContext, jobs: list[Callable[[], T]]) -> list[T]:
    """Run independent jobs from a bounded ready queue and join their results.

    At most ``ATW_ORCH_SESSIONS`` jobs (:func:`session_cap`) run at once; the others wait in the
    queue, not in a thread of their own, and the job's agent sessions still take the dispatch's
    session slots. Results are collected as each job ends; every job runs to its end whatever a
    sibling did, and the dominant failure is raised after all have ended (:func:`_parallel_results`).
    A job's failure is this item's alone: it never requests the run-wide stop (``ATW_STOP_FILE``),
    which would stop every other item's work. Live groups are terminated only on interruption. The
    time each job waited in the queue is recorded in the work directory's wait metrics
    (:func:`wait_meter`).

    Returns:
        Job results in the original submission order.

    Raises:
        TypeError: An argument violates the declared input contract.
        InterruptedError: The owner sent a termination signal.
        KeyboardInterrupt: The owner interrupted the process.
        SystemExit: The process requested immediate termination.

    """
    cleanup: Callable[[], None]
    if not (isinstance(context, RunContext)) or not (isinstance(jobs, list)):
        raise TypeError(_ARGUMENT_ERROR)
    meter: WaitMeter = wait_meter(context.work)

    def invoke(job: Callable[[], T], queued: float) -> T:
        meter.waited("job-queue", time.monotonic() - queued)
        return job()

    pool: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=max(1, min(len(jobs), session_cap())))
    try:
        futures: list[Future[T]] = [pool.submit(invoke, job, time.monotonic()) for job in jobs]
        return _parallel_results(context, futures)
    except InterruptedError, KeyboardInterrupt, SystemExit:
        for cleanup in reversed(context.cleanup):
            cleanup()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _dominance(context: RunContext, error: BaseException) -> tuple[bool, int]:
    """Rank a concurrent job's failure: its own failure above an interruption, then by severity.

    Returns:
        Whether the failure is not an interruption, then its classification's place in ``CLASS_ORDER``.

    """
    classification: FailureClass = failure_for(context.stage, error, agent_started=bool(context.sessions))[
        "classification"
    ]
    return classification != INTERRUPTED_CLASS, CLASS_ORDER.index(classification)


def _parallel_results[T](context: RunContext, futures: list[Future[T]]) -> list[T]:
    """Collect each job's outcome as it ends, then raise the dominant failure or return the results.

    Returns:
        The results in submission order.

    """
    position: dict[Future[T], int] = {future: index for index, future in enumerate(futures)}
    failed: list[tuple[int, BaseException]] = []
    future: Future[T]
    for future in as_completed(futures):
        error: BaseException | None = future.exception()
        if error is not None:
            failed.append((position[future], error))
    _raise_dominant(context, [error for _, error in sorted(failed, key=itemgetter(0))])
    return [future.result() for future in futures]


def _raise_dominant(context: RunContext, errors: Sequence[BaseException]) -> None:
    """Raise the dominant failure of concurrent jobs, with the others as its notes; nothing when none failed.

    A job's own failure dominates an interruption, so a stop that followed it never hides the real
    cause; among failures of the same kind the more severe classification (``CLASS_ORDER``) wins,
    and of equally dominant failures the earliest job's, in submission order.
    """
    if not errors:
        return
    dominant: BaseException = max(errors, key=partial(_dominance, context))
    notes: list[str] = [
        "Concurrent phase failure:\n" + "".join(traceback.format_exception(error))
        for error in errors
        if error is not dominant
    ]
    for note in notes:
        dominant.add_note(note)
    raise dominant


async def run_together[T](context: RunContext, jobs: Sequence[Callable[[], Awaitable[T]]]) -> list[T]:
    """Run independent coroutine jobs as tasks on the item's loop, at most ``ATW_ORCH_SESSIONS`` at once.

    Every job runs to its end whatever a sibling did, and the dominant failure is raised after all
    have ended (:func:`_raise_dominant`). An interruption runs the dispatch's cleanups before it is
    raised. The time each job waited for its turn is recorded in the wait metrics (:func:`wait_meter`).

    Args:
        context: The run context.
        jobs: The jobs, each a function that returns the coroutine to run.

    Returns:
        Job results in submission order.

    Raises:
        InterruptedError: The owner sent a termination signal.
        KeyboardInterrupt: The owner interrupted the process.
        SystemExit: The process requested immediate termination.

    """
    meter: WaitMeter = wait_meter(context.work)
    turns: asyncio.Semaphore = asyncio.Semaphore(session_cap())

    async def invoke(job: Callable[[], Awaitable[T]], queued: float) -> T:
        async with turns:
            meter.waited("job-queue", time.monotonic() - queued)
            return await job()

    outcomes: list[T | BaseException] = await asyncio.gather(
        *(invoke(job, time.monotonic()) for job in jobs),
        return_exceptions=True,
    )
    errors: list[BaseException] = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
    try:
        _raise_dominant(context, errors)
    except InterruptedError, KeyboardInterrupt, SystemExit:
        for cleanup in reversed(context.cleanup):
            cleanup()
        raise
    return [outcome for outcome in outcomes if not isinstance(outcome, BaseException)]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def lifecycle(  # ruff: ignore[non-pep695-generic-function] - Typeguard requires runtime ParamSpec identity on Python 3.14.
    context: RunContext,
    tools: Tools,
    stage: str,
    operation: Callable[Concatenate[beadgraph.Graph, beadgraph.Writer, str, P], Coroutine[object, object, R]],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    """Apply one tracker lifecycle operation through the deterministic boundary.

    Returns:
        The validated portfolio operation result.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(context, RunContext))
        or not (isinstance(tools, Tools))
        or not (isinstance(stage, str))
        or not (callable(operation))
    ):
        raise TypeError(_ARGUMENT_ERROR)

    dispatch: ArgumentKeys = KEYS

    async def attempt() -> R:
        writer: beadgraph.Writer = beadgraph.Writer(
            beadgraph.bd_port(Path(check_type(context.args[dispatch.KEY_BEADS_REPO_PATH], str))),
        )
        graph: beadgraph.Graph = await tools.beads(stage, beadgraph.load, writer.beads)
        return await tools.beads(stage, operation, graph, writer, context.bead, *args, **kwargs)

    return await tools.retried(stage, attempt)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def epic_judgment(context: RunContext, tools: Tools, stage: str) -> Started | Refused:
    """Judge whether the dispatch's Epic may be elaborated now, from the tracker graph.

    Returns:
        ``elaboration.start``'s result: ``ok`` with the Epic's values, or a named refusal.

    """
    dispatch: ArgumentKeys = KEYS

    async def attempt() -> Started | Refused:
        writer: beadgraph.Writer = beadgraph.Writer(
            beadgraph.bd_port(Path(check_type(context.args[dispatch.KEY_BEADS_REPO_PATH], str))),
        )
        graph: beadgraph.Graph = await tools.beads(stage, beadgraph.load, writer.beads)
        return elaboration.start(graph, writer, context.bead)

    return await tools.retried(stage, attempt)


def _repository_gap(row: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
    spec: dict[str, JsonValue] = json_object(row.get("spec", {}))
    tasks: dict[str, JsonValue] = json_object(row.get("tasks", {}))
    story: dict[str, JsonValue] = json_object(spec.get("story", {}))
    if not spec.get("ok") or not story.get("id"):
        no_tasks: bool = bool(tasks.get("ok")) and not tasks.get("tasks")
        reason: str = "no Tasks, so no Story" if no_tasks else "missing Story"
        return {"repository": row["repository"], "reason": reason, "result": tasks if no_tasks else spec}
    task_rows: list[dict[str, JsonValue]] = check_type(
        tasks.get("tasks", []),
        list[dict[str, JsonValue]],
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    if not tasks.get("ok") or not task_rows or any(not task.get("id") for task in task_rows):
        return {"repository": row["repository"], "reason": "missing Tasks", "result": tasks}
    if json_object(tasks.get("coverage", {})).get("uncitedAfter"):
        return {"repository": row["repository"], "reason": UNCITED_REASON, "result": tasks}
    return None


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def done_rule(
    repositories: list[dict[str, JsonValue]],
    edges_ok: bool,
    unscored: list[JsonValue],
) -> dict[str, JsonValue]:
    """Require a Story, Tasks and coverage of everything the Story builds for every repository.

    Returns:
        Completion status and the exact unmet requirements.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    row: dict[str, JsonValue]
    if not (isinstance(repositories, list)) or not (isinstance(edges_ok, bool)) or not (isinstance(unscored, list)):
        raise TypeError(_ARGUMENT_ERROR)
    gaps: list[JsonValue] = []
    if not repositories:
        gaps.append({"repository": "", "reason": "empty repository span"})
    for row in repositories:
        gap: dict[str, JsonValue] | None = _repository_gap(row)
        if gap is not None:
            gaps.append(gap)
    return {
        "done": not gaps and edges_ok and not unscored,
        "repositories": gaps,
        "edgesWritten": edges_ok,
        "unscored": unscored,
    }


REPOSITORIES_INCOMPLETE_STAGE: str = "repositories-incomplete"


def _repository_failures(rows: list[dict[str, JsonValue]]) -> tuple[list[RepositoryFailure], list[float]]:
    row: dict[str, JsonValue]
    value: dict[str, JsonValue]
    failures: list[RepositoryFailure] = []
    resets: list[float] = []
    for row in rows:
        for value in (json_object(row.get("spec", {})), json_object(row.get("tasks", {}))):
            if not value or value.get("ok"):
                continue
            fact: dict[str, JsonValue] = json_object(value.get("failure", {}))
            reset: JsonValue = fact.get("resumeAt")
            if reset is not None:
                resets.append(check_type(reset, float))
            failure: RepositoryFailure = {
                "repository": check_type(row["repository"], str),
                "stage": check_type(fact.get("stage", value.get("stage", REPOSITORIES_INCOMPLETE_STAGE)), str),
                "cause": check_type(fact.get("cause", OTHER_CAUSE), str),
                "headline": check_type(value.get("headline", "incomplete repository"), str),
            }
            if "classification" in fact:
                failure["classification"] = parse_failure_class(fact["classification"])
            if "diagnostic" in fact:
                failure["diagnostic"] = parse_diagnostic(fact["diagnostic"])
            failures.append(failure)
    return failures, resets


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def repository_failure(rows: list[dict[str, JsonValue]]) -> Failure:
    """Combine repository failures without losing a systemic failure's diagnostic.

    The combined cause is the highest-precedence retryable cause when every repository failed
    on a retryable cause, otherwise ``other``. The classification is the first fatal repository
    classification with its diagnostic, else ``transient`` for a retryable cause, else ``item``.

    Returns:
        Repository evidence, dominant cause and classification.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    failures: list[RepositoryFailure]
    resets: list[float]
    if not (isinstance(rows, list)):
        raise TypeError(_ARGUMENT_ERROR)
    failures, resets = _repository_failures(rows)
    causes: set[str] = {row["cause"] for row in failures}
    cause: str = (
        next((value for value in RETRYABLE_CAUSES if value in causes), OTHER_CAUSE)
        if causes and causes <= set(RETRYABLE_CAUSES)
        else OTHER_CAUSE
    )
    result: Failure = {
        "stage": REPOSITORIES_INCOMPLETE_STAGE,
        "cause": cause,
        "classification": TRANSIENT_CLASS if cause in RETRYABLE_CAUSES else ITEM_CLASS,
        "repositories": failures,
    }
    fatal: RepositoryFailure | None = next(
        (row for row in failures if row.get("classification") in FATAL_CLASSES),
        None,
    )
    if fatal is not None:
        result["classification"] = fatal["classification"]
        if "diagnostic" in fatal:
            result["diagnostic"] = fatal["diagnostic"]
    if resets and cause == QUOTA_CAUSE:
        result["resumeAt"] = max(resets)
    return result


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def record(
    context: RunContext,
    result: dict[str, JsonValue],
    phases: dict[str, JsonValue],
    notes: list[JsonValue],
) -> dict[str, JsonValue]:
    """Persist detailed run evidence separately from the compact wire handback.

    A ``StepError`` from ``record_run`` propagates unchanged when the run record could not be
    read, validated or written.

    Returns:
        The result with its saved detail path and session manifest.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(context, RunContext))
        or not (isinstance(result, dict))
        or not (isinstance(phases, dict))
        or not (isinstance(notes, list))
    ):
        raise TypeError(_ARGUMENT_ERROR)
    dispatch: ArgumentKeys = KEYS
    path: Path = manifest_path(context.work)
    result.update(json_object({"beadId": context.bead, "detailPath": str(path), "sessions": context.sessions}))
    prd: dict[str, JsonValue] = json_object(context.args.get(dispatch.KEY_PRD, {}))
    prd_id: str | None = check_type(prd.get(dispatch.PRD_ID), str | None)
    record_run(context, prd_id, result, phases, notes)
    return result
