"""End a Task's build attempt where it cannot go on: a failure it cannot change, or a Task it waits for.

- A failure this Task cannot change (its cause is in the environment, or its diagnosis left nothing
  the implementers can change) is recorded as a finding comment and planned as a suite run at
  ``build:prerequisites-suite`` (:func:`stop`). That step fails the attempt while the failure and
  the Task's inputs are unchanged (:func:`before_suite`, :func:`fail_if_unchanged`): the bead is
  retried after its backoff, and an agent judges the failure again only when the suite's result or
  the Task's inputs changed.
- A producer Task of another repository that this Task needs becomes a ``blocks`` dependency, and
  the attempt hands back ``again`` (:func:`wait_for`): ``bd ready`` releases the Task once the
  producer is built.
- A selection that names no specialist after it was asked for at least one fails the attempt with a
  ``roster-finding`` (:func:`no_specialist`).
- A Task whose repository's creation is unfinished makes the creation attempt itself, and fails the
  attempt while the creation still fails (:func:`creation_unfinished`).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final, NoReturn

import beadgraph
from matrixstore import matrix_path, read_matrix

from orchestrator.core.findings import record_for_run
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.journal_steps import Completion, StepRun
from orchestrator.core.models import StepError, StepWaitError
from orchestrator.flows import build_hooks, build_prerequisite_round, build_reported, repository_creation
from orchestrator.flows.build_sessions import accepted_steps, latest
from orchestrator.flows.build_state import PLUGIN, in_dispatch, new_step

from atw.beads.model import Edge  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from finding_contract import FindingKind
    from matrixstore import Matrix

    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import NewStep

ROSTER: Final = PLUGIN / "agents"
"""The agent roster whose definitions a selection chooses from."""
HELD_PARAM: Final = "held"
"""The parameter of ``build:prerequisites-suite`` that names the stopped failure's inputs fingerprint."""
SUITE_STOPPED: Final = "its suite fails for a cause this Task cannot change"
SUITES: Final = frozenset({"redRun", "greenRun"})


async def stop(
    run: StepRun,
    again: str,
    finding: tuple[str, FindingKind, str],
    evidence: Sequence[str],
    fingerprint: str,
) -> Completion:
    """Record a failure nothing this Task does can change, and plan the suite run that judges it again.

    Args:
        run: The current build step.
        again: The phase the diagnosis resumes.
        finding: The finding's owner bead, kind and detail.
        evidence: The finding's evidence.
        fingerprint: The inputs fingerprint of the failure.

    Returns:
        The suite step that fails the attempt while nothing changed; for a failing setup, the
        baseline, which measures without it; for a report, the step that takes it.

    """
    owner, kind, detail = finding
    await record_for_run(run, owner, kind=kind, detail=detail, evidence=tuple(evidence))
    return _stopped_suite(run, again, {"again": again, HELD_PARAM: fingerprint})


def _stopped_suite(run: StepRun, again: str, params: dict[str, JsonValue]) -> Completion:
    """Plan the step that judges a stopped failure again.

    Returns:
        The suite step; for a failing setup, the baseline; for a report, the step that takes it.

    """
    if again == build_prerequisite_round.BASELINE:
        return build_prerequisite_round.continuation(run, again)
    if again in build_reported.REPORTS:
        taken: NewStep = build_reported.take_again(again)
        return Completion(add=(build_prerequisite_round.round_group(run, (taken,), again),))
    suite: NewStep = new_step(
        build_prerequisite_round.SUITE,
        "Run the suite again when something the failing tests depend on changes",
        params,
    )
    return Completion(add=(build_prerequisite_round.round_group(run, (suite,), again),))


async def before_suite(run: StepRun, again: str) -> None:
    """Fail a stopped suite run whose failure this attempt already measured, while its inputs are unchanged.

    ``StepError`` propagates from :func:`_fail_if_same_inputs`; otherwise the suite runs now.

    Args:
        run: The ``build:prerequisites-suite`` step.
        again: The phase it resumes.

    """
    if HELD_PARAM not in run.params():
        return
    measured: bool = any(
        in_dispatch(run, step) and any(artifact["name"] in SUITES for artifact in step["artifacts"])
        for step in accepted_steps(run)
    )
    if measured:
        await _fail_if_same_inputs(run, again, run.params()[HELD_PARAM])


