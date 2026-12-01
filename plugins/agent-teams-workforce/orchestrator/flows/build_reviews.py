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
from orchestrator.core.handback_contract import OTHER_CAUSE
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


def _carried(run: StepRun, errors: list[str], evidence: Path | None) -> ValueArtifact:
    """Record what a regression check still finds once its rounds are spent, and carry it.

    Each error is one ``regression-carried`` finding for the Task (``core.findings``) and one
    contract finding the build carries (``build_carried``).

    Returns:
        The ``carriedFindings`` value artifact.

    """
    shown: tuple[str, ...] = () if evidence is None else (str(evidence),)
    findings: list[JsonValue] = []
    error: str
    for error in errors:
        record_for_run(run, str(run.bead), kind="regression-carried", detail=error, evidence=shown)
        findings.append({"severity": "improvement", "owner": "contract", "detail": error})
    return build_carried.carry("regressionEvidence", findings, CARRY_REASON)


def regression_document(run: StepRun, output: Path, result: CommandResult) -> dict[str, JsonValue]:
    """Read what regression.py reported, which exits 0 with ``ok`` false for the problems it finds.

    A checker that itself stopped, or wrote no result file, fails the step with its whole output as evidence.

    Args:
        run: The step that ran it.
        output: The result file it was told to write.
        result: The finished command.

    Returns:
        Its reported result.

    """
    if result.exit or not output.is_file():
        facts: dict[str, JsonInput] = {**result.to_json(), "output": str(output), "outputWritten": output.is_file()}
        raise run.tools.failure(check_type(run.step["script"], str), OTHER_CAUSE, facts)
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


def _scope(run: StepRun, final: bool) -> Completion:
    """Have the regression specialist assess prior obligations or map their final evidence.

    Returns:
        The actual assessor session, with the shared regression schema.

    """
    name: str = "regressionMapped" if final else "regressionPlan"
    action: str = (
        "Map final test evidence against the approved regression scope for the components this Task changes"
        if final
        else "Assess cumulative regression scope from existing obligations and the full sources, for every "
        "component this Task's Story changes across all of its Tasks (bd show the Task's parent Story and its "
        "children), so the later Tasks of the Story reuse this scope. Discovery reads every document the "
        f"{OTHER_SPECS} input lists: the specs other PRDs wrote for this repository (sameRepository) and the "
        "criteria of other repositories that name it (consumers). Each current requirement they state on a "
        "component the Story changes is in scope as the scope rule says, carried as existing or superseded with "
        "its source, and each listed document the scope does not cite is named in discovery.evidence with why"
    )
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

    Returns:
        The independent reviewer session.

    """
    name: str = "regressionMappedReview" if final else "regressionPlanReview"
    action: str = (
        "Review the final regression evidence mapping against the approved scope"
        if final
        else "Review cumulative regression source coverage and supersession evidence"
    )
    return reasoned(
        run,
        "regression-coverage-reviewer",
        OutputContract(ARTIFACT_CONTRACTS / "regression-review.schema.json", name),
        action,
    )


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

    A scope that still fails validation once its correction rounds are spent is carried
    (:func:`_carried`) and accepted as the scope.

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
                *_unmet_artifacts(document),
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
    if _scope_corrections(run) >= regression_rounds():
        errors: list[str] = check_type(document.get("errors", []), list[str])
        return Completion(
            artifacts=(
                file_artifact("regressionScope", output),
                _carried(run, errors or ["the regression scope failed validation"], output),
            ),
        )
    purpose: str = "Correct the regression scope and validate it again"
    return Completion(
        artifacts=(file_artifact("regressionCorrection", output),),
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


def _unmet_artifacts(document: dict[str, JsonValue]) -> tuple[ValueArtifact, ...]:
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
        build_carried.carry("regressionEvidence", findings, "an existing requirement no completed build proved"),
    )


def _corrections(run: StepRun) -> list[tuple[str, Path]]:
    """List the failure evidence each accepted step recorded as its regressionCorrection.

    Returns:
        Each correcting step's kind and evidence file, in walk order.

    """
    recorded: list[tuple[str, Path]] = []
    for step in accepted_steps(run):
        recorded.extend(
            (step["script"], Path(artifact["path"]))
            for artifact in step["artifacts"]
            if artifact["kind"] == "file" and artifact["name"] == "regressionCorrection"
        )
    return recorded


def _scope_corrections(run: StepRun) -> int:
    """Count the scope corrections since a corrected final verification last reopened the scope.

    A corrected final verification assesses the scope again for the changed tree, so the scope
    corrections before it, the ones made before implementation included, are spent on another scope.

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
        json_object(json.loads(evidence.read_text(encoding="utf-8")))
        for kind, evidence in _corrections(run)
        if kind == VERIFY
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
    their requirement, implementers make a failing new test pass, the final review covers the changed
    tree, and the scope is assessed for the changed tree before it is mapped, reviewed and verified
    again, which covers changed bytes too. The mapping alone cannot write a test that does not exist.

    A blocking review judged under another plugin version is first sent back to be judged again
    (:func:`_stale_review`), which is no correction. Once the failure's allowance is spent, each
    error left is carried (:func:`_carried`) and the verification completes as a passing one does.

    Returns:
        The stale review's re-review, the reassessment or correction steps, or the carried evidence.

    """
    stale: Completion | None = _stale_review(run, output, document)
    if stale is not None:
        return stale
    changed: bool = _drift_only(document)
    rescopes, corrections = _verify_corrections(run)
    if (rescopes if changed else corrections) >= regression_rounds():
        errors: list[str] = check_type(document.get("errors", []), list[str])
        return Completion(
            artifacts=(
                file_artifact("regressionEvidence", output),
                _carried(run, errors or ["the final regression verification failed"], output),
            ),
        )
    keys: tuple[str, ...] = (*RESCOPE, *REMAP) if changed else (*EVIDENCE_WORK, *RESCOPE, *REMAP)
    purpose: str = (
        "Assess the regression scope for the changed sources, then map and verify its evidence"
        if changed
        else "Write the tests the regression mapping review found missing, then map and verify the evidence"
    )
    return Completion(
        artifacts=(file_artifact("regressionCorrection", output),),
        add=(StepGroup(tuple(_new(kind, purpose) for kind in keys)),),
    )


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
    carried: tuple[ValueArtifact, ...] = (build_carried.carry(name, required, reason),) if required else ()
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
