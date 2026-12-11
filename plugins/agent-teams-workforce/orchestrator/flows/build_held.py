"""Hold a Task with no build slot and no failure at a failure it cannot change.

A failure this Task cannot change (its cause is in the environment, or its diagnosis left nothing
the implementers can change) is held at ``build:prerequisites-suite``: each later dispatch runs the
suite again, and an agent judges it only when its result or the Task's inputs changed. A Task whose
repository's creation is unfinished makes the attempt itself, and is held before its worktree exists
while the creation still fails (:func:`hold_for_repository`).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
import gitutils
from matrixstore import matrix_path, read_matrix

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.journal_steps import Completion, StepRun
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
    from collections.abc import Sequence

    from finding_contract import FindingKind
    from matrixstore import Matrix

    from orchestrator.core.handback_contract import HoldInputs
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import NewStep

HELD_PARAM: Final = "held"
"""The parameter of ``build:prerequisites-suite`` that names the held failure's inputs fingerprint."""
SUITE_HELD: Final = "its suite fails for a cause this Task cannot change"
SUITES: Final = frozenset({"redRun", "greenRun"})


def stop(
    run: StepRun,
    again: str,
    finding: tuple[str, FindingKind, str],
    evidence: Sequence[str],
    fingerprint: str,
) -> Completion:
    """Stop at a failure nothing this Task does can change, with no implementer and no failure.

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


def hold_if_same_inputs(run: StepRun, again: str, held: JsonValue, reason: str) -> None:
    """Hold the Task until one of its inputs changes, if none has.

    What ends the hold is read before the inputs are compared, so no change falls between the two.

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
    inputs: HoldInputs = build_waits.hold_inputs(graph, str(run.bead), tree)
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


def hold_for_repository(run: StepRun, repository: Path, story: str) -> None:
    """Finish the creation of the Task's repository before its worktree exists, or hold the Task.

    A repository whose creation is unfinished gets one attempt here (``repository_creation``). A
    repository no stack names is left to the worktree's own checks.

    Args:
        run: The ``build:workspace`` step.
        repository: The Task's repository.
        story: Its Story, whose worktree the hold names; it does not exist yet.

    Raises:
        TaskHeldError: The creation is still unfinished.

    """
    stage: str = run.step["script"]
    if not repository_creation.unfinished(repository_creation.inventory_row(run.tools, repository.name)):
        return
    matrix: Matrix = run.tools.portfolio_read(stage, read_matrix, matrix_path(None, os.environ))
    graph: beadgraph.Graph = run.tools.portfolio_read(stage, beadgraph.load, control_repo(), with_description=True)
    tree: Path = Path(gitutils.planned_path(str(repository), build_workspace.tree_name(repository, story), None))
    inputs: HoldInputs = build_waits.hold_inputs(graph, str(run.bead), tree)
    creation: repository_creation.Creation | None = repository_creation.attempt_for(run, matrix, repository.name)
    if creation is None or creation.error is None:
        return
    headline: str = f"{run.bead} waits: the creation of {repository.name} is unfinished: {creation.error}"
    cause: StepError = StepError(stage, OTHER_CAUSE, (headline,))
    raise build_hooks.TaskHeldError(headline, cause, {"worktree": str(tree), "refs": []}, inputs)
