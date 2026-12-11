"""Diagnose what stops a Task's suite, and have the build fix it in the Task's own worktree.

The build trusts what elaboration planned and fixes whatever stops its Task inside the Task's
repository. A diagnosis that names missing work, wrong specification text or work of another Task of
the same repository hands the failure, once, to the implementers with the diagnosis as feedback: the
Task does that work itself and departs from wrong text, and the Story's deploy records what was
built in the architecture. A producer Task of another repository, whose work reaches this one only
in a release, is waited for (``build_waits.wait_for``), with no failure; once it is closed the failure
goes to the implementers, who move the repository to its latest Published release. The repository's
own declarations go to its declaration specialists (``build_repository_setup``), and a cause in the
environment holds the Task at its suite (``build_held``). The suite runs again only after something
its failing tests depend on changed (``build_prerequisite_round``), and the same failure on unchanged
inputs is never diagnosed again. Missing work that a review or any session that changes files reports
(``build_reported``) is diagnosed the same way, also when the suite passes (:func:`reported`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import (
    build_held,
    build_integrate,
    build_packages,
    build_prerequisite_round,
    build_reported,
    build_repository_setup,
    build_waits,
)
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import (
    CONTRACTS,
    artifact_document,
    artifact_file,
    new_step,
)

if TYPE_CHECKING:
    from pathlib import Path

    from finding_contract import FindingKind

    from orchestrator.core.journal_steps import NewStep

OWNED_ROUTES: Final = frozenset({"prerequisites", "repository"})
"""The routes that can leave a failure this Task can change, once nothing it waits for is left."""


def _failure_observation(run: StepRun, again: str) -> dict[str, JsonValue]:
    """Read the accepted failure belonging to the continuation's actual phase.

    Returns:
        An install failure payload, the reported missing work, or an accepted independent suite judgment.

    """
    if again in build_reported.REPORTS:
        return {"reported": [*build_reported.rows(run, again)]}
    if again == "build:baseline":
        return check_type(latest(run, "setupFailure"), dict[str, JsonValue])
    return artifact_document(run, "suiteReview")


def exhausted(run: StepRun, again: str) -> bool:
    """Tell whether the build already diagnosed a failure on the current inputs.

    Args:
        run: The current build step.
        again: The phase the diagnosis would resume.

    Returns:
        True when a diagnosis recorded the current inputs fingerprint.

    """
    return build_prerequisite_round.recorded(
        run,
        build_prerequisite_round.FINGERPRINT,
        build_prerequisite_round.problem_fingerprint(run, again)[0],
    )


def _unchanged(run: StepRun, kind: FindingKind, detail: str, *evidence: str) -> Completion:
    """Record a prerequisite problem for the consumer Task's Story; its diagnosis changed nothing.

    Returns:
        The failure handed to the implementers (``build_prerequisite_round.hand_off``).

    """
    return build_prerequisite_round.hand_off(
        run,
        check_type(run.params()["again"], str),
        (build_prerequisite_round.story_of(run), kind, detail),
        evidence,
        build_prerequisite_round.diagnosis_fingerprint(run),
    )


def _stopped(run: StepRun, detail: str, *evidence: str) -> Completion:
    """Stop at a failure this Task cannot change.

    Returns:
        The held suite (``build_held.stop``).

    """
    return build_held.stop(
        run,
        check_type(run.params()["again"], str),
        (build_prerequisite_round.story_of(run), "prerequisite-carried", detail),
        evidence,
        build_prerequisite_round.diagnosis_fingerprint(run),
    )


def reported(run: StepRun, again: str) -> Completion | None:
    """Diagnose the missing work that is reported, once, before the build goes on without it.

    Args:
        run: The step that takes the report.
        again: The kind of report (``build_reported``).

    Returns:
        The diagnosis; None when nothing is reported, or it was already diagnosed.

    """
    if not build_reported.rows(run, again):
        return None
    fingerprint: str = build_prerequisite_round.problem_fingerprint(run, again)[0]
    if build_prerequisite_round.recorded(run, build_prerequisite_round.FINGERPRINT, fingerprint):
        return None
    return diagnose(run, again)


def diagnose(run: StepRun, again: str, observation: dict[str, JsonValue] | None = None) -> Completion:
    """Append one evidence-based diagnosis of a failure on inputs no diagnosis saw.

    Args:
        run: Current environment judgment consumer.
        again: The baseline or suite-review consumer to resume after fresh verification.
        observation: Actual setup failure evidence when no suite review exists yet.

    Returns:
        A genuine mapper session with fresh tracker and repository facts; or, when the Task lacks
        finished work it depends on, its integration and a fresh verification, which for a
        refactoring's report is the step that takes the report, since no later step makes it
        again; or, for a failure
        on inputs already diagnosed, the failure handed to the implementers once when the
        diagnosis left them something to change, else the held suite.

    """
    integration: Completion | None = build_integrate.before(run)
    if integration is not None:
        steps: tuple[NewStep, ...] = tuple(step for group in integration.add for step in group.steps)
        if again == build_reported.REFACTOR:
            taken: tuple[NewStep, ...] = (*steps, build_reported.take_again(again))
            return Completion(add=(build_prerequisite_round.round_group(run, taken, again),))
        return build_prerequisite_round.continuation(run, again, *steps)
    review: dict[str, JsonValue] = observation if observation is not None else _failure_observation(run, again)
    fingerprint: str
    tree: dict[str, JsonValue]
    graph: beadgraph.Graph
    fingerprint, tree, graph = build_prerequisite_round.problem_fingerprint(run, again)
    evidence: str = str(review.get("evidence", review))
    if build_prerequisite_round.recorded(run, build_prerequisite_round.FINGERPRINT, fingerprint):
        return _already_diagnosed(run, again, evidence, fingerprint)
    path: Path = run.context.work / "build" / str(run.step["id"]) / "prerequisite-context.json"
    context: dict[str, JsonValue] = {
        "consumer": str(run.bead),
        "records": [*graph.records],
        "tree": tree,
        "review": review,
    }
    write_json(path, context)
    planned: Completion = reasoned(
        run,
        "task-dependency-mapper",
        OutputContract(CONTRACTS / "build-prerequisites.schema.json", "prerequisiteDiagnosis"),
        f"Diagnose this current Task's failure read-only from fresh context {path}. Verify actual producer Task ids, "
        "their parent Stories, the consumed outputs and whether built code of this repository or a Published package "
        "is required; for a package, the producer is the Task that releases it. A build's tests need nothing "
        "outside this repository: a test that fails because it needs a deployed resource, another repository or a "
        "running environment is a test defect, never a prerequisite. "
        "For install evidence, read setupPath, the result of the repository's declared install task, including its "
        "tail. "
        "Check current readiness rather than inferring missing SSM from an old synth or cached test. "
        "Never create parameters, invent issues, change edges or modify any source. "
        "Each producer evidence value must be an absolute existing captured evidence artifact path. "
        "When the context's review is only `reported`, the suite need not fail: check each reported row against the "
        "Task's own text and current code, and read every mention of the suite here as finishing this Task correctly. "
        "Then wrong text affects the suite when the Task cannot be finished correctly with it. Route prerequisites "
        "with no producers when nothing it needs is missing, and say in evidence where each reported thing is. "
        "Name every cause: list each actual Task that builds a consumed output in producers, each output no Task "
        "builds in missing, and each exact specification text that is wrong in wrongSpecs with the exact text that "
        "proves it; this Task's build does the missing work and departs from the wrong text itself, in its own "
        "repository. Route missing-work when work is missing or wrong text affects the suite, also when you name "
        "producers; route prerequisites when only named producers hold the suite. "
        "Route repository when the fresh evidence shows the cause is in the Task's own repository: a dependency "
        "declaration, lock file, override, peer-dependency conflict, or a test or build configuration that names a "
        "package no manifest declares; name in evidence the files and the correction, which the build makes in its "
        "worktree. Route environment only for a cause outside the repository: a missing tool or runtime, "
        "credentials, network or service availability.",
        followups=(
            new_step(
                "build:prerequisites-diagnosed",
                "Apply the verified producer prerequisites",
                {
                    "again": again,
                    "fingerprint": fingerprint,
                },
            ),
        ),
    )
    return Completion(
        artifacts=planned.artifacts,
        add=planned.add,
    )


def _already_diagnosed(run: StepRun, again: str, evidence: str, fingerprint: str) -> Completion:
    """Follow a failure that persists on inputs already diagnosed.

    Returns:
        The failure handed to the implementers, when they never had it and its diagnosis left them
        something to change; else the held suite.

    """
    owner: str = build_prerequisite_round.story_of(run)
    handed: bool = build_prerequisite_round.recorded(run, build_prerequisite_round.HANDOFF, fingerprint)
    detail: str = "the failure persists on inputs already diagnosed"
    if not handed and artifact_document(run, "prerequisiteDiagnosis")["route"] in OWNED_ROUTES:
        finding: tuple[str, FindingKind, str] = (owner, "prerequisite-carried", detail)
        return build_prerequisite_round.hand_off(run, again, finding, (evidence,), fingerprint)
    return build_held.stop(run, again, (owner, "prerequisite-carried", detail), (evidence,), fingerprint)


def diagnosed(run: StepRun) -> Completion:
    """Follow a diagnosis: wait for a producer of another repository, or fix the cause in this Task.

    Every applied diagnosis records its inputs fingerprint here, the one place it is recorded,
    so the same failure on unchanged inputs is never diagnosed again.

    Returns:
        What :func:`_apply` says. ``TaskHeldError`` propagates while a producer of another
        repository is open.

    """
    again: str = check_type(run.params()["again"], str)
    diagnosis: dict[str, JsonValue] = artifact_document(run, "prerequisiteDiagnosis")
    fingerprint: str = check_type(run.params()["fingerprint"], str)
    applied: Completion = _apply(run, diagnosis, again)
    taken: bool = again in build_reported.OTHERS
    return Completion(
        artifacts=(
            value_artifact(build_prerequisite_round.FINGERPRINT, fingerprint),
            *((value_artifact(build_reported.TAKEN, again),) if taken else ()),
            *applied.artifacts,
        ),
        add=applied.add,
        again=applied.again,
    )


def _apply(run: StepRun, diagnosis: dict[str, JsonValue], again: str) -> Completion:
    """Follow the diagnosis's route.

    Returns:
        The repository's declaration specialists for ``repository``, the held suite for
        ``environment``; otherwise, once no producer of another repository is open, the failure
        handed once to the implementers. ``TaskHeldError`` propagates while one is open.

    """
    evidence: str = str(artifact_file(run, "prerequisiteDiagnosis"))
    if diagnosis["route"] == "repository":
        return build_repository_setup.start(again)
    if diagnosis["route"] == "environment":
        return _stopped(run, "the reported cause is in the environment, where no Task builds anything", evidence)
    graph: beadgraph.Graph = run.tools.portfolio_read(
        run.step["script"],
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    waited: dict[str, str] = _released_elsewhere(graph, str(run.bead), diagnosis)
    if waited:
        build_waits.wait_for(run, graph, waited)
    detail: str = (
        "its diagnosis names missing work or wrong text, which this Task builds or departs from itself"
        if diagnosis["route"] == "missing-work"
        else "every producer it names is finished or is this repository's own work"
    )
    return _unchanged(run, "prerequisite-carried", detail, evidence)


def _released_elsewhere(graph: beadgraph.Graph, task: str, diagnosis: dict[str, JsonValue]) -> dict[str, str]:
    """Name the open producer Tasks of another repository, whose work reaches this one only in a release.

    A producer of this Task's own repository is never waited for: this Task does what it needs itself.

    Returns:
        Each such open Task, and what this Task needs of it.

    """
    home: str = build_packages.repository_of(graph, graph.beads[task])
    rows: list[dict[str, JsonValue]] = [
        json_object(row) for row in check_type(diagnosis.get("producers", []), list[JsonValue])
    ]
    return {
        str(row["task"]): f"it releases {row['output']}"
        for row in rows
        if _is_open_elsewhere(graph, graph.beads.get(str(row["task"])), task, home)
    }


def _is_open_elsewhere(graph: beadgraph.Graph, bead: beadgraph.Bead | None, task: str, home: str) -> bool:
    """Tell whether a producer is another open Task of another repository.

    Returns:
        True for an open Task, other than ``task``, whose repository is not ``home``.

    """
    if bead is None or bead.kind != "task" or bead.id == task or bead.closed:
        return False
    return build_packages.repository_of(graph, bead) != home
