"""Regression, reuse and documentation work in the Task's Python journal.

The regression scope is assessed and reviewed once per Story: the first Task of a Story worktree
has the scope assessed for every component the Story's Tasks change, and once it is validated it
is kept in the Story worktree's git directory (:data:`STORY_SCOPE`) with the identity of the
sources it was assessed from. A later Task of the Story whose sources have the same identity
records that scope and its review from the record, with no assessor or reviewer session, and the
scope is validated against the Task as before; only its final mapping, of its own changed
components, is written by an agent. A scope that fails that validation is corrected as any other.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

from driver_surface_types import REGRESSION_TIMEOUT_DEFAULT, REGRESSION_TIMEOUT_ENV
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import LANE_WIDE_CAUSE, OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import Completion, NewStep, StepGroup, StepRun, file_artifact, value_artifact
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import seconds
from orchestrator.flows import build_carried, build_corrections, build_policy, build_repository_setup, build_reuse
from orchestrator.flows.build_repository_setup import REPOSITORY_SETUP_WORK, RESCOPE
from orchestrator.flows.build_sessions import OutputContract, accepted_steps, latest, reasoned, view_of
from orchestrator.flows.build_state import (
    ARTIFACT_CONTRACTS,
    CONTRACTS,
    REGRESSION,
    TEST_LEAD,
    TEST_SELECTION,
    build_rounds,
    plugin_version,
    regression_rounds,
)
from orchestrator.flows.build_state import (
    artifact_document as _document,
)
from orchestrator.flows.build_state import (
    artifact_file as _file,
)
from orchestrator.flows.build_state import (
    count_in_dispatch as _count,
)
from orchestrator.flows.build_state import (
    new_step as _new,
)
from orchestrator.flows.build_state import (
    workspace_of as _workspace,
)
from orchestrator.flows.elaboration_files import project_root

if TYPE_CHECKING:
    from collections.abc import Mapping

    from contracts import JsonInput
    from step_journal_contract import Artifact, ValueArtifact

    from orchestrator.core.tools import CommandResult

REMAP: Final = ("build:regression-remap", "build:regression-map-review", "build:regression-verify")
"""The steps that map, review and verify the final regression evidence again."""
REREVIEW: Final = ("build:regression-map-review", "build:regression-verify")
"""The steps that review the existing mapping again and verify it."""
CARRY_REASON: Final = "the regression check's correction rounds are spent; the build continues with it recorded"
"""Why the build carries what a regression check still finds once its rounds are spent."""
ASSESS: Final = "build:regression-assess"
"""The step that assesses the regression scope at the start of a Task, the only one that may reuse the Story's."""
VALIDATE: Final = "build:regression-validate"
"""The step that validates the reviewed regression scope."""
VERIFY: Final = "build:regression-verify"
"""The step that verifies the reviewed final regression evidence."""
EVIDENCE_WORK: Final = ("build:regression-tests", "build:final-suite")
"""The steps that write the tests and behaviour a failed final verification found missing, and review them."""
PREREQUISITE_FINGERPRINT: Final = "prerequisiteFingerprint"
"""The fingerprint each prerequisite or repository-setup correction records, which bounds those corrections."""
REQUIRED_SOURCES: Final = "requiredSources"
"""The file regression.py prepare writes naming the Task's sources every scope must list, and its artifact."""
SOURCES_ADDED: Final = "requiredSourcesAdded"
"""The Task's required sources the build added to an assessed scope that omitted them."""
SOURCE_FILES: Final = "sourceFiles"
"""The member of a regression scope that lists every source file read to establish it."""
STORY_SCOPE: Final = "agent-workforce-story-regression.json"
"""The file in the Story worktree's git directory that holds the Story's validated regression scope."""
SCOPE_FROM: Final = "regressionScopeFrom"
"""The Task step whose validated scope this Task reuses, recorded when it reuses one."""
SCOPE_IDENTITY: Final = "regressionScopeIdentity"
"""The identity of the sources a scope is assessed from, which a later Task must equal to reuse it."""
OTHER_SPECS: Final = "otherPrdSpecs"
"""The scope assessor's input listing the spec documents of other PRDs that its discovery reads."""
SPEC_NAME: Final = re.compile(r"^spec-(?P<repository>.+?)(?:\.data-model|\.criteria)?\.md$")
"""A published spec document's file name, holding the repository it specifies."""
REVISIONS_FOLDER: Final = "revisions"
"""The folder of an Epic's earlier spec revisions, whose documents are no current requirement source."""
SCOPE_SCHEMAS: Final = ("regression-plan.schema.json", "regression-review.schema.json")
"""The contracts a kept scope and its review were written to; a change to either is a change of identity."""
REVIEW_PLUGIN: Final = "regressionMappedReviewPlugin"
"""The plugin version the final mapping review ran under, recorded on its step."""
STALE_REVIEW: Final = "regressionStaleReview"
"""The plugin versions of a mapping review a final verification sent back to be judged again."""
CORRECTION: Final = "regressionCorrection"
"""The failure evidence a scope validation or final verification records when it schedules a correction."""
UNAPPROVED: Final = "Independent source/coverage/supersession review is not approved"
"""regression.py's error for a review that does not approve, which the review's blocking findings count instead."""
STALLED_REASON: Final = (
    "the regression check found no fewer problems than before its previous correction; the build continues with "
    "them recorded"
)
"""Why the build carries what a regression check finds when a correction round did not shrink its problems."""
GAP_ONLY_SCOPE: Final = (
    "Correct only the blocking findings of the latest regressionPlanReview ({review}) and the errors in the latest "
    "regressionCorrection ({correction}) in the latest regressionPlan ({plan}); keep every other requirement, "
    "mapping and run unchanged"
)
"""The assessor's request when it answers a failed scope validation: the gap, not a new assessment."""
RE_REVIEW: Final = (
    "Re-review only against your previous blocking findings and what changed since; approved parts stay approved. "
    "Your previous review is {review}, of the version {read}; the version under review is {current}"
)
"""The reviewer's request when it reviewed an earlier version of the same artifact."""


def _carried(run: StepRun, errors: list[str], evidence: Path | None, reason: str = CARRY_REASON) -> ValueArtifact:
    """Record what a regression check still finds once its rounds are spent or stopped shrinking, and carry it.

    Each error is one ``regression-carried`` finding for the Task (``core.findings``) and one
    contract finding the build carries (``build_carried``) with the reason given.

    Returns:
        The ``carriedFindings`` value artifact.

    """
    shown: tuple[str, ...] = () if evidence is None else (str(evidence),)
    findings: list[JsonValue] = []
    error: str
    for error in errors:
        record_for_run(run, str(run.bead), kind="regression-carried", detail=error, evidence=shown)
        findings.append({"severity": "improvement", "owner": "contract", "detail": error})
    return build_carried.carry(run, "regressionEvidence", findings, reason)


