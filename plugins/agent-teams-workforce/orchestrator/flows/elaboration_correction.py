"""Run the correction records an Epic owns, each from its own journal.

The Epic, its elaboration state and its journal are never read or changed here. A record's failure
is that record's alone, and the next record still runs. Only a stop, and the account limit, which
every record would meet, end the dispatch.
"""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

from beads_contract import BdTimeoutError
from gitutils import GitError
from jsonschema import ValidationError
from naming_command import NamingCommandError
from specui import SpecUiError
from step_journal_contract import (
    BEAD_TYPE_EPIC,
    JOURNAL_SUFFIX,
    PIPELINE_ELABORATION,
    STATUS_DONE,
    BeadId,
    Journal,
    Step,
    StepId,
    StepPlan,
)
from typeguard import TypeCheckError, check_type

from orchestrator.core import correction_owner, corrections, step_journal
from orchestrator.core.agents import AgentRunner
from orchestrator.core.driver_contracts import dispatch_arguments
from orchestrator.core.events import EventWriter
from orchestrator.core.findings import finding, record_finding
from orchestrator.core.handback import failure_for
from orchestrator.core.handback_contract import API_CAUSE, OTHER_CAUSE, QUOTA_CAUSE, Failure
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_run import JournalRunner, open_journal, unhandled_steps
from orchestrator.core.journal_steps import stage_of
from orchestrator.core.models import StepError
from orchestrator.core.tools import Tools
from orchestrator.flows import (
    correction_apply,
    correction_design,
    correction_resolve,
    correction_review,
    correction_specification,
    correction_tasks,
)
from orchestrator.flows.correction_state import APPLY, ATTEMPT, REGISTRY, RESOLVE, left_inputs, read_facts
from orchestrator.flows.deploy_support import handback

if TYPE_CHECKING:
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import RunContext

LOGGER: Final = logging.getLogger(__name__)
STAGE: Final = "elaboration-correction"
FIRST_STEP: Final[dict[corrections.Action, str]] = {"correct": RESOLVE, "apply": APPLY}
"""The step each kind of attempt starts with."""
RECORD_ERRORS: Final = (
    StepError,
    TypeCheckError,
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    BdTimeoutError,
    GitError,
    SpecUiError,
    ValidationError,
    NamingCommandError,
)
"""What a correction step raises, its error or the type it derives from. It costs its record, never another's."""
ACCOUNT_CAUSES: Final = frozenset({QUOTA_CAUSE, API_CAUSE})

correction_resolve.attach(REGISTRY)
correction_design.attach(REGISTRY)
correction_review.attach(REGISTRY)
correction_specification.attach(REGISTRY)
correction_tasks.attach(REGISTRY)
correction_apply.attach(REGISTRY)


class Outcome(TypedDict):
    """What one record's correction came to."""

    record: str
    outcome: str
    detail: str
    failure: Failure | None


def step_registry() -> Registry:
    """Give the code of every step of a correction's journal.

    Returns:
        The registry that the correction steps' modules fill.

    """
    return REGISTRY


def outermost_steps() -> list[StepPlan]:
    """Plan a new correction's journal.

    Returns:
        ``correction.resolve``, whose result plans the rest.

    """
    return [
        {
            "description": "Resolve what the record still needs",
            "purpose": "Only what does not exist yet is written",
            "script": RESOLVE,
            "inputs": [],
        },
    ]


def start_attempt(journal: Journal, attempt: corrections.Attempt) -> None:
    """Set back the step a new attempt starts with, when only an earlier attempt finished it.

    An earlier apply that planned another apply removes it when it is set back. Every accepted
    output stays in the correction's work folder, so a session planned again with unchanged inputs
    is recorded from its output, and one with other inputs corrects it.

    Args:
        journal: The record's journal; changed in place.
        attempt: The attempt to run.

    """
    earlier: list[Step] = [
        step
        for step in step_journal.steps_in_order(journal)
        if step.get("script") == FIRST_STEP[attempt["action"]]
        and step["status"] == STATUS_DONE
        and not any(
            held["kind"] == "value" and held["name"] == ATTEMPT and held["value"] == attempt["startedAt"]
            for held in step["artifacts"]
        )
    ]
    for step in earlier:
        _replan_present(journal, step["id"])


def _replan_present(journal: Journal, step_id: StepId) -> None:
    """Set a step back to planned, unless an earlier step set back already removed it with the steps it planned."""
    if not any(held["id"] == step_id for held in step_journal.steps_in_order(journal)):
        return
    step_journal.replan_step(journal, step_id, step_journal.timestamp())


def _runner(context: RunContext, path: Path, attempt: corrections.Attempt) -> JournalRunner:
    """Open a record's journal where its attempt begins.

    Returns:
        Its runner.

    """
    journal: Path = Path(attempt["journal"])
    journal.parent.mkdir(parents=True, exist_ok=True)
    runner: JournalRunner = open_journal(
        journal.parent,
        BeadId(journal.name.removesuffix(JOURNAL_SUFFIX)),
        BEAD_TYPE_EPIC,
        PIPELINE_ELABORATION,
        outermost_steps(),
        AgentRunner(context, emit=EventWriter()),
        Tools(journal.parent / correction_owner.WORK_FOLDER / "evidence" / path.stem),
        REGISTRY,
    )
    step_journal.update_journal(runner.path, partial(start_attempt, attempt=attempt))
    return runner


