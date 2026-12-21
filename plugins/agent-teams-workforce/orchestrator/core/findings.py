"""Findings and recommendations: what a check or an agent records about a bead, as comments on that bead.

A finding is a problem a check found that no longer stops the item that found it: a check that has
spent its bounded correction attempts, or that finds a problem another bead owns. It becomes the
comment on the bead it is addressed to (laid out by ``atw.beads.comment``), and a WARNING log
line. A recommendation (the solutions architect's recommendation to create or update a specialist
agent) becomes a comment on the Epic, once.

Every function is a coroutine over the beads port the caller hands it (the running step's
``ports.beads``). Step code that still runs on a worker thread reaches them through
``item_loop.wait``.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from finding_contract import FindingKind, one_line
from typeguard import CollectionCheckStrategy, typechecked

from atw.ports import Beads  # isort: skip
from atw.beads.comment import add_once, finding_comment, finding_text, recommendation_comment  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from beadgraph import SkippedCycle

    from orchestrator.core.plan_contract import Step
    from orchestrator.core.step_context import StepContext

_LOGGER: logging.Logger = logging.getLogger(__name__)


class RunningStep(Protocol):
    """The running step a finding is recorded for (``journal_steps.StepRun``)."""

    @property
    def step(self) -> Step:
        """The step."""
        ...

    @property
    def bead(self) -> str:
        """The bead whose run the step is part of."""
        ...

    @property
    def ports(self) -> StepContext:
        """The dispatch's ports."""
        ...


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def record_finding(  # ruff: ignore[too-many-parameters] - One finding names each of its fields.
    beads: Beads,
    owner: str,
    origin: str,
    *,
    stage: str,
    kind: FindingKind,
    detail: str,
    evidence: Sequence[str],
) -> bool:
    """Record a finding as a comment on the bead it is addressed to, once, and log it as a warning.

    Args:
        beads: The beads port.
        owner: The bead the finding is addressed to.
        origin: The bead whose run found it.
        stage: The step script key or agent that found it.
        kind: What kind of problem it is.
        detail: What was found, folded to one line by ``finding_contract.one_line``.
        evidence: Paths or quoted text.

    Returns:
        True when the comment was added; False when the bead already held the same finding.

    """
    folded: str = one_line(detail)
    text: str = finding_text(folded, stage=stage, origin="" if origin == owner else origin, evidence=evidence)
    _LOGGER.warning("finding for %s (%s): %s", owner, kind, folded)
    return await add_once(beads, owner, finding_comment(kind, text))


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
async def record_recommendation(beads: Beads, bead: str, text: str) -> bool:
    """Record a recommendation as a comment on a bead, once.

    Args:
        beads: The beads port.
        bead: The bead the recommendation concerns.
        text: The recommendation.

    Returns:
        True when the comment was added; False when the bead already held it.

    """
    return await add_once(beads, bead, recommendation_comment(text))


async def record_for_run(
    run: RunningStep,
    owner: str,
    *,
    kind: FindingKind,
    detail: str,
    evidence: Sequence[str],
) -> bool:
    """Record a finding the running step found (:func:`record_finding`).

    Args:
        run: The running step.
        owner: The bead the finding is addressed to.
        kind: What kind of problem it is.
        detail: One line.
        evidence: Paths or quoted text.

    Returns:
        True when the comment was added.

    """
    stage: str = run.step.get("script") or run.step.get("agent") or run.step["description"]
    return await record_finding(
        run.ports.beads,
        owner,
        str(run.bead),
        stage=stage,
        kind=kind,
        detail=detail,
        evidence=evidence,
    )


async def record_skipped_cycles(run: RunningStep, skipped: Sequence[SkippedCycle]) -> None:
    """Record, for the run's Epic, each ``blocks`` edge an edge write left out because it closes a cycle.

    Args:
        run: The running step of the Epic that wrote the edges.
        skipped: The edges the step's writer left out, each with the loop it would close.

    """
    for edge in skipped:
        loop: str = " -> ".join(edge["cycle"])
        await record_for_run(
            run,
            str(run.bead),
            kind="dependency-cycle",
            detail=f"blocks edge {edge['dependent']} -> {edge['blocker']} was not written because it would close "
            f"the dependency cycle {loop}; every other edge was written",
            evidence=tuple(edge["cycle"]),
        )