def _reported(result: CommandResult) -> bool:
    """Tell whether regression.py reported the error that stopped it, as it does for every error it handles.

    Returns:
        True when its standard output is one JSON object holding its ``errors``; False for a crash
        (a traceback) or a run that printed no result.

    """
    try:
        document: object = json.loads(result.stdout)
    except json.JSONDecodeError:
        return False
    return isinstance(document, dict) and isinstance(document.get("errors"), list)


def regression_document(run: StepRun, output: Path, result: CommandResult) -> dict[str, JsonValue]:
    """Read what regression.py reported, which exits 0 with ``ok`` false for the problems it finds.

    A checker that stopped on an error it reported (an input file that does not exist, a plan it
    cannot read) fails the step as the Task's own failure. A checker that crashed or reported nothing
    fails it with ``LANE_WIDE_CAUSE``: the defect is the pipeline's, every Task of the lane meets it,
    and the driver stops the lane instead of retrying it Task by Task. Either way the whole output is
    the evidence.

    Args:
        run: The step that ran it.
        output: The result file it was told to write.
        result: The finished command.

    Returns:
        Its reported result.

    """
    if result.exit or not output.is_file():
        facts: dict[str, JsonInput] = {**result.to_json(), "output": str(output), "outputWritten": output.is_file()}
        cause: str = OTHER_CAUSE if output.is_file() and _reported(result) else LANE_WIDE_CAUSE
        raise run.tools.failure(check_type(run.step["script"], str), cause, facts)
    return json_object(json.loads(result.stdout))


def _regression(run: StepRun, mode: str, plan: Path, extra: list[str]) -> tuple[Path, dict[str, JsonValue]]:
    """Call the existing regression contract checker without a model session.

    Returns:
        Evidence file and its exact result; a checker that stopped fails the step (:func:`regression_document`).

    """
    tree: Path = _workspace(run).tree
    folder: Path = run.context.work / "build" / str(run.step["id"])
    output: Path = folder / f"{run.step['id']}-regression-{mode}.json"
    result = run.tools.command(
        [
            sys.executable,
            str(REGRESSION),
            mode,
            "--plan",
            str(plan),
            "--ledger",
            str(tree / ".agent-workforce" / "regression.json"),
            "--output",
            str(output),
            *extra,
        ],
        stage=run.step["script"],
        timeout=seconds(REGRESSION_TIMEOUT_ENV, float(REGRESSION_TIMEOUT_DEFAULT)),
        check=False,
    )
    return output, regression_document(run, output, result)


def _scope_action(run: StepRun, final: bool) -> str:
    """State what the assessor writes: the final mapping, the gap a failed scope validation found, or the scope.

    Returns:
        The request, before any note on the repository's corrected declarations.

    """
    if final:
        return "Map final test evidence against the approved regression scope for the components this Task changes"
    correction: Path | None = _open_scope_correction(run)
    if correction is not None:
        return GAP_ONLY_SCOPE.format(
            review=_file(run, "regressionPlanReview"),
            correction=correction,
            plan=_file(run, "regressionPlan"),
        )
    return (
        "Assess cumulative regression scope from existing obligations and the full sources, for every "
        "component this Task's Story changes across all of its Tasks (bd show the Task's parent Story and its "
        "children), so the later Tasks of the Story reuse this scope. Discovery reads every document the "
        f"{OTHER_SPECS} input lists: the specs other PRDs wrote for this repository (sameRepository) and the "
        "criteria of other repositories that name it (consumers). Each current requirement they state on a "
        "component the Story changes is in scope as the scope rule says, carried as existing or superseded with "
        "its source, and each listed document the scope does not cite is named in discovery.evidence with why"
    )


def _scope(run: StepRun, final: bool) -> Completion:
    """Have the regression specialist assess prior obligations or map their final evidence.

    An assessment that answers a failed scope validation corrects only what that validation and
    its review found (:func:`_scope_action`).

    Returns:
        The actual assessor session, with the shared regression schema.

    """
    name: str = "regressionMapped" if final else "regressionPlan"
    action: str = _scope_action(run, final)
    if latest(run, REPOSITORY_SETUP_WORK) is not None:
        action += (
            ". This build corrected the repository's own declarations (repositorySetupWork); each run's setup "
            "installs the repository's declared dependencies with its locked install (for example npm ci), with no "
            "ad-hoc install of a package the repository now declares"
        )
    return reasoned(
        run,
        "regression-impact-assessor",
        OutputContract(ARTIFACT_CONTRACTS / "regression-plan.schema.json", name),
        action,
    )


def _recorded(run: StepRun, names: frozenset[str]) -> list[tuple[str, str, Path]]:
    """List the file artifacts of the given names the accepted steps recorded, in walk order.

    Returns:
        Each one's recording step kind (empty for an agent step), name and file.

    """
    return [
        (step.get("script", ""), artifact["name"], Path(artifact["path"]))
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
        if artifact["kind"] == "file" and artifact["name"] in names
    ]


def _last_named(recorded: list[tuple[str, str, Path]], name: str) -> Path | None:
    """Find the latest recorded file of a name.

    Returns:
        Its file, or None when none of the records has the name.

    """
    return next((path for _, held, path in reversed(recorded) if held == name), None)


def _open_scope_correction(run: StepRun) -> Path | None:
    """Find the failed scope validation an assessment now answers.

    Returns:
        The latest ``regressionCorrection`` when a scope validation recorded it after the latest
        ``regressionPlan``; None when the latest scope answers it or none was recorded.

    """
    recorded: list[tuple[str, str, Path]] = _recorded(run, frozenset({"regressionPlan", CORRECTION}))
    if not recorded:
        return None
    kind, name, path = recorded[-1]
    return path if name == CORRECTION and kind == VALIDATE else None


def task_sources(run: StepRun) -> list[str]:
    """Resolve the current Task's source citations to their backing paths.

    Returns:
        Unique absolute paths, without section citations.

    """
    bead: dict[str, JsonValue] = json_object(run.context.args["bead"])
    carried: list[str] = list(check_type(bead.get("specPaths", []), list[str]))
    carried.extend(check_type(bead[key], str) for key in ("specPath", "prdPath") if bead.get(key))
    root: Path = project_root()
    return list(dict.fromkeys(str(root / source.split("#", 1)[0]) for source in carried))