async def fail_if_unchanged(
    run: StepRun,
    again: str,
    suite: dict[str, JsonValue],
    previous: dict[str, JsonValue],
) -> None:
    """Fail a stopped suite run that fails as before on unchanged inputs, before any agent judges it.

    ``StepError`` propagates from :func:`_fail_if_same_inputs`.

    Args:
        run: The ``build:prerequisites-suite`` step.
        again: The phase it resumes.
        suite: The result it just measured.
        previous: The latest accepted result.

    """
    same: bool = all(suite.get(name) == previous.get(name) for name in ("exitCode", "failing"))
    if HELD_PARAM in run.params() and suite.get("exitCode") != 0 and same:
        await _fail_if_same_inputs(run, again, run.params()[HELD_PARAM])


async def _fail_if_same_inputs(run: StepRun, again: str, fingerprint: JsonValue) -> None:
    """Fail the attempt when none of the stopped failure's inputs changed.

    Raises:
        StepError: The inputs are unchanged.

    """
    if (await build_prerequisite_round.problem_fingerprint(run, again))[0] != fingerprint:
        return
    headline: str = f"{run.bead} cannot go on: {SUITE_STOPPED}, and nothing it depends on changed"
    raise StepError(run.step["script"], OTHER_CAUSE, (headline, str(latest(run, "prerequisiteDiagnosis"))))


async def wait_for(run: StepRun, reasons: Mapping[str, str]) -> NoReturn:
    """Make each named Task block this one, and hand the attempt back to wait for them.

    Args:
        run: The step that cannot go on.
        reasons: Each open Task, and why this one needs it.

    Raises:
        StepWaitError: Always, once the ``blocks`` dependencies are written.

    """
    stage: str = str(run.step["script"])
    task: str = str(run.bead)
    edges: list[Edge] = [Edge(task, producer, beadgraph.BLOCKS) for producer in sorted(reasons)]
    await run.tools.beads(stage, run.ports.beads.add_edges, edges)
    headline: str = f"{task} waits for " + "; ".join(f"{producer}: {reasons[producer]}" for producer in sorted(reasons))
    raise StepWaitError(stage, headline)


async def no_specialist(run: StepRun, selector: str, detail: str) -> NoReturn:
    """Fail the attempt whose selector named no specialist after it was asked for at least one.

    No specialist in the roster covers the work, so the roster's owner must act: a ``roster-finding``
    names the selector and the work. ``StepError`` always propagates from ``build_hooks.fail_with_finding``.

    Args:
        run: The step that found the empty selection.
        selector: The agent that selected no specialist.
        detail: The work it was asked to cover.

    """
    headline: str = (
        f"{run.bead} cannot go on: {selector} selected no specialist after it was asked to select at least "
        f"one, so no agent in {ROSTER} covers {detail}"
    )
    cause: StepError = StepError(str(run.step["script"]), OTHER_CAUSE, (str(ROSTER),))
    await build_hooks.fail_with_finding(run, "roster-finding", cause, headline)


async def creation_unfinished(run: StepRun, repository: Path) -> None:
    """Finish the creation of the Task's repository before its worktree exists, or fail the attempt.

    A repository whose creation is unfinished gets one attempt here (``repository_creation``). A
    repository no stack names is left to the worktree's own checks.

    Args:
        run: The ``build:workspace`` step.
        repository: The Task's repository.

    Raises:
        StepError: The creation is still unfinished.

    """
    stage: str = run.step["script"]
    if not repository_creation.unfinished(await repository_creation.inventory_row(run.tools, repository.name)):
        return
    matrix: Matrix = await run.tools.portfolio_read(stage, read_matrix, matrix_path(None, os.environ))
    creation: repository_creation.Creation | None = await repository_creation.attempt_for(run, matrix, repository.name)
    if creation is None or creation.error is None:
        return
    headline: str = f"{run.bead} cannot go on: the creation of {repository.name} is unfinished: {creation.error}"
    raise StepError(stage, OTHER_CAUSE, (headline,))
