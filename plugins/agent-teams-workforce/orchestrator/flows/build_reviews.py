"""Reuse, design, review-correction and documentation work in the Task's Python journal."""

from __future__ import annotations

from typing import TYPE_CHECKING

from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import Completion, NewStep, StepGroup, StepRun, value_artifact
from orchestrator.flows import build_carried, build_corrections, build_policy, build_reuse
from orchestrator.flows.build_sessions import OutputContract, reasoned
from orchestrator.flows.build_state import CONTRACTS, build_rounds
from orchestrator.flows.build_state import (
    artifact_document as _document,
)
from orchestrator.flows.build_state import (
    count_in_dispatch as _count,
)
from orchestrator.flows.build_state import (
    new_step as _new,
)
from orchestrator.flows.elaboration_files import project_root

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from step_journal_contract import ValueArtifact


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
    """Register the reuse, design, review-correction and documentation handler keys.

    Args:
        registry: The build flow's registry.

    Raises:
        TypeError: The registry is invalid.

    """
    if not isinstance(registry, Registry):
        message: str = "build reviews require Registry"
        raise TypeError(message)
    handlers = {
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
