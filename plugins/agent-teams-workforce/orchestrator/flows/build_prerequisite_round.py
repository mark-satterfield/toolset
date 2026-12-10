"""Decide what follows a prerequisite diagnosis: a fresh suite run only when something changed.

A diagnosis identifies the failure by a fingerprint of what fails (the failing test ids, or the
failing check's findings) and the Task's own inputs (:func:`problem_fingerprint`), recorded once per
diagnosis as ``prerequisiteFingerprint``; an implementer's edit that leaves the same tests failing is
the same failure. The suite
runs again only after something the failing tests depend on changed (:func:`continuation`): the
repository's declarations or specification text corrected, a prerequisite Task finished, or the
environment observed ready. A diagnosis that leaves something this Task can change hands the
failure, once, to the implementers with the diagnosis as feedback (:func:`hand_off`). The same
failure on unchanged inputs is never diagnosed again.
A new round is placed beside the round that started it, never inside it (:func:`round_group`).
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from driver_surface_types import PROJECT_ROOT_ENV
from typeguard import check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.journal_steps import UNDER_CONTAINER, Completion, NewStep, StepGroup, StepRun, value_artifact
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.core.tools import env_path
from orchestrator.flows import build_reported
from orchestrator.flows.build_sessions import OutputContract, accepted_steps, latest, latest_suite, reasoned
from orchestrator.flows.build_state import CONTRACTS, new_step, workspace_of
from orchestrator.flows.build_suite import failure_ids
from orchestrator.flows.build_workspace import git_operation

if TYPE_CHECKING:
    from finding_contract import FindingKind
    from step_journal_contract import Step, StepId, ValueArtifact

    from orchestrator.core.io import JsonValue

BASELINE: Final = "build:baseline"
"""The continuation that resumes the baseline setup."""
SUITE: Final = "build:prerequisites-suite"
"""The step that runs the original suite again."""
SUITE_REVIEWED: Final = "build:suite-reviewed"
"""The red-phase suite judgment a diagnosis can resume."""
FINGERPRINT: Final = "prerequisiteFingerprint"
"""The inputs fingerprint each accepted diagnosis records, once, on its ``build:prerequisites-diagnosed`` step."""
HELD: Final = "prerequisiteHeld"
"""The inputs fingerprint of a report whose diagnosis says work is missing that could not be recorded."""
HANDOFF: Final = "prerequisiteHandoff"
"""The inputs fingerprint whose failure was handed to the implementers because its diagnosis changed nothing."""
ROUND_SCRIPTS: Final = (
    "build:prerequisite",
    "build:correction-ready",
    "build:repository-setup",
    "build:environment-observe",
)
"""The script prefixes of the steps a prerequisite round plans; a new round goes beside them, not inside."""


def problem_fingerprint(
    run: StepRun,
    again: str,
    failed: dict[str, JsonValue] | None = None,
) -> tuple[str, dict[str, JsonValue], beadgraph.Graph]:
    """Identify a failure by what fails and what can change it: the phase, the failure and the Task's own inputs.

    A suite failure is identified by the sorted ids of its failing tests, or the failing check's
    findings (``build_suite.failure_ids``), so an edit that leaves the same failures is the same
    failure. A failing baseline setup, and a failure whose runner names no failing test, are
    identified by the work tree instead. A report (``build_reported``) is identified by what it
    names, so it is diagnosed once whatever the implementers change.

    The suite judgment's wording is left out, so the same failure on unchanged inputs always yields
    the same fingerprint, and so is every other bead, so none of their changes is a new input.

    Args:
        run: The current build step.
        again: The phase the diagnosis resumes.
        failed: The failing suite result, when the step has not recorded it yet; else the latest
            accepted one.

    Returns:
        The fingerprint, the tree digest record and the tracker graph it was taken from.

    """
    tree: dict[str, JsonValue] = git_operation(
        run.tools,
        run.step["script"],
        ["hash-files", "--tree", str(workspace_of(run).tree)],
    )
    graph: beadgraph.Graph = run.tools.portfolio_read(
        run.step["script"],
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    inputs: str = corrections.task_inputs(
        graph,
        str(run.bead),
        run.journal_path.parent.parent,
        env_path(PROJECT_ROOT_ENV),
    )
    failing: list[str] = [] if again == BASELINE else failure_ids(failed or latest_suite(run))[1]
    subject: tuple[str, JsonValue | list[str]] = (again, failing or tree["treeDigest"])
    if again in build_reported.REPORTS:
        subject = build_reported.identity(run, again)
    fingerprint: str = hashlib.sha256(json.dumps([*subject, inputs]).encode()).hexdigest()
    return fingerprint, tree, graph


def recorded(run: StepRun, name: str, fingerprint: str) -> bool:
    """Tell whether the build already recorded a fingerprint under one name, in any dispatch.

    Returns:
        True when an accepted step holds the value artifact ``name`` with ``fingerprint``.

    """
    return any(
        artifact["kind"] == "value" and artifact["name"] == name and artifact["value"] == fingerprint
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
    )


def diagnosis_fingerprint(run: StepRun) -> str:
    """Read the fingerprint of the diagnosis this step follows.

    Returns:
        The step's ``fingerprint`` parameter, or the latest accepted ``prerequisiteFingerprint``.

    """
    named: JsonValue = run.params().get("fingerprint")
    return check_type(named if named is not None else latest(run, FINGERPRINT), str)


def story_of(run: StepRun) -> str:
    """Name the consumer Task's Story, the owner of its prerequisite findings.

    Returns:
        The Task's parent, or the Task itself when the tracker names none.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(run.step["script"], beadgraph.load, control_repo())
    held: beadgraph.Bead | None = graph.beads.get(str(run.bead))
    return str(run.bead) if held is None or held.parent is None else held.parent