def _correct(context: RunContext, path: Path) -> Outcome:
    """Run one record's attempt to its end, or to where it stops.

    ``correction.apply`` finishes the record as done once everything it wrote is read back.

    Returns:
        The outcome; ``not-eligible`` when nothing is left to run.

    Raises:
        StepError: Every step is done and the record is not.

    """
    journal: Path = _journal(context, path)
    tools: Tools = Tools(journal.parent / correction_owner.WORK_FOLDER / "evidence" / "start")
    attempt: corrections.Attempt | None = corrections.begin(
        path,
        read_facts(tools, STAGE),
        journal,
    )
    if attempt is None:
        return {"record": path.stem, "outcome": "not-eligible", "detail": "", "failure": None}
    _runner(context, path, attempt).run()
    record: corrections.Correction = corrections.read(path)
    if record["status"] != "done":
        raise StepError(APPLY, OTHER_CAUSE, (f"every step of {path} is done and the record is {record['status']}",))
    return {"record": path.stem, "outcome": "done", "detail": record["attempts"][-1]["detail"], "failure": None}


def uses_attempt(failure: Failure, journal: Path) -> bool:
    """Tell whether a failure is the correction's own, which uses its attempt.

    Args:
        failure: The classified failure.
        journal: The record's journal.

    Returns:
        False for one that clears with time, a pipeline defect, and a step that has no code.

    """
    if failure["classification"] != "item" or not journal.is_file():
        return False
    unhandled: list[Step] = unhandled_steps(step_journal.read_journal(journal), REGISTRY)
    return failure["stage"] not in {stage_of(step) for step in unhandled}


def _journal(context: RunContext, path: Path) -> Path:
    """Name a record's journal: the one it has, else the one it gets under this dispatch's Epic.

    Returns:
        Its path.

    """
    return correction_owner.journal_file(path.parent.parent, path.stem, context.bead)


def _classified(context: RunContext, path: Path, exc: Exception, sessions: int) -> Failure:
    """Classify one record's error, and raise it again when it ends the dispatch.

    Returns:
        The failure, when it is this record's alone.

    """
    started: bool = any(row.get("startedAt") for row in context.sessions[sessions:])
    failure: Failure = failure_for(STAGE, exc, agent_started=started)
    if failure["classification"] == "interrupted" or failure["cause"] in ACCOUNT_CAUSES:
        raise exc
    LOGGER.error("The correction of %s failed", path, exc_info=exc)
    return failure


def _unfinished(path: Path, failure: Failure, exc: Exception) -> Outcome:
    return {
        "record": path.stem,
        "outcome": "unfinished",
        "detail": f"{failure['stage']}: {exc}",
        "failure": failure,
    }


def _failed(context: RunContext, path: Path, exc: Exception, failure: Failure) -> Outcome:
    """Finish one record's attempt as failed, with its finding, only when the failure used it.

    Returns:
        The outcome, with the failure when the attempt goes on at the next dispatch.

    """
    detail: str = f"{failure['stage']}: {exc}"
    if not uses_attempt(failure, _journal(context, path)):
        return _unfinished(path, failure, exc)
    tools: Tools = Tools(_journal(context, path).parent / correction_owner.WORK_FOLDER / "evidence" / "failed")
    corrections.finish(path, "failed", detail, left=left_inputs(path, tools, STAGE))
    entry = finding(
        context.bead,
        context.bead,
        stage=failure["stage"],
        kind="correction-failed",
        detail=" ".join(f"{path.stem}: {detail}".split()),
        evidence=(str(path),),
    )
    record_finding(context.work.parent, entry, EventWriter())
    return {"record": path.stem, "outcome": "failed", "detail": detail, "failure": None}


def _attempt(context: RunContext, path: Path) -> Outcome:
    sessions: int = len(context.sessions)
    try:
        return _correct(context, path)
    except RECORD_ERRORS as exc:
        failure: Failure = _classified(context, path, exc, sessions)
        try:
            return _failed(context, path, exc, failure)
        except RECORD_ERRORS as later:
            return _unfinished(path, _classified(context, path, later, sessions), later)


def run(context: RunContext) -> dict[str, JsonValue]:
    """Run each record the dispatch names, in order, whatever became of the one before it.

    Returns:
        The handback: ok unless a record's attempt could not be run to its end. A record whose
        attempt failed is finished and recorded as a finding, so it is not dispatched again
        until its inputs change. The first failure of the others is the handback's failure.

    """
    paths: list[Path] = [
        Path(path) for path in check_type(context.args[dispatch_arguments().KEY_CORRECTIONS], list[str])
    ]
    context.work.mkdir(parents=True, exist_ok=True)
    outcomes: list[Outcome] = [_attempt(context, path) for path in paths]
    counted: dict[str, int] = {}
    for row in outcomes:
        counted[row["outcome"]] = counted.get(row["outcome"], 0) + 1
    headline: str = "Corrections: " + ", ".join(f"{count} {name}" for name, count in counted.items())
    failure: Failure | None = next((row["failure"] for row in outcomes if row["failure"] is not None), None)
    fields: dict[str, JsonValue] = json_object({"lifecycleDone": False, "corrections": outcomes})
    if failure is None:
        return handback(context, "finish", headline, **fields)
    return handback(
        context,
        failure["stage"],
        headline,
        ok=False,
        failure=json_object(dict(failure)),
        **fields,
    )
