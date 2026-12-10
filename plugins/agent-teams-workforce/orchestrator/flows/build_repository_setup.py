"""Correct the Task repository's own declarations when they fail its setup, as build work in its worktree."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.flows import build_policy, build_prerequisite_round, build_waits
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, artifact_document, new_step

if TYPE_CHECKING:
    from finding_contract import FindingKind

    from orchestrator.core.io import JsonValue

REPOSITORY_SETUP_WORK: Final = "repositorySetupWork"
"""One selected specialist's correction of the repository's declarations: the artifact that marks its step."""
SELECTION: Final = "repositorySetupSelection"
"""The implementation lead's selection of the specialists that correct the repository's declarations."""
TREE: Final = "repositorySetupTree"
"""The work tree's content before the correction: what a report's review or implementers saw."""
BASELINE: Final = "build:baseline"
"""The continuation of a setup failure found while measuring the baseline."""
VALIDATE: Final = "build:regression-validate"
"""The continuation of a scope whose setups install packages the repository does not declare."""
RESCOPE: Final = ("build:regression-reassess", "build:regression-review", VALIDATE)
"""The steps that assess, review and validate the regression scope again."""
LEAD: Final = "implementation-lead"
RESELECTED: Final = "reselected"
"""The parameter of the planning step that follows the reselection for at least one specialist."""
SELECT_REQUEST: Final = (
    "Select the implementation specialists that correct only the repository declarations the latest "
    "prerequisiteDiagnosis names as the cause of the failing setup or suite: dependency manifests, lock "
    "files, overrides, peer-dependency conflicts, and test or build configuration that names a package no "
    "manifest declares. Select the specialists of the repository's language and package manager"
)
RESCOPE_AND_BASELINE: Final = (*RESCOPE, "build:execution-policy", BASELINE)
"""The steps that reassess the regression scope for the corrected declarations, re-derive its policy and rerun
the baseline."""


def start(again: str) -> Completion:
    """Begin a repository-setup correction for a diagnosis routed ``repository``.

    The diagnosis that routes here records its own inputs fingerprint.

    Returns:
        The implementation lead's selection step.

    """
    return Completion(
        add=(
            StepGroup((
                new_step(
                    "build:repository-setup",
                    "Correct the repository declarations that fail the setup",
                    {"again": again},
                ),
            )),
        ),
    )


def _select(run: StepRun) -> Completion:
    """Have the implementation lead select the specialists that correct the repository's declarations.

    Returns:
        The work tree before the correction, the lead's selection session and the step that plans
        the selected work.

    """
    again: str = check_type(run.params()["again"], str)
    before = value_artifact(TREE, build_policy.content_tree(run))
    planned: Completion = _selection(run, again, SELECT_REQUEST)
    return Completion(artifacts=(*planned.artifacts, before), add=planned.add)


def _selection(run: StepRun, again: str, request: str, *, reselected: bool = False) -> Completion:
    """Start the implementation lead's selection, then the step that plans the selected work.

    Returns:
        The selection session and its planning step, which knows whether this is the reselection.

    """
    params: dict[str, JsonValue] = {"again": again, RESELECTED: True} if reselected else {"again": again}
    return reasoned(
        run,
        LEAD,
        OutputContract(CONTRACTS / "build-selection.schema.json", SELECTION),
        request,
        followups=(new_step("build:repository-setup-plan", "Plan the selected declaration corrections", params),),
    )


def _plan(run: StepRun) -> Completion:
    """Plan one correction step per selected specialist, then the step that resumes the build.

    An empty selection is asked for once more, for at least one specialist; a second empty selection
    holds the Task until the agent roster changes (``build_waits.roster_held``).

    Returns:
        The correction steps and the resuming step, or the reselection.

    """
    again: str = check_type(run.params()["again"], str)
    agents: list[str] = check_type(artifact_document(run, SELECTION)["agents"], list[str])
    if not agents and run.params().get(RESELECTED) is True:
        build_waits.roster_held(run, LEAD, "the repository declarations the latest prerequisiteDiagnosis names")
    if not agents:
        request: str = f"{SELECT_REQUEST}. The earlier selection named none: select at least one specialist"
        return _selection(run, again, request, reselected=True)
    work = tuple(
        new_step(
            "build:repository-setup-work",
            f"Correct the repository declarations with {agent}",
            {"implementer": agent},
        )
        for agent in agents
    )
    done = new_step("build:repository-setup-done", "Resume the build on the corrected declarations", {"again": again})
    return Completion(add=(StepGroup((*work, done)),))


def _work(run: StepRun) -> Completion:
    """Start one selected specialist's correction of the repository's declarations.

    Returns:
        Its code-work session.

    """
    agent: str = check_type(run.params()["implementer"], str)
    return reasoned(
        run,
        agent,
        OutputContract(CONTRACTS / "build-implementation.schema.json", REPOSITORY_SETUP_WORK),
        "Correct only the repository declarations the latest prerequisiteDiagnosis names, so the failing setup "
        "succeeds: declare in the repository's manifest every package the test configuration and the regression "
        "runs need, resolve a dependency conflict with a proper declaration (for example an npm overrides entry), "
        "regenerate the lock file with the repository's package manager without upgrading unrelated packages, and "
        "change nothing else. A tooling file the implementer-contract skill says you never edit is no such "
        "declaration. List every file you changed in changedFiles",
    )


def _unchanged(run: StepRun) -> bool:
    """Tell whether the correction changed no file.

    The work tree is compared with the one recorded before the correction: a failure's fingerprint
    names what fails, which no correction changes before the suite runs again. With none recorded,
    the tree is taken as changed, so it is reviewed and its suite is run.

    Returns:
        True when the work tree is the one the correction started from.

    """
    return latest(run, TREE) == build_policy.content_tree(run)


def _done(run: StepRun) -> Completion:
    """Resume the build where the setup failed, on the corrected declarations.

    A failure found at the baseline reassesses the regression scope, so each run's setup installs the
    now-declared dependencies, re-derives the execution policy bound to that scope and reruns the baseline.
    Undeclared packages found by scope validation reassess the scope, whose policy and baseline steps still
    follow. When the correction changed the work tree, a failure found by a suite judgment reruns the suite
    and reassesses it, and a report continues at its own steps (``build_reported``), which run the suite and
    review the tree. A correction that changed no file hands the failure or the report off
    (``build_prerequisite_round.hand_off``).

    Returns:
        The resuming steps, or what the handoff plans.

    """
    again: str = check_type(run.params()["again"], str)
    purpose: str = "Resume the build on the corrected repository declarations"
    resumed: dict[str, tuple[str, ...]] = {BASELINE: RESCOPE_AND_BASELINE, VALIDATE: RESCOPE}
    if again in resumed:
        return Completion(add=(StepGroup(tuple(new_step(key, purpose) for key in resumed[again])),))
    diagnosed: str = build_prerequisite_round.diagnosis_fingerprint(run)
    if _unchanged(run):
        finding: tuple[str, FindingKind, str] = (
            build_prerequisite_round.story_of(run),
            "prerequisite-carried",
            "the repository-setup correction changed no file",
        )
        return build_prerequisite_round.hand_off(run, again, finding, (), diagnosed)
    return build_prerequisite_round.continuation(run, again)


HANDLERS: Final = {
    "build:repository-setup": _select,
    "build:repository-setup-plan": _plan,
    "build:repository-setup-work": _work,
    "build:repository-setup-done": _done,
}
"""The build script keys this module handles."""
