"""Diagnose real producer work and release a consumer while its prerequisites progress.

The suite runs again only after something its failing tests depend on changed
(``build_prerequisite_round``). Missing dependencies, missing work and wrong text are recorded for
the elaboration lane (``build_corrections``), and the Task waits for them at
``build:correction-ready`` (``build_correction_wait``). A failure goes to the implementers, once,
only when its diagnosis leaves something this Task can change. Otherwise the Task is held, with no
failure. The same failure on unchanged inputs is never diagnosed again. Missing work that a review
or any session that changes files reports (``build_reported``) is diagnosed the same way, also when
the suite passes (:func:`reported`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import (
    build_correction_wait,
    build_corrections,
    build_integrate,
    build_prerequisite_round,
    build_reported,
    build_repository_setup,
)
from orchestrator.flows.build_reviews import refresh_sources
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
        A setup failure payload, the reported missing work, or an accepted independent suite judgment.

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
        The held suite (``build_correction_wait.stop``).

    """
    return build_correction_wait.stop(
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
        The diagnosis; None when nothing is reported, or its diagnosis left nothing to wait for.
        A report whose missing work could not be recorded holds the Task.

    """
    if not build_reported.rows(run, again):
        return None
    fingerprint: str = build_prerequisite_round.problem_fingerprint(run, again)[0]
    if build_prerequisite_round.recorded(run, build_prerequisite_round.HELD, fingerprint):
        reason: str = "its diagnosis says that work it needs is missing, and could not record it"
        build_correction_wait.hold_if_same_inputs(run, again, fingerprint, reason)
        return diagnose(run, again)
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
        "missingWork": _recorded_outputs(run.journal_path.parent.parent),
    }
    write_json(path, context)
    planned: Completion = reasoned(
        run,
        "task-dependency-mapper",
        OutputContract(CONTRACTS / "build-prerequisites.schema.json", "prerequisiteDiagnosis"),
        f"Diagnose this current Task's failure read-only from fresh context {path}. Verify actual producer Task ids, "
        "their parent Stories, the consumed outputs and whether built code of this repository or a Published package "
        "is required; for a package, the producer is the Task that releases it. A test that needs a deployed "
        "resource runs at the Story's deployment: it is never a prerequisite. "
        "For regression-setup evidence, read setupPath and each failed command's output JSON, including stderrTail; "
        "retain the recorded successful setup commands as facts, not proof that the whole setup succeeded. "
        "Check current readiness rather than inferring missing SSM from an old synth or cached test. "
        "Never create parameters, invent issues, change edges or modify any source. "
        "Each producer evidence value must be an absolute existing captured evidence artifact path. "
        "When the context's review is only `reported`, the suite need not fail: check each reported row against the "
        "Task's own text and current code, and read every mention of the suite here as finishing this Task correctly. "
        "Then wrong text affects the suite when the Task cannot be finished correctly with it. Route prerequisites "
        "with no producers when nothing it needs is missing, and say in evidence where each reported thing is. "
        "Name every cause: list each actual Task that builds a consumed output in producers, even when waiting for "
        "it would close a cycle with standing edges, each output no Task builds in missing, and each exact "
        "specification text that is wrong in wrongSpecs with the exact text that proves it. Reuse the outputKey, "
        "repository and matrixIds of an entry of the context's missingWork for the same output. Route missing-work "
        "when work is missing or wrong text affects the suite, also when you name producers; "
        "route prerequisites when only named producers hold the suite. "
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


def _recorded_outputs(runs: Path) -> list[JsonValue]:
    """List the missing outputs already recorded, so a diagnosis names the same output the same way.

    Returns:
        The key, the output and the statement of each ``missing-work`` record that is not done.

    """
    return [
        {**json_object(record["key"]), "output": need["output"], "statement": need["statement"]}
        for record in corrections.load(runs).records
        if record["kind"] == "missing-work" and record["status"] != "done"
        for need in (json_object(record["need"]),)
    ]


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
    return build_correction_wait.stop(run, again, (owner, "prerequisite-carried", detail), (evidence,), fingerprint)


def diagnosed(run: StepRun) -> Completion:
    """Record what a diagnosis names for the elaboration lane, and wait only for what holds the suite.

    A diagnosis judges a suite run whose regression scope came from the Task's governing sources.
    When the Task now cites a source that scope did not cover, the diagnosis is stale: it is not
    applied, and the evidence is rebuilt from the current sources, so a failure that remains is
    judged and diagnosed again. A restart of this step therefore never re-raises a stale diagnosis.
    A diagnosis of a report judges no suite run, so it is applied.

    Every applied diagnosis records its inputs fingerprint here, the one place it is recorded,
    so the same failure on unchanged inputs is never diagnosed again.

    Returns:
        Fresh evidence for changed governing sources, the slot-releasing correction gate, a
        correction of the repository's own declarations, a scoped environment observation, or, when
        nothing is left to wait for, what :func:`_apply` says.

    """
    again: str = check_type(run.params()["again"], str)
    refreshed: Completion | None = None if again in build_reported.REPORTS else refresh_sources(run)
    if refreshed is not None:
        return refreshed
    diagnosis: dict[str, JsonValue] = artifact_document(run, "prerequisiteDiagnosis")
    fingerprint: str = check_type(run.params()["fingerprint"], str)
    applied: Completion = _apply(run, diagnosis, again)
    held: bool = any(artifact["name"] == build_prerequisite_round.HELD for artifact in applied.artifacts)
    taken: bool = again in build_reported.OTHERS and not held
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
        What the route plans (:func:`diagnosed`). A ``missing-work`` diagnosis that names no exact
        work or text is an earlier one, and is made once more, unless it answers a report. With
        nothing left to wait for, a ``prerequisites`` failure goes once to the implementers and a
        ``missing-work`` one is held.

    """
    missing: bool = diagnosis["route"] == "missing-work"
    unnamed: bool = missing and not diagnosis.get("missing") and not diagnosis.get("wrongSpecs")
    if unnamed and again not in build_reported.REPORTS:
        rediagnose = new_step("build:prerequisites-rediagnose", "Name the exact missing work", {"again": again})
        return Completion(add=(StepGroup((rediagnose,)),))
    wait: build_corrections.Wait = build_corrections.record_diagnosis(run, diagnosis)
    if wait.records or wait.producers:
        gate = new_step(build_correction_wait.GATE, "Wait for what the elaboration lane corrects", {"again": again})
        return Completion(
            artifacts=(value_artifact(build_correction_wait.WAIT, wait.artifact()),),
            add=(StepGroup((gate,)),),
        )
    if diagnosis["route"] == "repository":
        return build_repository_setup.start(again)
    if diagnosis["route"] == "environment" and again not in build_reported.REPORTS:
        observation = new_step("build:environment-observe", "Observe the current environment", {"again": again})
        return Completion(add=(StepGroup((observation,)),))
    return _nothing_to_wait_for(run, diagnosis["route"])


def _nothing_to_wait_for(run: StepRun, route: JsonValue) -> Completion:
    """Follow a diagnosis that leaves nothing to wait for and no repository file to correct.

    Returns:
        What can still be done (:func:`_apply`). A ``missing-work`` diagnosis is recorded as held,
        so a report it answers holds the Task too.

    """
    evidence: str = str(artifact_file(run, "prerequisiteDiagnosis"))
    if route == "prerequisites":
        return _unchanged(run, "prerequisite-carried", "every producer it names is there or was refused", evidence)
    if route == "environment":
        return _stopped(run, "the reported cause is in the environment, where no Task builds anything", evidence)
    stopped: Completion = _stopped(
        run,
        "the diagnosis names nothing left to wait for, and nothing this Task can change",
        evidence,
    )
    held: str = build_prerequisite_round.diagnosis_fingerprint(run)
    return Completion(artifacts=(value_artifact(build_prerequisite_round.HELD, held),), add=stopped.add)


def observe(run: StepRun, again: str) -> Completion:
    """Assign a fresh, read-only readiness observation before resuming the original suite.

    Returns:
        A bounded observation session and its result consumer.

    """
    return reasoned(
        run,
        "test-environment-provisioner",
        OutputContract(CONTRACTS / "build-readiness.schema.json", "prerequisiteReadiness"),
        "Observe the current readiness of the explicitly named consumed outputs and suite environment. "
        "Read-only prerequisite-readiness mode: record fresh resource states and commands in evidence; "
        "do not deploy, provision, reset, create SSM parameters, modify files or execute the suite. "
        "A closed Task or old synth is not readiness evidence. When the environment is not ready because "
        "another repository's stack is not deployed yet, name in producer that stack, its repository and the "
        "open Story whose deployment creates it (read the tracker with `bd`).",
        followups=(
            new_step(
                "build:prerequisites-observed",
                "Resume the suite from fresh readiness evidence",
                {"again": again},
            ),
        ),
    )


def observed(run: StepRun) -> Completion:
    """Resume factual verification only after independently recorded current readiness.

    An environment fresh evidence shows ready has cleared the diagnosed cause, so the suite runs
    again. No implementer can change one it shows unready: it is recorded as a
    ``prerequisite-carried`` finding and the Task is held (:func:`_stopped`). When the observation
    names the producer stack another Story deploys, the finding names it and the hold also ends when
    that Story closes (:func:`_awaiting_deploy`).

    Returns:
        The original suite's fresh execution and assessment step, or the held suite.

    """
    readiness: dict[str, JsonValue] = artifact_document(run, "prerequisiteReadiness")
    if readiness["ready"] is True:
        return build_prerequisite_round.continuation(run, check_type(run.params()["again"], str))
    detail: str = f"the environment is not ready: {check_type(readiness['evidence'], str)}"
    evidence: str = str(artifact_file(run, "prerequisiteReadiness"))
    producer: JsonValue = readiness.get("producer")
    if not isinstance(producer, dict):
        return _stopped(run, detail, evidence)
    return _awaiting_deploy(run, detail, json_object(producer), evidence)


def _awaiting_deploy(run: StepRun, detail: str, producer: dict[str, JsonValue], evidence: str) -> Completion:
    """Hold a suite whose environment waits for another repository's stack until its Story's deployment.

    Returns:
        The held suite, which also names the producer Story when the tracker holds it open
        (``build_correction_wait.stop_awaiting``); else the held suite of :func:`_stopped`.

    """
    story: str = check_type(producer["story"], str)
    waits: str = (
        f"{detail}; it waits for the deployment of the stack {producer['stack']} by {producer['repository']} "
        f"(Story {story})"
    )
    graph: beadgraph.Graph = run.tools.portfolio_read(run.step["script"], beadgraph.load, control_repo())
    held: beadgraph.Bead | None = graph.beads.get(story)
    if held is None or held.closed:
        return _stopped(run, waits, evidence)
    return build_correction_wait.stop_awaiting(
        run,
        check_type(run.params()["again"], str),
        (build_prerequisite_round.story_of(run), "prerequisite-carried", waits),
        (evidence,),
        (story,),
    )