def refresh_sources(run: StepRun) -> Completion | None:
    """Reassess downstream evidence when the Task names new governing sources.

    A reassessment that still omits the same sources is recorded as ``regression-carried`` and the
    build continues with the scope already accepted.

    Returns:
        Appended assessment, policy, baseline and review work; or None when covered or carried.

    """
    sources: list[str] = sorted(task_sources(run))
    covered: list[str] = (
        check_type(_document(run, "regressionPlan")["sourceFiles"], list[str])
        if latest(run, "regressionPlan") is not None
        else []
    )
    missing: list[str] = [source for source in sources if source not in covered]
    if not missing:
        return None
    purpose: str = (
        f"Refresh evidence for the Task's current governing sources, which the scope omits: {', '.join(missing)}"
    )
    if latest(run, "regressionSourcesRefresh") == sources:
        omitted: str = f"the reassessed regression scope still omits the Task's sources {', '.join(missing)}"
        record_for_run(run, str(run.bead), kind="regression-carried", detail=omitted, evidence=tuple(missing))
        return None
    keys: tuple[str, ...] = (
        "build:regression-reassess",
        "build:regression-review",
        "build:regression-validate",
        "build:execution-policy",
        "build:baseline",
        "build:select-implementers",
    )
    return Completion(
        artifacts=(value_artifact("regressionSourcesRefresh", list(sources)),),
        add=(StepGroup(tuple(_new(key, purpose) for key in keys)),),
    )


def _scope_initial(run: StepRun) -> Completion:
    """Assess regression scope before suite work.

    A source preparation that fails is carried (``regression-carried``) and the scope is assessed
    from the Task's governing sources without the prepared requirement record.

    Returns:
        The assessor's journal children.

    """
    sources: list[str] = list(
        dict.fromkeys(
            task_sources(run)
            + [
                artifact["path"]
                for step in step_journal.steps_in_order(run.journal())
                for artifact in step["artifacts"]
                if artifact["kind"] == "file" and artifact["name"] in {"spec", "criteria", "TRD", "data model"}
            ],
        ),
    )
    plan: Path = run.context.work / "build" / str(run.step["id"]) / "pending-plan.json"
    output, prepared = _regression(
        run,
        "prepare",
        plan,
        [value for source in sources for value in ("--source", source)],
    )
    assessed: Completion = _scope(run, False)
    if prepared.get("ok") is not True:
        errors: list[str] = check_type(prepared.get("errors", []), list[str])
        return Completion(
            artifacts=(*assessed.artifacts, _carried(run, errors or ["regression source preparation failed"], output)),
            add=assessed.add,
        )
    required: Path = Path(check_type(prepared[REQUIRED_SOURCES], str))
    identity: str = _scope_identity(sources)
    prepared_artifacts: tuple[Artifact, ...] = (
        file_artifact("regressionPrevious", output),
        file_artifact(REQUIRED_SOURCES, required),
        file_artifact(OTHER_SPECS, other_specs(sources, plan.parent / "other-prd-specs.json")),
        value_artifact(SCOPE_IDENTITY, identity),
    )
    reused: tuple[Artifact, ...] = _story_scope(run, identity) if run.step["script"] == ASSESS else ()
    if reused:
        return Completion(artifacts=(*prepared_artifacts, *reused))
    return Completion(artifacts=(*assessed.artifacts, *prepared_artifacts), add=assessed.add)


def other_specs(sources: list[str], output: Path) -> Path:
    """List the published spec documents of other PRDs that the scope's discovery reads, and write them.

    The Task's own spec documents (``<root>/<Epic or PRD folder>/spec-<repository>...``, the Epic's
    artifacts or the published specs) name its repository and the root that holds one folder per
    Epic or PRD; every other folder's spec documents of that repository, and every other
    repository's criteria document that names it, state current requirements the scope rule can
    reach, so the assessor is handed them instead of finding them by search.

    Args:
        sources: The Task's governing sources, as absolute paths.
        output: The file to write.

    Returns:
        The written file: ``{"repository", "sameRepository": [...], "consumers": [...]}``, each list empty
        when no source is a published spec.

    """
    own: dict[Path, set[str]] = {}
    for source in sources:
        path: Path = Path(source)
        named: re.Match[str] | None = SPEC_NAME.match(path.name)
        if named is not None and REVISIONS_FOLDER not in path.parts:
            own.setdefault(path.parent.parent, set()).add(named.group("repository"))
    own_folders: set[Path] = {Path(source).parent for source in sources}
    repositories: set[str] = {name for names in own.values() for name in names}
    same: list[str] = []
    consumers: list[str] = []
    for root in own:
        for document in sorted(root.glob("*/spec-*.md")):
            named = SPEC_NAME.match(document.name)
            if named is None or document.parent in own_folders:
                continue
            if named.group("repository") in repositories:
                same.append(str(document))
            elif document.name.endswith(".criteria.md") and any(
                name in document.read_text(encoding="utf-8") for name in repositories
            ):
                consumers.append(str(document))
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, {"repository": sorted(repositories), "sameRepository": same, "consumers": consumers})
    return output


def _scope_identity(sources: list[str]) -> str:
    """Identify the sources a regression scope is assessed from, by their content and the scope's contracts.

    Returns:
        The SHA-256 hex digest of each source path with its content and of the contracts' content.

    """
    digest = hashlib.sha256()
    paths: list[Path] = [*map(Path, sorted(set(sources))), *(ARTIFACT_CONTRACTS / name for name in SCOPE_SCHEMAS)]
    for path in paths:
        digest.update(str(path).encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else b"\0missing")
    return digest.hexdigest()


def _story_scope(run: StepRun, identity: str) -> tuple[Artifact, ...]:
    """Record the Story's validated regression scope and its review for this Task, when one stands for it.

    Returns:
        The scope and review files written for this Task and the step they came from, or nothing
        when the Story holds no scope or holds one assessed from other sources.

    """
    path: Path = build_policy.story_file(run, STORY_SCOPE)
    if not path.is_file():
        return ()
    held: dict[str, JsonValue] = json_object(json.loads(path.read_text(encoding="utf-8")))
    if held.get(SCOPE_IDENTITY) != identity:
        return ()
    folder: Path = run.context.work / "build" / str(run.step["id"])
    plan: Path = folder / "story-regression-plan.json"
    review: Path = folder / "story-regression-review.json"
    write_json(plan, json_object(held["plan"]))
    write_json(review, json_object(held["review"]))
    return (
        file_artifact("regressionPlan", plan),
        file_artifact("regressionPlanReview", review),
        value_artifact(SCOPE_FROM, check_type(held["from"], str)),
    )


