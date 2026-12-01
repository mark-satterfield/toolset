"""Find the missing work that implementers and reviewers report, whether or not the suite passes.

A passing suite does not prove that a Task has what it needs. Before the build goes on from the
step that takes a report, the report is diagnosed as a failing suite is (``build_prerequisites``).
Each kind of report is named by the step its Task continues at once the missing work is there.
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
RECHECK: Final = "build:implementation-recheck"
CDS_AUDIT: Final = "build:cds-audit"
FINAL_REVIEW: Final = "build:final-review"
PREREQUISITES: Final = "prerequisites"


@dataclass(frozen=True)
class Report:
    """One kind of report.

    Attributes:
        review: The artifact of the review that reports; None for the implementers.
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
        The prerequisites the latest implementers report, or the blocking contract findings of the
        review. A finding that names exact wrong text is recorded without a diagnosis.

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
    return [
        json_object(row)
        for step in steps[planned:]
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == PREREQUISITES
        for row in check_type(artifact["value"], list[JsonValue])
    ]


def identity(run: StepRun, again: str) -> list[str]:
    """Tell one report from another, however the implementers word it and whatever they change.

    Args:
        run: The current build step.
        again: The kind of report.

    Returns:
        The repositories of the missing prerequisites, or the review's findings.

    """
    name: str = "repository" if REPORTS[again].review is None else "detail"
    return sorted({str(row[name]) for row in rows(run, again)})


def take_again(again: str) -> NewStep:
    """Plan the step that takes the report, which goes on with what its diagnosis decided.

    Args:
        again: The kind of report.

    Returns:
        The step.

    """
    report: Report = REPORTS[again]
    return new_step(report.taken_by, "Go on with the diagnosed report", dict(report.params))


def resumed(again: str) -> tuple[NewStep, ...]:
    """Plan how the Task continues once the missing work is there.

    Args:
        again: The kind of report.

    Returns:
        The steps.

    """
    return tuple(new_step(key, "Build what needed the missing work") for key in REPORTS[again].resume)
