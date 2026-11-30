"""Diagnose real producer work and release a consumer while its prerequisites progress.

The suite runs again only after a diagnosis changed something its failing tests depend on
(``build_prerequisite_round``). A diagnosis the tracker contradicts, a wait that would close a
completion cycle, and an environment that stays unready change nothing: each is recorded as a
finding (``core.findings``: ``prerequisite-carried`` or ``completion-cycle``, for the consumer
Task's Story) and the failure goes, once, to the implementers with the diagnosis
(``build_prerequisite_round.hand_off``). The same failure on unchanged inputs is never diagnosed
again in a dispatch; after the implementers had it, it fails the Task for this dispatch only.
"""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import TYPE_CHECKING

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
import beads_contract
from bead_metadata import KEY_REPO_PATH
from step_journal_contract import BeadId
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE, WaitingProducer
from orchestrator.core.io import JsonValue, write_json
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import (
    build_integrate,
    build_prerequisite_round,
    build_prerequisite_work,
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
    from finding_contract import FindingKind

    from orchestrator.core.journal_steps import NewStep

DEPLOYED = "deployed"
"""A stage only earlier producer rows name; it never holds a Task."""


def prerequisites_for_record(record: object) -> list[dict[str, JsonValue]]:
    """Read structured stages through the canonical metadata projection.

    Args:
        record: A current real Task record.

    Returns:
        Valid producer rows, or none for older Tasks without stage metadata.

    """
    row: dict[str, JsonValue] = check_type(record, dict[str, JsonValue])
    declared = beads_contract.read_contract(row).get("buildPrerequisites")
    if not declared:
        return []
    producers: list[dict[str, JsonValue]] = check_type(declared.get("producers", []), list[dict[str, JsonValue]])
    _producer_rows(producers)
    return producers


def _producer_rows(producers: list[dict[str, JsonValue]]) -> None:
    """Validate producer stage fields and durable evidence references.

    Raises:
        ValueError: A producer lacks a valid absolute existing evidence artifact.

    """
    check_type(producers, list[WaitingProducer])
    for producer in producers:
        evidence: Path = Path(check_type(producer["evidence"], str))
        if not evidence.is_absolute() or not evidence.is_file():
            message: str = f"Producer {producer['task']} has no absolute existing evidence artifact: {evidence}"
            raise ValueError(message)


class WaitCycleError(ValueError):
    """Pending waits and actual Task blockers form a completion cycle no scheduling can satisfy."""

    def __init__(self, cycle: tuple[str, ...]) -> None:
        """Keep the cycle's bead ids, first id repeated last, as the error's evidence."""
        super().__init__(f"Unschedulable prerequisite Task completion cycle: {' -> '.join(cycle)}")
        self.cycle = cycle


def validate_wait_graph(records: object, waits: object) -> None:
    """Reject Task completion cycles from a current snapshot and pending waits.

    Args:
        records: Current normalized tracker records.
        waits: Canonically validated pending waits, including the proposed wait.

    Raises:
        WaitCycleError: Actual Task blockers and the producer Tasks of the waits form a cycle.

    """
    rows: list[dict[str, JsonValue]] = check_type(records, list[dict[str, JsonValue]])
    pending_waits: list[dict[str, JsonValue]] = check_type(waits, list[dict[str, JsonValue]])
    beads: dict[str, beadgraph.Bead] = {str(row["id"]): beadgraph.bead_of(row) for row in rows}
    graph: beadgraph.Graph = beadgraph.Graph(beads, "prerequisite-snapshot", rows)
    edges: dict[str, set[str]] = {}
    for task in graph.of_kind("task"):
        if task.closed:
            continue
        edges[task.id] = {blocker for blocker in task.blockers if blocker in beads and not beads[blocker].closed}
    for wait in pending_waits:
        _add_wait_edges(graph, edges, wait)
    try:
        TopologicalSorter(edges).prepare()
    except CycleError as error:
        raise WaitCycleError(tuple(str(node) for node in error.args[1])) from error


def _add_wait_edges(graph: beadgraph.Graph, edges: dict[str, set[str]], wait: dict[str, JsonValue]) -> None:
    """Validate one pending real consumer before adding an edge to each producer Task it waits for."""
    consumer: str = check_type(wait["task"], str)
    if (consumer in graph.beads and graph.beads[consumer].closed) or wait.get("elaboration") is not None:
        # An Epic's elaboration never waits on a build, so a wait for one adds no completion edge.
        return
    producers: list[dict[str, JsonValue]] = check_type(wait["producers"], list[dict[str, JsonValue]])
    _producer_rows(producers)
    _validate_producers(graph, consumer, producers)
    for producer in producers:
        story: beadgraph.Bead = graph.beads[check_type(producer["story"], str)]
        _validate_repository_ownership(graph, graph.beads[consumer], story)
    edges.setdefault(consumer, set()).update(
        check_type(producer["task"], str) for producer in producers if _unfinished(graph, producer)
    )


def _unfinished(graph: beadgraph.Graph, producer: dict[str, JsonValue]) -> bool:
    """Tell whether a producer still holds its consumer.

    A finished Task's work is available at once, whatever the state of its Story: the consumer's
    build brings in its commit, and a Task that releases a package closes only when the publication
    is proved. Tests of deployed resources run at the Story's deployment, so a ``deployed`` row
    never holds a Task.

    Returns:
        True for a ``built`` or ``published`` producer whose Task is open.

    """
    return producer["requiredStage"] != DEPLOYED and not graph.beads[check_type(producer["task"], str)].closed


def _active_waits(graph: beadgraph.Graph, directory: Path) -> list[JsonValue]:
    """Read pending journal waits, excluding completed producer stages and historical waits.

    Args:
        graph: A current tracker snapshot.
        directory: Canonical journals directory.

    Returns:
        The currently unresolved structured waits from real open consumer Tasks.

    """
    waits: list[JsonValue] = []
    for task in graph.of_kind("task"):
        path: Path = _journal(directory, task.id)
        if task.closed or not path.is_file():
            continue
        journal = step_journal.read_journal(path)
        next_step = step_journal.next_step(journal)
        if next_step is None or next_step.get("script") != "build:prerequisites-ready":
            continue
        saved: list[JsonValue] = [
            artifact["value"]
            for step in step_journal.steps_in_order(journal)
            if step["status"] == "done"
            for artifact in step["artifacts"]
            if artifact["kind"] == "value" and artifact["name"] == "prerequisiteWait"
        ]
        if saved:
            wait: dict[str, JsonValue] = check_type(saved[-1], dict[str, JsonValue])
            waits.append(_unresolved_wait(graph, wait))
    return [wait for wait in waits if isinstance(wait, dict) and wait["producers"]]


def _unresolved_wait(graph: beadgraph.Graph, wait: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Retain only producer stages that current facts have not established.

    Returns:
        A copy of the accepted wait with currently unresolved producer rows.

    """
    producers: list[dict[str, JsonValue]] = check_type(wait["producers"], list[dict[str, JsonValue]])
    _validate_producers(graph, check_type(wait["task"], str), producers)
    return {
        **wait,
        "producers": [producer for producer in producers if _unfinished(graph, producer)],
    }


def _journal(directory: Path, bead: str) -> Path:
    """Use the canonical journal naming contract for a producer.

    Returns:
        The producer's canonical journal path.

    """
    return step_journal.journal_path(directory, BeadId(bead))


def _failure_observation(run: StepRun, again: str) -> dict[str, JsonValue]:
    """Read the accepted failure belonging to the continuation's actual phase.

    Returns:
        A setup failure payload or an accepted independent suite judgment.

    """
    if again == "build:baseline":
        return check_type(latest(run, "setupFailure"), dict[str, JsonValue])
    return artifact_document(run, "suiteReview")


def exhausted(run: StepRun, again: str) -> bool:
    """Tell whether this dispatch already diagnosed a failure on the current inputs.

    Args:
        run: The current build step.
        again: The phase the diagnosis would resume.

    Returns:
        True when a diagnosis of this dispatch recorded the current inputs fingerprint.

    """
    return build_prerequisite_round.recorded(
        run,
        build_prerequisite_round.FINGERPRINT,
        build_prerequisite_round.inputs_fingerprint(run, again)[0],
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


def diagnose(run: StepRun, again: str, observation: dict[str, JsonValue] | None = None) -> Completion:
    """Append one evidence-based diagnosis of a failure on inputs no diagnosis of this dispatch saw.

    Args:
        run: Current environment judgment consumer.
        again: The baseline or suite-review consumer to resume after fresh verification.
        observation: Actual setup failure evidence when no suite review exists yet.

    Returns:
        A genuine mapper session with fresh tracker and repository facts; or, when the Task lacks
        finished work it depends on, its integration and a fresh verification; or, for a failure
        on inputs already diagnosed, the failure handed to the implementers once.

    Raises:
        StepError: The failure persists on inputs whose failure the implementers already had.

    """
    integration: Completion | None = build_integrate.before(run)
    if integration is not None:
        steps: tuple[NewStep, ...] = tuple(step for group in integration.add for step in group.steps)
        return build_prerequisite_round.continuation(run, again, *steps)
    review: dict[str, JsonValue] = observation if observation is not None else _failure_observation(run, again)
    fingerprint: str
    tree: dict[str, JsonValue]
    graph: beadgraph.Graph
    fingerprint, tree, graph = build_prerequisite_round.inputs_fingerprint(run, again)
    evidence: str = str(review.get("evidence", review))
    if build_prerequisite_round.recorded(run, build_prerequisite_round.HANDOFF, fingerprint):
        detail: str = "the failure persists on unchanged inputs after its diagnosis went to the implementers"
        raise StepError(run.step["script"], OTHER_CAUSE, (detail, evidence))
    if build_prerequisite_round.recorded(run, build_prerequisite_round.FINGERPRINT, fingerprint):
        owner: str = build_prerequisite_round.story_of(run)
        finding: tuple[str, FindingKind, str] = (owner, "prerequisite-carried", "already diagnosed on these inputs")
        return build_prerequisite_round.hand_off(run, again, finding, (evidence,), fingerprint)
    path: Path = run.context.work / "build" / str(run.step["id"]) / "prerequisite-context.json"
    write_json(path, {"consumer": str(run.bead), "records": graph.records, "tree": tree, "review": review})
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
        "When an actual Task builds the consumed output, route prerequisites and name it, even when waiting for it "
        "would close a cycle with standing edges: the caller checks cycles and fails only this Task with the cycle. "
        "Use missing-work only when no actual Task builds a consumed output; name authoringStory only if an actual "
        "open Story with completed saved scope/spec authorizes the missing work. "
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


def diagnosed(run: StepRun) -> Completion:
    """Add only validated real prerequisite edges for the active consumer.

    A diagnosis judges a suite run whose regression scope came from the Task's governing sources.
    When the Task now cites a source that scope did not cover, the diagnosis is stale: it is not
    applied, and the evidence is rebuilt from the current sources, so a failure that remains is
    judged and diagnosed again. A restart of this step therefore never re-raises a stale diagnosis.

    Every applied diagnosis records its inputs fingerprint here, the one place it is recorded,
    so the same failure on unchanged inputs is never diagnosed again.

    Returns:
        Fresh evidence for changed governing sources, a slot-releasing readiness gate, a correction
        of the repository's own declarations, a scoped environment observation, producer work to
        author, or, when the diagnosis changes nothing, the failure handed to the implementers.

    A diagnosis that names a producer without evidence or contradicts the tracker, and a wait
    that would close a completion cycle, add no wait: each is recorded as a finding and the
    failure goes to the implementers (:func:`_unchanged`).

    """
    refreshed: Completion | None = refresh_sources(run)
    if refreshed is not None:
        return refreshed
    diagnosis: dict[str, JsonValue] = artifact_document(run, "prerequisiteDiagnosis")
    again: str = check_type(run.params()["again"], str)
    fingerprint: str = check_type(run.params()["fingerprint"], str)
    applied: Completion = _apply(run, diagnosis, again)
    return Completion(
        artifacts=(value_artifact(build_prerequisite_round.FINGERPRINT, fingerprint), *applied.artifacts),
        add=applied.add,
        again=applied.again,
    )


def _apply(run: StepRun, diagnosis: dict[str, JsonValue], again: str) -> Completion:
    """Follow the diagnosis's route.

    Returns:
        What the route plans (:func:`diagnosed`).

    """
    if diagnosis["route"] == "repository":
        return build_repository_setup.start(again)
    if diagnosis["route"] == "environment":
        observation = new_step("build:environment-observe", "Observe the current environment", {"again": again})
        return Completion(add=(StepGroup((observation,)),))
    if diagnosis["route"] == "missing-work":
        return build_prerequisite_work.prepare(run, diagnosis)
    return _producer_wait(run, diagnosis, again)


def _producer_wait(run: StepRun, diagnosis: dict[str, JsonValue], again: str) -> Completion:
    """Add the consumer's wait for the producers a diagnosis names, when the tracker allows it.

    Returns:
        The slot-releasing readiness gate; or, for producers the tracker contradicts, producers in
        another repository that would only be built, or a wait that closes a completion cycle,
        the finding and the failure handed to the implementers (:func:`_unchanged`).

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(run.step["script"], beadgraph.load, control_repo())
    producers: list[dict[str, JsonValue]] = check_type(diagnosis["producers"], list[dict[str, JsonValue]])
    evidence_path: str = str(artifact_file(run, "prerequisiteDiagnosis"))
    try:
        _producer_rows(producers)
        _validate_producers(graph, str(run.bead), producers)
    except (ValueError, StepError) as error:
        return _unchanged(run, "prerequisite-carried", str(error), evidence_path)
    foreign: list[str] = _foreign_built(graph, str(run.bead), producers)
    if foreign:
        refusal: str = f"Producers {', '.join(foreign)} are in another repository: required published, never built"
        return _unchanged(run, "prerequisite-carried", refusal, evidence_path)
    writer: beadgraph.Writer = beadgraph.Writer(control_repo())
    standing: tuple[str, ...] = graph.beads[str(run.bead)].blockers
    blockers: list[str] = sorted({
        check_type(producer["task"], str) for producer in producers if producer["task"] not in standing
    })
    wait: dict[str, JsonValue] = {
        "task": str(run.bead),
        "evidencePath": str(artifact_file(run, "prerequisiteDiagnosis")),
        "fingerprint": check_type(run.params()["fingerprint"], str),
        "producers": list(producers),
    }
    unresolved: dict[str, JsonValue] = _unresolved_wait(graph, wait)
    waits: list[JsonValue] = _active_waits(graph, run.journal_path.parent)
    if unresolved["producers"]:
        waits.append(unresolved)
    try:
        validate_wait_graph(graph.records, waits)
    except WaitCycleError as error:
        return _unchanged(run, "completion-cycle", str(error), evidence_path)
    except (ValueError, StepError) as error:
        return _unchanged(run, "prerequisite-carried", str(error), evidence_path)
    run.tools.portfolio(run.step["script"], writer.write_blocks, {str(run.bead): blockers})
    return Completion(
        artifacts=(value_artifact("prerequisiteWait", wait),),
        add=(
            StepGroup((new_step("build:prerequisites-ready", "Wait for the actual producer work", {"again": again}),)),
        ),
    )


def _validate_producers(graph: beadgraph.Graph, consumer: str, producers: list[dict[str, JsonValue]]) -> None:
    """Refuse invented, self-referential or wrongly parented prerequisite Tasks.

    Raises:
        StepError: An identity, parent or requested stage contradicts the actual graph.

    """
    stage: str = "build:prerequisites-diagnosed"
    _producer_rows(producers)
    held: beadgraph.Bead | None = graph.beads.get(consumer)
    if held is None or held.kind != "task" or held.closed or not producers:
        raise StepError(stage, OTHER_CAUSE, ("No active consumer and real producers",))
    for producer in producers:
        task: beadgraph.Bead | None = graph.beads.get(check_type(producer["task"], str))
        story: beadgraph.Bead | None = graph.beads.get(check_type(producer["story"], str))
        identities: bool = task is not None and task.kind == "task" and task.id != consumer
        parent: bool = story is not None and story.kind == "story" and task is not None and task.parent == story.id
        if not identities or not parent:
            raise StepError(
                stage,
                OTHER_CAUSE,
                ("Producer Task/Story evidence disagrees with the tracker",),
            )


def _foreign_built(graph: beadgraph.Graph, consumer: str, producers: list[dict[str, JsonValue]]) -> list[str]:
    """Name each ``built`` producer in another repository: its unmerged code gives the consumer nothing.

    Returns:
        The producer Task ids whose Story is in a repository other than the consumer's.

    """
    own: beadgraph.Bead | None = graph.beads.get(graph.beads[consumer].parent or "")
    home: str = "" if own is None else own.metadata.get(KEY_REPO_PATH, "")
    return [
        check_type(producer["task"], str)
        for producer in producers
        if producer["requiredStage"] == "built"
        and graph.beads[check_type(producer["story"], str)].metadata.get(KEY_REPO_PATH, home) != home
    ]


def _validate_repository_ownership(
    graph: beadgraph.Graph,
    consumer: beadgraph.Bead,
    story: beadgraph.Bead,
) -> None:
    """Require actual repository ownership before evaluating prerequisite cycles.

    Raises:
        StepError: The consumer or producer Story lacks absolute repository ownership.

    """
    own: beadgraph.Bead | None = graph.beads.get(consumer.parent or "")
    left: str = "" if own is None else own.metadata.get(KEY_REPO_PATH, "")
    right: str = story.metadata.get(KEY_REPO_PATH, "")
    if not left or not right or not Path(left).is_absolute() or not Path(right).is_absolute():
        stage: str = "build:prerequisites-diagnosed"
        message: str = f"Consumer {consumer.id} or producer Story {story.id} lacks actual repository ownership"
        raise StepError(stage, OTHER_CAUSE, (message,))


def pending(wait: dict[str, JsonValue], control: Path) -> bool:
    """Check prerequisite progression without starting a session or retaining a slot.

    Args:
        wait: Accepted structured prerequisite wait.
        control: Central tracker repository.

    Returns:
        Whether any producer Task the consumer needs is still open; False when the
        tracker no longer holds the producers the wait names, so the consumer is released.

    """
    graph: beadgraph.Graph = beadgraph.load(control)
    producers: list[dict[str, JsonValue]] = check_type(wait["producers"], list[dict[str, JsonValue]])
    try:
        _validate_producers(graph, check_type(wait["task"], str), producers)
    except StepError:
        return False
    return any(_unfinished(graph, producer) for producer in producers)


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
        "A closed Task or old synth is not readiness evidence.",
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
    again. One it shows unready changed nothing: it is recorded as a ``prerequisite-carried``
    finding and the failure goes to the implementers (:func:`_unchanged`).

    Returns:
        The original suite's fresh execution and assessment step, or the failure handed to the
        implementers.

    """
    readiness: dict[str, JsonValue] = artifact_document(run, "prerequisiteReadiness")
    if readiness["ready"] is not True:
        return _unchanged(
            run,
            "prerequisite-carried",
            f"the environment is not ready: {check_type(readiness['evidence'], str)}",
            str(artifact_file(run, "prerequisiteReadiness")),
        )
    return build_prerequisite_round.continuation(run, check_type(run.params()["again"], str))