def _keep_story_scope(run: StepRun) -> None:
    """Keep this Task's validated, assessed regression scope and its review for the later Tasks of its Story."""
    identity: JsonValue = latest(run, SCOPE_IDENTITY)
    if not isinstance(identity, str):
        return
    held: dict[str, JsonValue] = {
        SCOPE_IDENTITY: identity,
        "plan": json_object(json.loads(_file(run, "regressionPlan").read_text(encoding="utf-8"))),
        "review": json_object(json.loads(_file(run, "regressionPlanReview").read_text(encoding="utf-8"))),
        "from": f"{run.bead}:{run.step['id']}",
    }
    write_json(build_policy.story_file(run, STORY_SCOPE), held)


def _reused_scope(run: StepRun) -> bool:
    """Tell whether the latest regression scope is the Story's, recorded with no assessor session.

    Returns:
        True when the latest scope was recorded by the same step as the latest reuse record.

    """
    view = view_of(run)
    plan = view.artifact("regressionPlan")
    origin = view.artifact(SCOPE_FROM)
    return plan is not None and origin is not None and plan.step == origin.step


def _scope_final(run: StepRun) -> Completion:
    """Map the complete approved scope to the resulting suite.

    Returns:
        The mapper's journal children.

    """
    return _scope(run, True)


def _review(run: StepRun, final: bool) -> Completion:
    """Keep regression review separate from the author that produced its scope or mapping.

    A review of an artifact the reviewer already reviewed in an earlier version judges only its
    previous blocking findings and what changed since (:data:`RE_REVIEW`).

    Returns:
        The independent reviewer session.

    """
    reviewed: str = "regressionMapped" if final else "regressionPlan"
    name: str = f"{reviewed}Review"
    action: str = (
        "Review the final regression evidence mapping against the approved scope"
        if final
        else "Review cumulative regression source coverage and supersession evidence"
    )
    previous: tuple[Path, Path] | None = _previous_review(_recorded(run, frozenset({reviewed, name})), reviewed, name)
    if previous is not None:
        action += ". " + RE_REVIEW.format(review=previous[0], read=previous[1], current=_file(run, reviewed))
    return reasoned(
        run,
        "regression-coverage-reviewer",
        OutputContract(ARTIFACT_CONTRACTS / "regression-review.schema.json", name),
        action,
    )


def _previous_review(recorded: list[tuple[str, str, Path]], reviewed: str, name: str) -> tuple[Path, Path] | None:
    """Find the latest review of an artifact and the version of the artifact it read.

    Args:
        recorded: The artifact's versions and its reviews, in walk order (:func:`_recorded`).
        reviewed: The reviewed artifact's name.
        name: The review's name.

    Returns:
        The latest review and the artifact version recorded before it, or None when no review of a
        recorded version exists.

    """
    places: list[int] = [place for place, (_, held, _) in enumerate(recorded) if held == name]
    if not places:
        return None
    read: Path | None = _last_named(recorded[: places[-1]], reviewed)
    return None if read is None else (recorded[places[-1]][2], read)


def _with_required_sources(run: StepRun) -> tuple[ValueArtifact, ...]:
    """Add to the assessed scope's ``sourceFiles`` each of the Task's required sources it omits.

    The build already knows the Task's sources (``requiredSources``, which prepare recorded), so an
    omission is completed in the assessed scope itself before its reviewer is started, instead of
    spending a scope correction on it. The reviewer, validation and every later reader then read the
    completed scope.

    Returns:
        The ``requiredSourcesAdded`` artifact naming each source added, or nothing when none was
        omitted or the assess step recorded no required sources.

    """
    if latest(run, REQUIRED_SOURCES) is None:
        return ()
    required: list[str] = check_type(_document(run, REQUIRED_SOURCES)[REQUIRED_SOURCES], list[str])
    plan: dict[str, JsonValue] = _document(run, "regressionPlan")
    listed: list[str] = check_type(plan.get(SOURCE_FILES, []), list[str])
    omitted: list[str] = [source for source in required if source not in listed]
    if not omitted:
        return ()
    write_json(_file(run, "regressionPlan"), {**plan, SOURCE_FILES: [*listed, *omitted]})
    return (value_artifact(SOURCES_ADDED, [*omitted]),)


def _review_initial(run: StepRun) -> Completion:
    """Complete the scope's required sources, then review regression scope.

    Returns:
        The sources added, when any were, and the reviewer's journal children.

    """
    added: tuple[ValueArtifact, ...] = _with_required_sources(run)
    if _reused_scope(run):
        return Completion(artifacts=added)
    reviewed: Completion = _review(run, False)
    return Completion(artifacts=(*added, *reviewed.artifacts), add=reviewed.add)


def _review_final(run: StepRun) -> Completion:
    """Review final evidence mapping, recording the plugin version it runs under.

    Returns:
        The reviewer's journal children and the ``regressionMappedReviewPlugin`` value.

    """
    reviewed: Completion = _review(run, True)
    recorded: ValueArtifact = value_artifact(REVIEW_PLUGIN, plugin_version())
    return Completion(artifacts=(*reviewed.artifacts, recorded), add=reviewed.add)


def _validate(run: StepRun, final: bool) -> Completion:
    """Validate or verify the exact regression schema, source seal and independent review.

    A scope that still fails validation once its correction rounds are spent, or whose problems a
    correction did not shrink (:func:`_stalled`), is carried (:func:`_carried`) with its
    review's blocking findings and accepted as the scope.

    Returns:
        Required evidence, bounded scope correction steps, or the carried scope.

    """
    plan: Path = _file(run, "regressionMapped" if final else "regressionPlan")
    review: Path = _file(run, "regressionMappedReview" if final else "regressionPlanReview")
    extra: list[str] = ["--review", str(review)]
    if latest(run, REQUIRED_SOURCES) is not None:
        extra.extend(["--required-sources", str(_file(run, REQUIRED_SOURCES))])
    extra.extend(value for name in build_reuse.own_outputs(run) for value in ("--own-output", name))
    if final:
        extra.extend(["--approved-plan", str(_file(run, "regressionPlan"))])
        extra.extend(["--bindings", str(_file(run, "regressionScope").parent / "source-bindings.json")])
        extra.extend(["--citations", str(_citations(run))])
    output, document = _regression(run, "verify" if final else "validate", plan, extra)
    if document.get("ok") is True and final:
        return Completion(
            artifacts=(
                file_artifact("regressionEvidence", output),
                *_unmet_artifacts(run, document),
                *_origin_artifacts(document),
            ),
        )
    if document.get("ok") is True:
        _keep_story_scope(run)
        return Completion(artifacts=(file_artifact("regressionScope", output),))
    if final:
        return _verify_correction(run, output, document)
    declared: Completion | None = _declare_packages(run, output, document)
    if declared is not None:
        return declared
    errors: list[str] = check_type(document.get("errors", []), list[str])
    spent: bool = _scope_corrections(run) >= regression_rounds()
    if spent or _stalled(run, False, errors):
        carried: list[str] = [*errors, *_blocking_findings(review)]
        reason: str = CARRY_REASON if spent else STALLED_REASON
        return Completion(
            artifacts=(
                file_artifact("regressionScope", output),
                _carried(run, carried or ["the regression scope failed validation"], output, reason),
            ),
        )
    purpose: str = "Correct the regression scope and validate it again"
    return Completion(
        artifacts=(file_artifact(CORRECTION, output),),
        add=(StepGroup(tuple(_new(kind, purpose) for kind in RESCOPE)),),
    )


