"""A flow's step plan in memory, each step keyed by :mod:`atw.beads.completion`.

The plan is held as a :class:`Journal`, so step code reads it as it reads a step journal. A step built
from a key has the id ``uuid5(STEP_ID_NAMESPACE, key)``, the same on every attempt; a step that code
adds while a flow runs keeps the id it was given and is keyed by its place among its siblings. A
completion record (:class:`Completion`) applied to a plan marks its step done, restores its artifacts
and adds the steps it planned under and after itself, skipping a step whose key is already among its
siblings. :func:`Plan.completion` writes the same record back from the plan.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from atw.beads.completion import PLANNED_FOR_PREFIX, Completion, PlannedStep, sibling_positions, step_key
from typeguard import check_type

# isort: split
# The orchestrator package puts the pipeline-contracts scripts directory on sys.path.
from step_journal_contract import (
    FORMAT_VERSION,
    STATUS_DONE,
    STATUS_PLANNED,
    Artifact,
    BeadId,
    BeadType,
    Journal,
    JsonValue,
    Pipeline,
    Step,
    StepId,
    StepPlan,
    validate_artifact,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

STEP_ID_NAMESPACE: Final = uuid.UUID("6f1d3c52-8a0e-4b7e-9c41-2d5a7e3b9f10")
"""The namespace of the step ids derived from step keys."""
AGENT_PREFIX: Final = "agent-teams-workforce:"
"""The prefix a plan may give this plugin's agents; a step names its agent without it."""


class ProgressError(ValueError):
    """A step cannot be recorded: it is not in the plan or is not done."""


def step_id_of(key: str) -> StepId:
    """Return the id of the step a key names; the same on every attempt.

    Args:
        key: The step key.

    Returns:
        A UUID-formed step id.

    """
    return StepId(str(uuid.uuid5(STEP_ID_NAMESPACE, key)))


def _name(description: str, agent: str, script: str) -> str:
    return script or agent or description


def _step_name(step: Step) -> str:
    return _name(step["description"], step.get("agent", ""), step.get("script", ""))


def _walk(steps: Sequence[Step]) -> Iterator[Step]:
    for step in steps:
        yield step
        yield from _walk(step["steps"])


def _places(siblings: list[Step]) -> Iterator[tuple[list[Step], int]]:
    for index, step in enumerate(siblings):
        yield siblings, index
        yield from _places(step["steps"])


def _free_key(parent_key: str, position: str, used: set[str]) -> str:
    key: str = step_key(parent_key, position)
    number: int = 1
    while key in used:
        number += 1
        key = step_key(parent_key, f"{position}#{number}")
    used.add(key)
    return key


def step_keys(flow: str, journal: Journal, known: Mapping[StepId, str]) -> dict[StepId, str]:
    """Key every step of a plan.

    A step in ``known`` keeps its key; any other step is keyed by its place among its siblings. A
    place whose key another step already holds takes the next free ``#<n>``.

    Args:
        flow: The flow name, the key of the plan's root.
        journal: The plan.
        known: The keys the steps built from records were given.

    Returns:
        The key of every step, by step id.

    """
    keys: dict[StepId, str] = {}
    used: set[str] = set(known.values())
    pending: list[tuple[str, list[Step]]] = [(flow, journal["steps"])]
    while pending:
        parent_key, siblings = pending.pop(0)
        positions: list[str] = sibling_positions([(_step_name(step), step["description"]) for step in siblings])
        placed: dict[StepId, str] = {
            step["id"]: known.get(step["id"]) or _free_key(parent_key, position, used)
            for step, position in zip(siblings, positions, strict=True)
        }
        keys.update(placed)
        pending.extend((placed[step["id"]], step["steps"]) for step in siblings)
    return keys


def _plan_name(plan: StepPlan) -> str:
    return _name(plan["description"], plan.get("agent", "").removeprefix(AGENT_PREFIX), plan.get("script", ""))


