"""Find the missing work that implementers, the refactoring and reviewers report, whether or not the suite passes.

A passing suite does not prove that a Task has what it needs. Before the build goes on from the
step that takes a report, the report is diagnosed as a failing suite is (``build_prerequisites``).
Each kind of report is named by the step its Task continues at once the missing work is there; the
refactoring's is named by the step that plans its session.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object
from orchestrator.flows.build_corrections import CONTRACT, SPECIFICATION
from orchestrator.flows.build_sessions import accepted_steps
from orchestrator.flows.build_state import artifact_document, new_step

if TYPE_CHECKING:
    from orchestrator.core.journal_steps import NewStep, StepRun

PLAN_CODE: Final = "build:plan-code"
REFACTOR: Final = "build:refactor"
RECHECK: Final = "build:implementation-recheck"
CDS_AUDIT: Final = "build:cds-audit"
FINAL_REVIEW: Final = "build:final-review"
PREREQUISITES: Final = "prerequisites"
REFACTOR_WORK: Final = "refactorWork"
"""The artifact of the refactoring session, recorded with the prerequisites it reports."""
JUDGED_PARAM: Final = "judged"
"""The parameter of the step that takes the refactoring's report, once its suite is judged."""


@dataclass(frozen=True)
class Report:
    """One kind of report.

    Attributes:
        review: The artifact of the review that reports; None for implementers and the refactoring.
        taken_by: The step that takes the report.
        resume: The steps the Task continues with once the missing work is there.
        params: The parameters of ``taken_by``.

    """

    review: str | None
    taken_by: str
    resume: tuple[str, ...]
    params: dict[str, JsonValue] = field(default_factory=dict)


REPORTS: Final[dict[str, Report]] = {
    PLAN_CODE: Report(None, "build:green-check", (PLAN_CODE,)),
    REFACTOR: Report(None, "build:refactor-check", (RECHECK, FINAL_REVIEW), {JUDGED_PARAM: True}),
    RECHECK: Report("codeReview", "build:code-reviewed", (RECHECK,)),
    CDS_AUDIT: Report(
        "cdsReview",
        "build:audit-reviewed",
        (RECHECK, CDS_AUDIT),
        {"review": "cdsReview", "again": CDS_AUDIT},
    ),
    FINAL_REVIEW: Report("finalCodeReview", "build:final-review-checked", (RECHECK, FINAL_REVIEW)),
}


def rows(run: StepRun, again: str) -> list[dict[str, JsonValue]]:
    """Read what is reported missing.

    Args:
        run: The current build step.
        again: The kind of report.

    Returns:
        The prerequisites the latest implementers or the latest refactoring report, or the blocking
        contract findings of the review. A finding that names exact wrong text is recorded without a diagnosis.

    """
    review: str | None = REPORTS[again].review
    if review is not None:
        found: list[dict[str, JsonValue]] = [
            json_object(finding) for finding in check_type(artifact_document(run, review)["findings"], list[JsonValue])
        ]
        return [
            finding
            for finding in found
            if finding["severity"] == "blocking" and finding.get("owner") == CONTRACT and SPECIFICATION not in finding
        ]
    steps = accepted_steps(run)
    planned: int = max((place for place, step in enumerate(steps) if step.get("script") == PLAN_CODE), default=0)
    refactored = [step for step in steps if any(artifact["name"] == REFACTOR_WORK for artifact in step["artifacts"])]
    return [
        json_object(row)
        for step in (refactored[-1:] if again == REFACTOR else steps[planned:])
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == PREREQUISITES
        for row in check_type(artifact["value"], list[JsonValue])
    ]


def identity(run: StepRun, again: str) -> tuple[str, list[str]]:
    """Tell one report from another, however it is worded and whatever its sessions change.

    The implementers and the refactoring report the same things, so what one of them reported and
    had diagnosed is not diagnosed again for the other.

    Args:
        run: The current build step.
        again: The kind of report.

    Returns:
        The phase, and the repositories of the missing prerequisites or the review's findings.

    """
    found: list[dict[str, JsonValue]] = rows(run, again)
    if REPORTS[again].review is None:
        return PLAN_CODE, sorted({str(row["repository"]) for row in found})
    return again, sorted({str(row["detail"]) for row in found})


def take_again(again: str) -> NewStep:
    """Plan the step that takes the report, which goes on with what its diagnosis decided.

    Args:
        again: The kind of report.

    Returns:
        The step.

    """
    report: Report = REPORTS[again]
    return new_step(report.taken_by, "Go on with the report of missing work", dict(report.params))


def resumed(again: str) -> tuple[NewStep, ...]:
    """Plan how the Task continues once the missing work is there.

    Args:
        again: The kind of report.

    Returns:
        The steps.

    """
    return tuple(new_step(key, "Build what needed the missing work") for key in REPORTS[again].resume)