def _declare_packages(run: StepRun, output: Path, document: dict[str, JsonValue]) -> Completion | None:
    """Send packages the scope's setups install ad hoc straight to the repository-setup correction.

    The repository declares them in its manifest, and the scope is then reassessed so its setups use the
    repository's locked install. The same packages are sent once; after that, and once the bound on
    prerequisite corrections is spent, the scope correction answers them.

    Returns:
        The diagnosis and the repository-setup correction, or None when validation named no undeclared package
        or these packages were already sent.

    """
    undeclared: list[str] = check_type(document.get("undeclared", []), list[str])
    if not undeclared:
        return None
    repository: str = check_type(json_object(run.context.args["bead"])["repoPath"], str)
    fingerprint: str = hashlib.sha256(
        json.dumps({"undeclared": sorted(undeclared), "repository": repository}).encode(),
    ).hexdigest()
    sent: list[JsonValue] = [
        artifact["value"]
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == PREREQUISITE_FINGERPRINT
    ]
    if fingerprint in sent or len(sent) >= build_rounds():
        return None
    diagnosis: Path = output.parent / "undeclared-packages-diagnosis.json"
    write_json(
        diagnosis,
        {
            "route": "repository",
            "evidence": f"The regression scope's setups install packages ad hoc that the repository {repository} "
            f"does not declare: {', '.join(undeclared)}. Declare each in the repository's manifest and regenerate "
            f"its lock file, so the reassessed setups use the repository's locked install. Validation: {output}",
            "producers": [],
        },
    )
    started: Completion = build_repository_setup.start(build_repository_setup.VALIDATE)
    return Completion(
        artifacts=(
            file_artifact("regressionCorrection", output),
            file_artifact("prerequisiteDiagnosis", diagnosis),
            value_artifact(PREREQUISITE_FINGERPRINT, fingerprint),
        ),
        add=started.add,
    )


def _citations(run: StepRun) -> Path:
    """Write the Task's contract citations, from which regression.py verify derives each requirement's origin.

    Returns:
        The citations file: the bead's ``requirementIds``, its spec paths (``specPaths`` and ``specPath``), and
        its own ``acceptanceCriteria`` and ``definitionOfDone`` ids.

    """
    bead: dict[str, JsonValue] = json_object(run.context.args["bead"])
    specs: list[str] = list(check_type(bead.get("specPaths", []), list[str]))
    specs.extend([check_type(bead["specPath"], str)] if bead.get("specPath") else [])
    path: Path = run.context.work / "build" / str(run.step["id"]) / "citations.json"
    lists: tuple[str, ...] = ("requirementIds", "acceptanceCriteria", "definitionOfDone")
    write_json(
        path,
        {
            **{key: list(check_type(bead.get(key, []), list[str])) for key in lists},
            "specPaths": list(dict.fromkeys(specs)),
        },
    )
    return path


def _origin_artifacts(document: dict[str, JsonValue]) -> tuple[ValueArtifact, ...]:
    """Record the origins verification derived or raised from the Task's contract, when there are any.

    Returns:
        The ``regressionOriginCorrections`` value, or nothing.

    """
    corrections: list[JsonValue] = check_type(document.get("originCorrections", []), list[JsonValue])
    return (value_artifact("regressionOriginCorrections", corrections),) if corrections else ()


def _unmet_gap(record: dict[str, JsonValue]) -> str:
    """State one unmet record of regression.py: an absent required layer, or a mapped test that did not pass.

    Returns:
        The requirement and its gap.

    """
    if "layer" in record:
        return f"{record['requirementId']}: required {record['layer']} layer has no test mapped ({record['outcome']})"
    return f"{record['requirementId']}: test {record['testId']} {record['outcome']}"


def _unmet_artifacts(run: StepRun, document: dict[str, JsonValue]) -> tuple[ValueArtifact, ...]:
    """Report the existing requirements no completed build proved whose tests do not pass, for the Epics that own them.

    Returns:
        The ``regressionUnmet`` and ``regressionUnmappedFailing`` values, when there are any, and the same gaps
        carried as contract findings; nothing when there are none.

    """
    unmet: list[JsonValue] = check_type(document.get("unmet", []), list[JsonValue])
    unmapped: list[JsonValue] = check_type(document.get("unmappedFailing", []), list[JsonValue])
    findings: list[JsonValue] = [
        {
            "severity": "improvement",
            "owner": "contract",
            "detail": f"{_unmet_gap(pair)}; no completed build proved this existing requirement, so it does not bind "
            "this Task, and building it is the work of the Epic that owns it",
        }
        for pair in (json_object(entry) for entry in unmet)
    ]
    findings.extend(
        {
            "severity": "improvement",
            "owner": "contract",
            "detail": f"test {test} fails and no requirement maps it, so it does not bind this Task",
        }
        for test in unmapped
    )
    if not findings:
        return ()
    values: tuple[ValueArtifact, ...] = tuple(
        value_artifact(name, value)
        for name, value in (("regressionUnmet", unmet), ("regressionUnmappedFailing", unmapped))
        if value
    )
    return (
        *values,
        build_carried.carry(run, "regressionEvidence", findings, "an existing requirement no completed build proved"),
    )


def _corrections(run: StepRun) -> list[tuple[str, Path]]:
    """List the failure evidence each accepted step recorded as its regressionCorrection.

    Returns:
        Each correcting step's kind and evidence file, in walk order.

    """
    return [(kind, path) for kind, _, path in _recorded(run, frozenset({CORRECTION}))]


def _scope_corrections(run: StepRun) -> int:
    """Count the scope corrections since the latest corrected final verification.

    The scope corrections before a corrected final verification, the ones made before
    implementation included, were spent on the scope that verification judged, so a scope the
    build assesses after it starts a fresh count.

    Returns:
        The corrected scope validations after the latest corrected final verification, or since
        the build began when no final verification was corrected.

    """
    kinds: list[str] = [kind for kind, _ in _corrections(run)]
    reopened: int = len(kinds) - kinds[::-1].index(VERIFY) if VERIFY in kinds else 0
    return kinds[reopened:].count(VALIDATE)