def _from_plans(
    parent_key: str,
    plans: Sequence[StepPlan],
    refs: dict[str, StepId],
    keys: dict[StepId, str],
) -> list[Step]:
    positions: list[str] = sibling_positions([(_plan_name(plan), plan["description"]) for plan in plans])
    built: list[Step] = []
    for plan, position in zip(plans, positions, strict=True):
        key: str = step_key(parent_key, position)
        step_id: StepId = step_id_of(key)
        keys[step_id] = key
        step: Step = {
            "id": step_id,
            "description": plan["description"],
            "purpose": plan["purpose"],
            "status": STATUS_PLANNED,
            "artifacts": [],
            "steps": [],
        }
        if "agent" in plan:
            step["agent"] = plan["agent"].removeprefix(AGENT_PREFIX)
        if "script" in plan:
            step["script"] = plan["script"]
        inputs: list[StepId] = [refs.get(named, StepId(named)) for named in plan.get("inputs", [])]
        if inputs:
            step["inputs"] = inputs
        if "ref" in plan:
            refs[plan["ref"]] = step_id
        step["steps"] = _from_plans(key, plan.get("steps", []), refs, keys)
        built.append(step)
    return built


def _from_planned(planned: PlannedStep, keys: dict[StepId, str], ids: Mapping[str, StepId]) -> Step:
    step_id: StepId = ids.get(planned.key, step_id_of(planned.key))
    keys[step_id] = planned.key
    step: Step = {
        "id": step_id,
        "description": planned.description,
        "purpose": planned.purpose,
        "status": STATUS_PLANNED,
        "artifacts": [],
        "steps": [_from_planned(child, keys, ids) for child in planned.steps],
    }
    if planned.agent:
        step["agent"] = planned.agent
    if planned.script:
        step["script"] = planned.script
    if planned.inputs:
        step["inputs"] = [ids.get(key, step_id_of(key)) for key in planned.inputs]
    return step


def _renamed(document: dict[str, JsonValue], convert: Mapping[str, str]) -> dict[str, JsonValue]:
    name: JsonValue = document.get("name")
    if not isinstance(name, str) or not name.startswith(PLANNED_FOR_PREFIX):
        return document
    planned: str = name.removeprefix(PLANNED_FOR_PREFIX)
    return {**document, "name": f"{PLANNED_FOR_PREFIX}{convert.get(planned, planned)}"}


def _to_artifact(document: Mapping[str, JsonValue], convert: Mapping[str, str]) -> Artifact:
    return validate_artifact(_renamed(dict(document), convert), "a completion record's artifact")


def _to_document(artifact: Artifact, convert: Mapping[str, str]) -> dict[str, JsonValue]:
    document: dict[str, JsonValue] = check_type(json.loads(json.dumps(artifact)), dict[str, JsonValue])
    return _renamed(document, convert)


def _runnable(step: Step) -> bool:
    return not step["steps"] and step["status"] != STATUS_DONE


def _merge(siblings: list[Step], at: int, added: Sequence[Step]) -> None:
    present: set[StepId] = {step["id"] for step in siblings}
    fresh: list[Step] = [step for step in added if step["id"] not in present]
    siblings[at:at] = fresh