def _in_round(step: Step, again: str) -> bool:
    """Tell whether a step belongs to a prerequisite round resuming ``again``.

    Returns:
        True for the resumed judgment itself and every step a prerequisite round plans.

    """
    script: str = step.get("script", "")
    return script == again or script.startswith(ROUND_SCRIPTS)


def round_group(run: StepRun, steps: tuple[NewStep, ...], again: str) -> StepGroup:
    """Place a new round beside the round that started it, so rounds never nest.

    The container is the nearest ancestor of the current step outside every prerequisite round;
    it is running, since the current step is under it. The new steps go directly after its child
    that holds the current step, so they run before the steps already planned behind that child.
    An outermost round has no such ancestor, and the steps follow the current step.

    Returns:
        The group of the new round's steps.

    """
    journal = run.journal()
    started: StepId = run.step["id"]
    holder: Step | None = step_journal.parent_step(journal, started)
    while holder is not None and _in_round(holder, again):
        started = holder["id"]
        holder = step_journal.parent_step(journal, started)
    if holder is None:
        return StepGroup(steps)
    return StepGroup(steps, where=UNDER_CONTAINER, container=holder["id"], follows=started)


def continuation(run: StepRun, again: str, *first: NewStep) -> Completion:
    """Resume the consumer's verification after something its failing tests depend on changed.

    Args:
        run: The current build step.
        again: The phase to resume.
        first: Steps that run before it.

    Returns:
        The baseline setup again, how a report resumes, or the original suite run and its
        assessment, beside the round.

    """
    if again in build_reported.REPORTS:
        return Completion(add=(round_group(run, (*first, *build_reported.resumed(again)), again),))
    step: NewStep = new_step(
        BASELINE if again == BASELINE else SUITE,
        "Resume the baseline setup" if again == BASELINE else "Run and reassess the original suite",
        {"again": again},
    )
    return Completion(add=(round_group(run, (*first, step), again),))


def hand_off(
    run: StepRun,
    again: str,
    finding: tuple[str, FindingKind, str],
    evidence: tuple[str, ...],
    fingerprint: str,
) -> Completion:
    """Give a failure whose diagnosis changed nothing to the implementers, once, with the diagnosis as feedback.

    The finding is recorded for its owner, and the handed fingerprint is recorded so the same
    failure on unchanged inputs is never handed again. The implementers already selected correct
    it; with none selected yet, the implementation lead selects them first. In the Red phase
    (before any implementer is selected) the build continues to its own implementer selection.
    A failing baseline setup goes back to the baseline, which measures the baseline without it.
    Implementers who reported missing work continue with the diagnosis; after the report of the
    refactoring or another session the build goes on, and a review's finding is carried.

    Args:
        run: The current build step.
        again: The phase the diagnosis resumes.
        finding: The finding's owner bead, kind and detail.
        evidence: The finding's evidence.
        fingerprint: The inputs fingerprint of the diagnosis.

    Returns:
        The implementation work, or the continuation of the consumer's verification.

    """
    owner, kind, detail = finding
    stated: str = f"{detail}; the diagnosis changed nothing the failing tests depend on, so the suite is not rerun"
    diagnosis: str = str(latest(run, "prerequisiteDiagnosis"))
    record_for_run(run, owner, kind=kind, detail=stated, evidence=(*evidence, diagnosis))
    handed: tuple[ValueArtifact, ...] = (value_artifact(HANDOFF, fingerprint),)
    if again in {BASELINE, build_reported.PLAN_CODE}:
        return Completion(artifacts=handed, add=continuation(run, again).add)
    if again in build_reported.REPORTS:
        return Completion(artifacts=handed, add=(round_group(run, (build_reported.take_again(again),), again),))
    if latest(run, "implementationSelection") is not None or latest(run, "implementers") is not None:
        correct: NewStep = new_step("build:plan-code", "Correct the failing suite with the latest diagnosis")
        return Completion(artifacts=handed, add=(StepGroup((correct,)),))
    if again == SUITE_REVIEWED:
        return Completion(artifacts=handed)
    planned: Completion = reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
        "Select the implementation specialists that correct the failing suite. Its prerequisite diagnosis changed "
        "nothing the failing tests depend on, so the failure is this Task's to correct: read the suite evidence and "
        "the latest prerequisiteDiagnosis, and select at least one specialist whose specialty covers the failing tests",
        followups=(new_step("build:plan-code", "Plan the selected code specialists and suite check"),),
    )
    return Completion(artifacts=(*planned.artifacts, *handed), add=planned.add)