def _drift_only(failed: dict[str, JsonValue]) -> bool:
    """Report whether changed requirement source bytes are a failed final verification's only error.

    The checker adds the changed-bytes error last and runs no evidence while it stands, so a single
    error with ``sourcesChanged`` means the mapping review is approved and every required layer is
    mapped.

    Returns:
        True when the scope only needs assessing again for the current bytes.

    """
    return failed.get("sourcesChanged") is True and len(check_type(failed.get("errors", []), list[str])) == 1


def _verify_corrections(run: StepRun) -> tuple[int, int]:
    """Count the final verifications already corrected, by what their correction answered.

    Returns:
        The reassessments for changed source bytes alone, and the corrections of the mapping or the
        evidence it needs.

    """
    failures: list[dict[str, JsonValue]] = [
        _evidence(evidence) for kind, evidence in _corrections(run) if kind == VERIFY
    ]
    rescopes: int = sum(_drift_only(failed) for failed in failures)
    return rescopes, len(failures) - rescopes


def _stale_review(run: StepRun, output: Path, document: dict[str, JsonValue]) -> Completion | None:
    """Send a final verification failed by a mapping review judged under another plugin version back to the review.

    A review that ran under an older plugin judged the mapping by rules the running plugin no longer applies, so
    its blocking findings are not this Task's failure yet: the existing mapping is reviewed again under the running
    plugin and verified again, with no correction allowance spent; it is mapped again only when that review does
    not approve it, as a correction. A review that recorded no version ran before
    reviews recorded one and is stale too. The same running version sends a Task back once, so a review that
    blocks again under it is a correction like any other.

    Returns:
        The review and verify steps, or None when the review is current, approved, or already sent back under
        this version, or when source bytes changed.

    """
    if document.get("reviewApproved") is not False or document.get("sourcesChanged") is True:
        return None
    running: str | None = plugin_version()
    reviewed: JsonValue = latest(run, REVIEW_PLUGIN)
    sent: list[JsonValue] = [
        json_object(artifact["value"]).get("running")
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == STALE_REVIEW
    ]
    if reviewed == running or running in sent:
        return None
    purpose: str = f"Review the existing mapping again under plugin {running}; the last review ran under {reviewed}"
    return Completion(
        artifacts=(value_artifact(STALE_REVIEW, {"reviewed": reviewed, "running": running, "evidence": str(output)}),),
        add=(StepGroup(tuple(_new(kind, purpose) for kind in REREVIEW)),),
    )


def _verify_correction(run: StepRun, output: Path, document: dict[str, JsonValue]) -> Completion:
    """Correct a failed final verification inside the step, within its allowances.

    When changed bytes of a sealed requirement source outside the repository (``regression.sources_changed``)
    are the only error, the scope is
    assessed again for them before the evidence is mapped again; that is no correction of the
    mapping, so it has its own allowance. Any other failure, a blocking mapping review or an unmapped
    required layer included and whether or not the bytes also changed, is a correction: the test
    design lead selects the test writers for the tests the review found missing or not asserting
    their requirement, implementers make a failing new test pass, the final suite runs, and the
    evidence is mapped, reviewed and verified again; the scope is assessed again first only when
    source bytes also changed (:func:`_verify_steps`). The mapping alone cannot write a test that
    does not exist.

    A blocking review judged under another plugin version is first sent back to be judged again
    (:func:`_stale_review`), which is no correction. Once the failure's allowance is spent, or when a
    correction did not shrink the problems the previous one answered (:func:`_stalled`), each error
    left and each blocking finding of the mapping review is carried (:func:`_carried`) and the
    verification completes as a passing one does.

    Returns:
        The stale review's re-review, the reassessment or correction steps, or the carried evidence.

    """
    stale: Completion | None = _stale_review(run, output, document)
    if stale is not None:
        return stale
    changed: bool = _drift_only(document)
    rescopes, corrections = _verify_corrections(run)
    errors: list[str] = check_type(document.get("errors", []), list[str])
    spent: bool = (rescopes if changed else corrections) >= regression_rounds()
    stalled: bool = not changed and _stalled(run, True, errors)
    if spent or stalled:
        carried: list[str] = [*errors, *_blocking_findings(_file(run, "regressionMappedReview"))]
        reason: str = CARRY_REASON if spent else STALLED_REASON
        return Completion(
            artifacts=(
                file_artifact("regressionEvidence", output),
                _carried(run, carried or ["the final regression verification failed"], output, reason),
            ),
        )
    keys, purpose = _verify_steps(document)
    return Completion(
        artifacts=(file_artifact(CORRECTION, output),),
        add=(StepGroup(tuple(_new(kind, purpose) for kind in keys)),),
    )


def _verify_steps(document: dict[str, JsonValue]) -> tuple[tuple[str, ...], str]:
    """Choose the steps that answer a failed final verification.

    Changed source bytes alone are answered by assessing the scope again before the evidence is
    mapped again. Any other failure writes the missing tests and runs the final suite first; the
    scope is assessed again only when source bytes also changed, since errors of the mapping and
    its evidence leave the approved scope as it is.

    Returns:
        The step kinds and their purpose.

    """
    if _drift_only(document):
        return (
            *RESCOPE,
            *REMAP,
        ), "Assess the regression scope for the changed sources, then map and verify its evidence"
    purpose: str = "Write the tests the regression mapping review found missing, then map and verify the evidence"
    if document.get("sourcesChanged") is True:
        return (*EVIDENCE_WORK, *RESCOPE, *REMAP), purpose
    return (*EVIDENCE_WORK, *REMAP), purpose


def _blocking_findings(review: Path) -> list[str]:
    """State each blocking finding of a regression review, with the check it fails and its correction.

    Returns:
        Each finding the review does not mark non-blocking, as ``<check>: <finding> (correction: <correction>)``.

    """
    held: dict[str, JsonValue] = json_object(json.loads(review.read_text(encoding="utf-8")))
    findings: list[JsonValue] = check_type(held.get("findings", []), list[JsonValue])
    return [
        f"{item.get('check', 'other')}: {item.get('finding')} (correction: {item.get('correction')})"
        for item in map(json_object, findings)
        if item.get("severity") != "non-blocking"
    ]


def _problems(errors: list[str], review: Path | None) -> tuple[frozenset[str], int]:
    """Measure what a failed regression check found.

    Returns:
        The checker's errors other than the review's unapproval, and the number of the review's
        blocking findings (none without a review).

    """
    blocking: int = 0 if review is None else len(_blocking_findings(review))
    return frozenset(error for error in errors if error != UNAPPROVED), blocking