@dataclass
class Plan:
    """A flow's plan in memory, with the key of every step built from a key."""

    flow: str
    journal: Journal
    keys: dict[StepId, str] = field(default_factory=dict)

    def find(self, step_id: StepId) -> tuple[list[Step], int] | None:
        """Return the sibling list holding a step and its index there.

        Args:
            step_id: The step.

        Returns:
            The siblings and the index, or None when no step has that id.

        """
        return next((place for place in _places(self.journal["steps"]) if place[0][place[1]]["id"] == step_id), None)

    def ids_by_key(self) -> dict[str, StepId]:
        """Key every step of the plan as it stands, keeping the keys already given.

        Returns:
            The id of each step, by its key.

        """
        return {key: step_id for step_id, key in step_keys(self.flow, self.journal, self.keys).items()}

    def apply(self, completion: Completion) -> bool:
        """Apply one done step's completion record.

        The step is found by its key, so a step that code added to the plan (with an id of its own)
        is found as well as one built from a key.

        Args:
            completion: The record.

        Returns:
            False when no step of the plan has the record's key; True when applied.

        """
        ids: dict[str, StepId] = self.ids_by_key()
        found: tuple[list[Step], int] | None = self.find(ids[completion.key]) if completion.key in ids else None
        if found is None:
            return False
        siblings, index = found
        step: Step = siblings[index]
        self.keys[step["id"]] = completion.key
        step["status"] = STATUS_DONE
        known: dict[str, StepId] = {
            key: ids.get(key, step_id_of(key)) for key in (*completion.inputs, *_planned_keys(completion))
        }
        step["artifacts"] = [_to_artifact(artifact, known) for artifact in completion.artifacts]
        if completion.inputs:
            step["inputs"] = [known[key] for key in completion.inputs]
        _merge(
            step["steps"],
            len(step["steps"]),
            [_from_planned(child, self.keys, known) for child in completion.steps],
        )
        _merge(siblings, index + 1, [_from_planned(sibling, self.keys, known) for sibling in completion.following])
        return True

    def done_keys(self) -> list[tuple[StepId, str]]:
        """Name the done steps in walk order, keying every step and keeping those keys from here on.

        Returns:
            Each done step's id and key.

        """
        keys: dict[StepId, str] = step_keys(self.flow, self.journal, self.keys)
        self.keys.update(keys)
        return [
            (step["id"], keys[step["id"]]) for step in _walk(self.journal["steps"]) if step["status"] == STATUS_DONE
        ]

    def next_step(self) -> Step | None:
        """Return the first step with no child steps that is not done, in walk order.

        Returns:
            The step, or None when none is left.

        """
        return next((step for step in _walk(self.journal["steps"]) if _runnable(step)), None)

    def finished(self) -> bool:
        """Tell whether every outermost step is done.

        Returns:
            True when the plan has steps and each outermost one is done.

        """
        return bool(self.journal["steps"]) and all(step["status"] == STATUS_DONE for step in self.journal["steps"])

    def completion(self, step_id: StepId) -> Completion:
        """Return the completion record of a done step, from the plan as it stands.

        The record holds the step's artifacts, the steps under it, and the siblings after it; the
        rule that skips a step already among its siblings makes recording every later sibling safe.

        Args:
            step_id: The step.

        Returns:
            The record, every step id written as its key. The keys of every step are kept from
            here on, so a step added later never changes the key of one already recorded.

        Raises:
            ProgressError: No step has that id, or it is not done.

        """
        found: tuple[list[Step], int] | None = self.find(step_id)
        if found is None:
            message: str = f"step {step_id} is not in the plan of {self.flow}"
            raise ProgressError(message)
        siblings, index = found
        step: Step = siblings[index]
        if step["status"] != STATUS_DONE:
            message = f"step {step_id} is {step['status']}; only a done step is recorded"
            raise ProgressError(message)
        keys: dict[StepId, str] = step_keys(self.flow, self.journal, self.keys)
        self.keys.update(keys)
        to_keys: dict[str, str] = {str(identifier): key for identifier, key in keys.items()}
        return Completion(
            key=keys[step_id],
            artifacts=tuple(_to_document(artifact, to_keys) for artifact in step["artifacts"]),
            inputs=tuple(keys.get(named, str(named)) for named in step.get("inputs", [])),
            steps=tuple(_planned(child, keys) for child in step["steps"]),
            following=tuple(_planned(sibling, keys) for sibling in siblings[index + 1 :]),
        )


def _planned_keys(completion: Completion) -> list[str]:
    found: list[str] = []
    pending: list[PlannedStep] = [*completion.steps, *completion.following]
    while pending:
        planned: PlannedStep = pending.pop()
        found.append(planned.key)
        pending.extend(planned.steps)
    return found


def _planned(step: Step, keys: Mapping[StepId, str]) -> PlannedStep:
    return PlannedStep(
        key=keys[step["id"]],
        description=step["description"],
        purpose=step["purpose"],
        agent=step.get("agent", ""),
        script=step.get("script", ""),
        inputs=tuple(keys.get(named, str(named)) for named in step.get("inputs", [])),
        steps=tuple(_planned(child, keys) for child in step["steps"]),
    )


@dataclass(frozen=True)
class Identity:
    """Which bead a plan belongs to, and where its completion records are kept."""

    bead: str
    epic: str
    bead_type: BeadType
    pipeline: Pipeline
    work_root: Path


def root_plan(flow: str, identity: Identity, plans: Sequence[StepPlan]) -> Plan:
    """Build a flow's plan with no step done.

    Args:
        flow: The flow name.
        identity: The bead.
        plans: The flow's outermost steps.

    Returns:
        The plan.

    """
    keys: dict[StepId, str] = {}
    journal: Journal = {
        "formatVersion": FORMAT_VERSION,
        "bead": BeadId(identity.bead),
        "beadType": identity.bead_type,
        "pipeline": identity.pipeline,
        "steps": _from_plans(flow, plans, {}, keys),
    }
    return Plan(flow, journal, keys)
