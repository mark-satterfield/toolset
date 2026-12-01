"""Bring a journal that stands at an earlier build wait to ``build:correction-ready``.

The one code that names those two kinds of step. A journal is changed through
``step_journal.update_journal``, whose lock and checks hold for the whole change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from step_journal_contract import STATUS_DONE
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import value_artifact
from orchestrator.flows.build_correction_wait import GATE, WAIT
from orchestrator.flows.build_corrections import Wait
from orchestrator.flows.build_state import new_step

if TYPE_CHECKING:
    from step_journal_contract import Journal, Step, StepId

WAITED: Final = {
    "build:prerequisites-ready": "prerequisiteWait",
    "build:prerequisite-elaboration": "prerequisiteElaborationWait",
}
"""Each earlier wait's step kind, and the value its planner recorded for it."""


def _producers(journal: Journal, step: Step) -> list[str]:
    """Read the producer Tasks the planner of an earlier wait recorded; a wait for an Epic has none.

    Returns:
        Their ids.

    Raises:
        StepRefusedError: Its planner recorded no wait, or more than one.

    """
    recorded: list[JsonValue] = [
        artifact["value"]
        for planner in step_journal.steps_in_order(journal)
        if step["id"] in step_journal.planned_by(planner)
        for artifact in planner["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == WAITED[step["script"]]
    ]
    if len(recorded) != 1:
        message: str = f"step {step['id']} has {len(recorded)} recorded waits; it needs one"
        raise step_journal.StepRefusedError(message)
    rows: list[JsonValue] = check_type(json_object(recorded[0])["producers"], list[JsonValue])
    return [check_type(json_object(row)["task"], str) for row in rows]


def move_wait(journal: Journal, moment: str, *, live: bool) -> StepId | None:
    """Move the earlier wait a build journal stands at to the correction gate, in place.

    The gate keeps the step's id, place, inputs and ``again``, and its planner gains the
    ``correctionWait`` value the gate reads: no records, and the producers it recorded. The
    Task's current blockers then decide. The wait of a Task the tracker no longer holds can
    never end, so its step is removed instead, with no value.

    Args:
        journal: The journal; changed in place.
        moment: The present date-time, as ``step_journal.timestamp`` gives it.
        live: Whether the tracker still holds the Task.

    Returns:
        The id of the moved or removed step; None when the journal stands at no earlier wait.

    Raises:
        StepRefusedError: More than one earlier wait is unfinished, or the step or its planner is not
            in the state ``step_journal.change_planned_step`` needs.

    """
    standing: list[Step] = [
        step
        for step in step_journal.steps_in_order(journal)
        if step.get("script") in WAITED and step["status"] != STATUS_DONE
    ]
    if not standing:
        return None
    if len(standing) > 1:
        message: str = f"{journal['bead']} has {len(standing)} unfinished earlier waits; it can stand at one"
        raise step_journal.StepRefusedError(message)
    step: Step = standing[0]
    if not live:
        step_journal.remove_steps(journal, [step["id"]], moment)
        return step["id"]
    wait: Wait = Wait(producers=_producers(journal, step))
    plan = new_step(GATE, "Wait for what the elaboration lane corrects").plan
    return step_journal.change_planned_step(journal, step["id"], plan, value_artifact(WAIT, wait.artifact()))["id"]