def _previous_attempt(run: StepRun, final: bool) -> tuple[Path, Path | None] | None:
    """Find the failed check the latest correction of the same allowance answered, with the review it judged.

    Returns:
        The failure evidence of the latest scope validation corrected since the scope was last reopened,
        or of the latest final verification corrected for more than changed source bytes, and the
        review recorded before it; None when this allowance has no correction yet.

    """
    review: str = "regressionMappedReview" if final else "regressionPlanReview"
    recorded: list[tuple[str, str, Path]] = _recorded(run, frozenset({review, CORRECTION}))
    kind: str = VERIFY if final else VALIDATE
    attempts: list[tuple[Path, Path | None]] = [
        (path, _last_named(recorded[:place], review))
        for place, (script, name, path) in enumerate(recorded)
        if name == CORRECTION and script == kind
    ]
    if final:
        attempts = [attempt for attempt in attempts if not _drift_only(_evidence(attempt[0]))]
    elif not _scope_corrections(run):
        return None
    return attempts[-1] if attempts else None


def _evidence(path: Path) -> dict[str, JsonValue]:
    """Read the failure evidence a regression check recorded.

    Returns:
        regression.py's result.

    """
    return json_object(json.loads(path.read_text(encoding="utf-8")))


def _stalled(run: StepRun, final: bool, errors: list[str]) -> bool:
    """Tell whether a correction round left a regression check's problems no fewer than before it.

    A round continues only while the problems shrink: the checker's errors are a subset of the
    previous failure's, the review's blocking findings are no more, and one of them is fewer.

    Args:
        run: The validation or verification step.
        final: True for the final verification, False for the scope validation.
        errors: The checker's errors now.

    Returns:
        True when an earlier correction of the same allowance exists and the problems did not shrink.

    """
    previous: tuple[Path, Path | None] | None = _previous_attempt(run, final)
    if previous is None:
        return False
    evidence, judged = previous
    before: tuple[frozenset[str], int] = _problems(
        check_type(_evidence(evidence).get("errors", []), list[str]),
        judged,
    )
    now: tuple[frozenset[str], int] = _problems(
        errors,
        _file(run, "regressionMappedReview" if final else "regressionPlanReview"),
    )
    return not (now[0] <= before[0] and now[1] <= before[1] and now != before)


def _regression_tests(run: StepRun) -> Completion:
    """Have the test design lead select the writers of the tests a failed final verification needs.

    Returns:
        The lead's selection session, then the selected test writers and their suite check.

    """
    return reasoned(
        run,
        TEST_LEAD,
        OutputContract(CONTRACTS / "build-selection.schema.json", TEST_SELECTION),
        "Select the test specialists that write or change the tests the blocking findings of the latest "
        "regressionMappedReview and the failed verification in regressionCorrection need: a required layer with no "
        "test of an impacted requirement that binds the Task, and a mapped test that is absent, fails, or does not "
        "assert its requirement. A test of the Task's own requirement (origin task) that the current code fails is "
        "written all the same; implementation makes it pass. A test of an existing requirement no completed build "
        "proved (the regression ledger records no passing test of it) is not this Task's work, whether it fails or "
        "does not exist: verification records it as unmet, and no implementer changes product code for it; a test "
        "a completed build proved must pass. "
        "Do not change governing requirements. An empty selection is valid only when every finding is corrected "
        "by the mapping alone",
        followups=(_new("build:plan-tests", "Write the tests the regression mapping needs"),),
    )


def _validate_initial(run: StepRun) -> Completion:
    """Validate reviewed scope.

    Returns:
        Validation evidence or corrections.

    """
    return _validate(run, False)


def _validate_final(run: StepRun) -> Completion:
    """Verify reviewed final evidence.

    Returns:
        Verification evidence or corrections.

    """
    return _validate(run, True)


def _reuse(run: StepRun) -> Completion:
    """Review use of shared capabilities instead of duplicating their implementation.

    Returns:
        The reuse check's recorded review (:func:`build_reuse.audit`), or the policy's recorded omission.

    """
    decision: build_policy.Decision = build_policy.decide(run, "reuse-audit")
    if decision.action == "omit":
        return Completion(artifacts=(decision.artifact(),))
    reviewed: Completion = build_reuse.audit(run)
    return Completion(artifacts=(*reviewed.artifacts, decision.artifact()), add=reviewed.add)


def _cds(run: StepRun) -> Completion:
    """Review UI changes against the design source the Task actually records.

    Returns:
        A semantic CDS review and bounded correction consumer.

    """
    return reasoned(
        run,
        "cds-live-auditor",
        OutputContract(CONTRACTS / "build-review.schema.json", "cdsReview"),
        "Review changed UI against its recorded supplied bundle or live CDS design system",
        followups=(
            _new("build:audit-reviewed", "Resolve the CDS review", {"review": "cdsReview", "again": "build:cds-audit"}),
        ),
    )


def _design(run: StepRun) -> Completion:
    """Carry the Task's already-selected design source into its build journal.

    Returns:
        The stated source, bundle and build-spec paths without inventing another design.

    """
    bead: dict[str, JsonValue] = json_object(run.context.args["bead"])
    return Completion(
        artifacts=(
            value_artifact(
                "design",
                {
                    "designSource": bead.get("cdsDesignSource", "none"),
                    "bundle": bead.get("cdsBundlePath"),
                    "buildSpecs": bead.get("cdsBuildSpecs", []),
                },
            ),
        ),
    )


def _infrastructure(run: StepRun) -> Completion:
    """Make infrastructure implementation detail explicit through its real design specialist.

    Returns:
        A concrete provisioning-intent session.

    """
    return reasoned(
        run,
        "cdk-infrastructure-designer",
        OutputContract(CONTRACTS / "build-infrastructure.schema.json", "provisioning"),
        "Define concrete resources, stacks and cross-stack references for the Task's approved architecture",
    )


