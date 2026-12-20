"""The plan change a step's result makes.

:func:`apply_completion` records the whole of one step's result in a plan, for the one write the
runner makes when a step's output is accepted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, assert_never

from typeguard import CollectionCheckStrategy, typechecked

from . import step_journal
from .journal_steps import (
    AFTER_THIS,
    UNDER_CONTAINER,
    UNDER_THIS,
    Completion,
    NewStep,
    StepGroup,
    value_artifact,
)

# isort: split
# step_journal puts the pipeline-contracts scripts directory on sys.path; the contract import follows it.
from step_journal_contract import (
    Artifact,
    Journal,
    JsonValue,
    Step,
    StepId,
    StepPlan,
    ValueArtifact,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

type ChildBeadType = Literal["story", "task"]


def _plan(new: NewStep, completing: StepId) -> StepPlan:
    """Turn one planned step into the step plan the journal takes.

    Returns:
        The plan with its child plans, and with the completing step among its inputs when the
        step is handed parameters.

    """
    plan: StepPlan = {"description": new.plan["description"], "purpose": new.plan["purpose"]}
    if "ref" in new.plan:
        plan["ref"] = new.plan["ref"]
    if "agent" in new.plan:
        plan["agent"] = new.plan["agent"]
    if "script" in new.plan:
        plan["script"] = new.plan["script"]
    inputs: list[str] = list(new.plan.get("inputs", []))
    if new.params is not None and completing not in inputs:
        inputs.append(completing)
    if inputs:
        plan["inputs"] = inputs
    children: list[StepPlan] = [_plan(child, completing) for child in new.children] or list(new.plan.get("steps", []))
    if children:
        plan["steps"] = children
    return plan


def _records(planned: Sequence[NewStep], added: Sequence[Step], *, outermost: bool) -> list[ValueArtifact]:
    """Build the record of each step a result planned.

    Returns:
        One ``for <step id>`` value artifact per step added at the place the group names, and per
        step below one of those that is handed parameters; its value is the parameters, or an
        empty object.

    """
    records: list[ValueArtifact] = []
    new: NewStep
    step: Step
    for new, step in zip(planned, added, strict=True):
        if outermost or new.params is not None:
            params: dict[str, JsonValue] = dict(new.params or {})
            records.append(value_artifact(step_journal.planned_for_name(step["id"]), params))
        if new.children:
            records.extend(_records(new.children, step["steps"], outermost=False))
    return records


def _add_groups(journal: Journal, step_id: StepId, groups: Sequence[StepGroup], moment: str) -> None:
    """Add the steps a result plans, and record each added step on the completing step.

    Args:
        journal: The journal; changed in place.
        step_id: The running step whose result plans the steps.
        groups: The planned steps, by the place they go.
        moment: The present date-time, as ``step_journal.timestamp`` gives it.

    """
    parent: Step | None = step_journal.parent_step(journal, step_id)
    follows: StepId = step_id
    group: StepGroup
    for group in groups:
        plans: list[StepPlan] = [_plan(new, step_id) for new in group.steps]
        added: list[Step]
        if group.where == AFTER_THIS:
            added = step_journal.add_steps(
                journal,
                plans,
                moment,
                parent=None if parent is None else parent["id"],
                after=group.follows or follows,
            )
            if group.follows is None:
                follows = added[-1]["id"]
        elif group.where == UNDER_THIS:
            added = step_journal.add_steps(journal, plans, moment, parent=step_id)
        elif group.where == UNDER_CONTAINER:
            added = step_journal.add_steps(
                journal,
                plans,
                moment,
                parent=group.container,
                after=group.follows,
            )
        else:
            assert_never(group.where)
        record: ValueArtifact
        for record in _records(group.steps, added, outermost=True):
            step_journal.record_artifact(journal, step_id, record)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def apply_completion(journal: Journal, step_id: StepId, completion: Completion, moment: str) -> Step:
    """Record one step's result in a journal: the whole of it, for one journal write.

    The step's artifacts are recorded, every planned step is added, each added step is recorded
    on the completing step as the value artifact :func:`step_journal.planned_for_name` names, each
    step the result names to run again is set back (``step_journal.replan_step``), each step it
    names to drop is taken out (``step_journal.remove_steps``), and the step is marked done
    unless it waits for child steps planned under it. A change the journal refuses raises
    ``StepRefusedError``, and nothing is written.

    Args:
        journal: The journal; changed in place.
        step_id: The running step whose result this is.
        completion: What the result records.
        moment: The present date-time, as ``step_journal.timestamp`` gives it.

    Returns:
        The step after the change.

    """
    artifact: Artifact
    for artifact in completion.artifacts:
        step_journal.record_artifact(journal, step_id, artifact)
    _add_groups(journal, step_id, completion.add, moment)
    again: StepId
    for again in completion.again:
        step_journal.replan_step(journal, again, moment)
    if completion.drop:
        step_journal.remove_steps(journal, completion.drop, moment)
    if completion.stays_running:
        return step_journal.find_step(journal, step_id)
    return step_journal.finish_step(journal, step_id, moment)
