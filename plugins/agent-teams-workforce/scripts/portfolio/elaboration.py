#!/usr/bin/env python3
"""The Epic elaboration lifecycle: whether an Epic may be elaborated now, and finishing it.

An Epic's beads status is the one record of its elaboration; its meanings are in
blueprint/requirements/pipelines.md, "Statuses, and the owner's acceptance".

`prd-to-spec` is the one elaborator, and its one door, the driver's elaboration lane, arrives
here twice.

At the START, one Epic is judged, and the first condition that fails is the refusal:

* its status is not `done`: its Stories and Tasks carry the work (`epic-done`);
* it is an Epic whose status is `ready` or `in_progress` (`not-an-open-epic`).

Which Epic is elaborated next, and whether it is scored and its upstream Epics are elaborated,
is decided by keeper selection before any door arrives here, so it is not judged again. When the
conditions hold, the Epic's status is set to `in_progress`.

At the FINISH, after the Tasks are written:

* `score_epic_tasks`, `prd-to-spec`'s score step, scores the Tasks beneath the Epic with value
  inherited from it and RR-OE counted over every Task edge, across Stories; the Epic's own score
  is the owner's `wsjf-scoring` run's;
* `mark_elaborated` sets the Epic's status to `done`, scoring nothing again.
"""

from __future__ import annotations

from collections.abc import Callable

import beadgraph
from bead_metadata import (
    KEY_WSJF,
    KEY_WSJF_CONFIDENCE,
    KEY_WSJF_TC,
    KEY_WSJF_UBV,
)
from beadgraph import EPIC_DONE, EPIC_ELABORABLE, EPIC_IN_PROGRESS, Bead, Graph, Writer
from contracts import JsonValue
from elaborationcontracts import EpicValue, Refusal, Refused, Started
from scoring import score_tasks
from scoringcontracts import TaskScores
from typeguard import CollectionCheckStrategy, typechecked

#: The Epic's elaboration lifecycle and its companions.
_ARGUMENT_ERROR: str = "Arguments violate the elaboration input contract"


def _silent(_detail: str) -> None:
    """Take no notice of progress."""


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def _int(value: JsonValue) -> int | None:
    """Parse a metadata integer, returning None when it is absent or unusable.

    Args:
        value: The raw metadata value.

    Returns:
        The integer, or None when there is not one.

    """
    try:
        return int(float(str(value).strip()))
    except TypeError, ValueError:
        return None


def _refusal(code: str, reason: str, epic: Bead | None) -> Refused:
    """Return a refusal to start elaboration, named by code.

    Args:
        code: The condition that failed.
        reason: What a person reads.
        epic: The Epic, when it exists.

    Returns:
        The payload.

    """
    refusal: Refusal = {"code": code, "reason": reason}
    return {
        "ok": False,
        "refusal": refusal,
        "epic": {"id": epic.id, "title": epic.title} if epic else None,
        "summary": {"ok": False, "refusal": code},
    }


def _epic_value(epic: Bead) -> EpicValue:
    """Return the Epic's scored values, as a Task inherits them.

    Args:
        epic: The Epic.

    Returns:
        Its id, title, value, criticality and value confidence.

    """
    return {
        "id": epic.id,
        "title": epic.title,
        "userBusinessValue": _int(epic.metadata.get(KEY_WSJF_UBV)),
        "timeCriticality": _int(epic.metadata.get(KEY_WSJF_TC)),
        "confidence": _int(epic.metadata.get(KEY_WSJF_CONFIDENCE)),
        "wsjf": epic.metadata.get(KEY_WSJF),
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def start(graph: Graph, writer: Writer, epic_id: str) -> Started | Refused:
    """Judge whether an Epic may be elaborated now and, when it may, set its status to in_progress.

    Args:
        graph: The tracker graph.
        writer: The tracker writer; a dry-run writer records the write instead.
        epic_id: The Epic.

    Returns:
        `ok` with the Epic's inherited values, or a named refusal.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(graph, Graph)) or not (isinstance(writer, Writer)) or not (isinstance(epic_id, str)):
        raise TypeError(_ARGUMENT_ERROR)
    epic: beadgraph.Bead | None = graph.beads.get(epic_id)
    if epic is not None and epic.kind == "epic" and epic.status == EPIC_DONE:
        return _refusal(
            "epic-done",
            f"{epic_id} is {EPIC_DONE}: its Stories and Tasks carry the work. The owner sets its status back "
            "to ready to elaborate it again, which resumes from its persisted artifacts",
            epic,
        )
    if epic is None or epic.kind != "epic" or epic.status not in EPIC_ELABORABLE:
        return _refusal(
            "not-an-open-epic",
            f"{epic_id} is not an Epic whose status is {' or '.join(sorted(EPIC_ELABORABLE))} in this tracker",
            epic,
        )
    await writer.status(epic.id, EPIC_IN_PROGRESS)
    return {
        "ok": True,
        "refusal": None,
        "epic": _epic_value(epic),
        "dryRun": writer.dry_run,
        "planned": writer.planned,
        "summary": {"ok": True, "epic": epic.id},
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def score_epic_tasks(
    graph: Graph,
    writer: Writer,
    epic_id: str,
    *,
    progress: Callable[[str], None] = _silent,
) -> TaskScores:
    """Score the Tasks of this Epic; the Epic itself is not scored here.

    Args:
        graph: The tracker graph.
        writer: The tracker writer; a dry-run writer records the writes instead.
        epic_id: The Epic.
        progress: Told as each stage ends.

    Returns:
        The scoring result.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(graph, Graph)) or not (isinstance(writer, Writer)) or not (isinstance(epic_id, str)):
        raise TypeError(_ARGUMENT_ERROR)
    epic: Bead = graph.beads[epic_id]
    return await score_tasks(graph, writer, {b.id for b in graph.descendants(epic.id) if b.kind == "task"}, progress)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def mark_elaborated(graph: Graph, writer: Writer, epic_id: str) -> dict[str, str]:
    """Set the Epic's status to done without scoring it again.

    The pipeline's score step has scored the Epic's Tasks and its done rule has checked that
    every repository has its Story and Tasks and that no Task is unscored, so this only sets
    the status.

    Args:
        graph: The tracker graph.
        writer: The tracker writer; a dry-run writer records the write instead.
        epic_id: The Epic.

    Returns:
        The Epic and the status written.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if (
        not (isinstance(graph, Graph))
        or not (isinstance(writer, Writer))
        or not (isinstance(epic_id, str))
        or epic_id not in graph.beads
    ):
        raise TypeError(_ARGUMENT_ERROR)
    await writer.status(epic_id, EPIC_DONE)
    return {"epic": epic_id, "status": EPIC_DONE}