def audit_reviewed(run: StepRun) -> Completion:
    """Correct the review's findings within the allowance, and never stop on a finding.

    Findings owned by the contract or the tooling are carried at once; findings still open when
    the correction allowance is spent are carried too, and the build continues. Every finding of
    the shared-capability review is a note, whatever severity it was recorded with: divergence from
    the matrix's guess is corrected in the matrix by ``build:matrix-follow``, never in the code.

    Args:
        run: The ``build:audit-reviewed`` step.

    Returns:
        A clean review, the carried findings recorded, or implementation and repeat-review work.

    """
    params = run.params()
    name: str = check_type(params["review"], str)
    if name == build_reuse.REVIEW:
        return Completion()
    review: dict[str, JsonValue] = _document(run, name)
    required: list[JsonValue] = build_carried.required(check_type(review["findings"], list[JsonValue]))
    build_corrections.record_findings(run, name, required)
    work: list[JsonValue] = build_carried.owned_here(required)
    reason: str = "its correction belongs to the contract or the tooling, or its correction allowance is spent"
    carried: tuple[ValueArtifact, ...] = (build_carried.carry(run, name, required, reason),) if required else ()
    if not work and (review["approved"] is True or required):
        return Completion(artifacts=carried)
    again: str = check_type(params["again"], str)
    if _count(run, again, name) >= build_rounds():
        return Completion(artifacts=carried)
    return Completion(
        add=(
            StepGroup((
                _new("build:correct-findings", "Resolve the independent review findings", {"review": name}),
                _new(again, "Re-review the corrected work against its prior findings"),
            )),
        ),
    )


def _correct(run: StepRun) -> Completion:
    """Select the specialists for one review's unresolved findings, without a fresh whole-Task review.

    Documentation-owned findings go to the documentation lead and its writers; the other findings
    the build corrects go to the implementation lead.

    Returns:
        The documentation lead's selection when every finding to correct is a document's, otherwise
        the implementation lead's selection and its plan, followed by the documentation correction
        when documents are owed too.

    """
    review: str = check_type(run.params()["review"], str)
    findings: list[JsonValue] = check_type(_document(run, review)["findings"], list[JsonValue])
    work: list[JsonValue] = build_carried.owned_here(build_carried.required(findings))
    documents: list[JsonValue] = build_carried.documentation(work)
    if documents and len(documents) == len(work):
        return correct_documents(run, review)
    then: tuple[NewStep, ...] = (
        (_new("build:correct-documents", "Correct the review's documentation findings", {"review": review}),)
        if documents
        else ()
    )
    return reasoned(
        run,
        "implementation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "implementationSelection"),
        f"Select the implementation specialists needed to resolve only the unresolved findings of the {review} "
        "review and the artifacts they name; accepted unrelated work stays as it is. Findings owned by the "
        "contract or the tooling are carried as recorded residuals, and findings owned by documentation go to "
        "the documentation writers; neither is implementation work",
        followups=(_new("build:plan-code", "Plan the selected code specialists and suite check"), *then),
    )


def correct_documents(run: StepRun, review: str, then: tuple[NewStep, ...] = ()) -> Completion:
    """Select documentation writers for one review's documentation-owned findings.

    Args:
        run: The step that corrects the review's findings.
        review: The artifact name of the review that raised the findings.
        then: Steps that follow the writers' corrections, such as the re-review.

    Returns:
        The documentation lead's selection, followed by the selected writers' corrections.

    """
    return reasoned(
        run,
        "documentation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "documentationSelection"),
        f"Select the documentation specialists (for example readme-writer, changelog-writer or "
        f"developer-documentation-writer) needed to resolve only the findings of the {review} review owned by "
        "documentation, and the documents they name",
        followups=(_new("build:docs-write", "Correct the review's documentation findings", {"review": review}), *then),
    )


def _correct_documents(run: StepRun) -> Completion:
    """Start the documentation correction of the review a step names.

    Returns:
        The documentation lead's selection and the selected writers' corrections.

    """
    return correct_documents(run, check_type(run.params()["review"], str))


def _docs(run: StepRun) -> Completion:
    """Select documentation specialists only for documents this change makes stale.

    Returns:
        The documentation lead's bounded subject judgment, or the policy's recorded omission.

    """
    decision: build_policy.Decision = build_policy.decide(run, "docs")
    if decision.action == "omit":
        return Completion(artifacts=(decision.artifact(),))
    selected: Completion = reasoned(
        run,
        "documentation-lead",
        OutputContract(CONTRACTS / "build-selection.schema.json", "documentationSelection"),
        "Select documentation specialists for the actual public and internal contracts changed by this Task",
        followups=(_new("build:docs-write", "Update the documentation this Task made stale"),),
    )
    return Completion(artifacts=(*selected.artifacts, decision.artifact()), add=selected.add)


def _docs_write(run: StepRun) -> Completion:
    """Plan the selected real documentation writers.

    Returns:
        Writer steps; no command relay or universal fixed documentation roster.

    """
    agents: list[str] = check_type(_document(run, "documentationSelection")["agents"], list[str])
    if not agents:
        return Completion()
    review: str = check_type(run.params().get("review", ""), str)
    reviewed: dict[str, JsonValue] = {"review": review} if review else {}
    steps = tuple(
        _new("build:docs-specialist", f"Update stale documentation with {agent}", {"agent": agent, **reviewed})
        for agent in agents
    )
    return Completion(add=(StepGroup(steps),))


def _docs_specialist(run: StepRun) -> Completion:
    """Start the documentation specialist chosen for the changed subject.

    Returns:
        Its genuine writing session.

    """
    params: Mapping[str, JsonValue] = run.params()
    agent: str = check_type(params["agent"], str)
    review: str = check_type(params.get("review", ""), str)
    request: str = (
        f"Resolve the findings of the {review} review owned by documentation, in the documents they name"
        if review
        else "Update the documents this Task's code and tests made stale"
    )
    return reasoned(
        run,
        agent,
        OutputContract(CONTRACTS / "build-implementation.schema.json", "documentationWork"),
        request,
    )


def attach_reviews(registry: Registry) -> None:
    """Register migration-compatible regression and documentation handler keys.

    Args:
        registry: The build flow's registry.

    Raises:
        TypeError: The registry is invalid.

    """
    if not isinstance(registry, Registry):
        message: str = "build reviews require Registry"
        raise TypeError(message)
    handlers = {
        "build:regression-assess": _scope_initial,
        "build:regression-reassess": _scope_initial,
        "build:regression-review": _review_initial,
        "build:regression-validate": _validate_initial,
        "build:regression-map": _scope_final,
        "build:regression-remap": _scope_final,
        "build:regression-map-review": _review_final,
        "build:regression-verify": _validate_final,
        "build:regression-tests": _regression_tests,
        "build:reuse-audit": _reuse,
        "build:cds-audit": _cds,
        "build:design-source": _design,
        "build:infra-intent": _infrastructure,
        "build:correct-findings": _correct,
        "build:correct-documents": _correct_documents,
        "build:docs-audit": _docs,
        "build:docs-write": _docs_write,
        "build:docs-specialist": _docs_specialist,
    }
    for key, handler in handlers.items():
        registry.script_step(key)(handler)
