"""Find the missing work that sessions and reviews report, whether or not the suite passes.

A passing suite does not prove that a Task has what it needs. Before the build goes on from the
step that takes a report, the report is diagnosed as a failing suite is (``build_prerequisites``).
Each kind of report is named by the step its Task continues at once the missing work is there,
except two: the refactoring's is named by the step that plans its session, and that of every
session that is neither an implementer's nor the refactoring's by the step that takes it. That is
the final suite, the release checks once the Task is being released, or an earlier step that could
hold the Task before either of them runs.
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
    from step_journal_contract import Step

    from orchestrator.core.journal_steps import NewStep, StepRun

PLAN_CODE: Final = "build:plan-code"
REFACTOR: Final = "build:refactor"
RECHECK: Final = "build:implementation-recheck"
CDS_AUDIT: Final = "build:cds-audit"
FINAL_REVIEW: Final = "build:final-review"
FINAL_SUITE: Final = "build:final-suite"
"""The report of the other sessions: every one that is neither an implementer nor the refactoring."""
RELEASE_CHECKS: Final = "build:release-checks"
"""The report of the other sessions once the Task is being released."""
SNAPSHOT: Final = "build:refactor-snapshot"
PACKAGE_UPGRADE: Final = "build:package-upgrade"
RELEASE_VERSION_CHECKED: Final = "build:release-version-checked"
INTEGRATE: Final = "build:integrate"
RELEASE_INTEGRATE: Final = "build:release-integrate"
INTEGRATING: Final = frozenset({PACKAGE_UPGRADE, RELEASE_VERSION_CHECKED, INTEGRATE, RELEASE_INTEGRATE})
"""The reports whose diagnosis plans no integration first.

A merge or pick can be in progress, the package upgrade is itself what an integration plans, and the
release version is checked against the commit it was set on.
"""
OTHERS: Final = frozenset({FINAL_SUITE, RELEASE_CHECKS, SNAPSHOT}) | INTEGRATING
"""The kinds that read the other sessions' report."""
TAKEN: Final = "reportTaken"
"""Recorded by a diagnosis of the other sessions' report that does not hold the Task: what it read is done."""
FINAL_RUN: Final = "finalRun"
CODE_WORK: Final = "codeWork"
"""The artifact of an implementer's session."""
PREREQUISITES: Final = "prerequisites"
REFACTOR_WORK: Final = "refactorWork"
"""The artifact of the refactoring session, recorded with the prerequisites it reports."""
JUDGED_PARAM: Final = "judged"
"""The parameter of the step that takes the refactoring's report, once its suite is judged."""


@dataclass(frozen=True)
class Report:
    """One kind of report.

    Attributes:
        review: The artifact of the review that reports; None when sessions that change files report.
        taken_by: The step that takes the report.
        resume: The steps the Task continues with once the missing work is there.
        params: The parameters of ``taken_by``, also where ``resume`` names it.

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
    FINAL_SUITE: Report(None, FINAL_SUITE, (RECHECK, FINAL_REVIEW, FINAL_SUITE)),
    RELEASE_CHECKS: Report(None, RELEASE_CHECKS, (RELEASE_CHECKS,)),
    SNAPSHOT: Report(None, SNAPSHOT, (RECHECK, SNAPSHOT)),
    PACKAGE_UPGRADE: Report(None, PACKAGE_UPGRADE, (PACKAGE_UPGRADE,)),
    RELEASE_VERSION_CHECKED: Report(None, RELEASE_VERSION_CHECKED, (RELEASE_INTEGRATE,)),
    INTEGRATE: Report(None, INTEGRATE, (INTEGRATE,), {"again": INTEGRATE}),
    RELEASE_INTEGRATE: Report(None, RELEASE_INTEGRATE, (RELEASE_INTEGRATE,)),
}


def _reported(steps: list[Step]) -> list[dict[str, JsonValue]]:
    """Read the prerequisites steps report.

    Returns:
        The rows, in step order.

    """
    return [
        json_object(row)
        for step in steps
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == PREREQUISITES
        for row in check_type(artifact["value"], list[JsonValue])
    ]


def _others_since(run: StepRun, name: str) -> list[dict[str, JsonValue]]:
    """Read what the other sessions report after the latest step that recorded an artifact.

    Returns:
        The rows; every one when no step recorded it.

    """
    steps: list[Step] = accepted_steps(run)
    names: list[set[str]] = [{artifact["name"] for artifact in step["artifacts"]} for step in steps]
    start: int = max((place for place, held in enumerate(names) if name in held), default=-1) + 1
    return _reported([
        step
        for step, held in zip(steps[start:], names[start:], strict=True)
        if held.isdisjoint({CODE_WORK, REFACTOR_WORK})
    ])


def reported_since_final_suite(run: StepRun) -> bool:
    """Tell whether another session reported missing work that the final suite did not take.

    Args:
        run: The step that commits.

    Returns:
        True when the final suite must run again before the commit.

    """
    return bool(_others_since(run, FINAL_RUN))


def rows(run: StepRun, again: str) -> list[dict[str, JsonValue]]:
    """Read what is reported missing.

    Args:
        run: The current build step.
        again: The kind of report.

    Returns:
        The prerequisites the latest implementers, the latest refactoring, or the other sessions whose
        report is not taken yet report; or the blocking contract findings of the review. A finding
        that names exact wrong text is recorded without a diagnosis.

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
    if again in OTHERS:
        return _others_since(run, TAKEN)
    steps = accepted_steps(run)
    planned: int = max((place for place, step in enumerate(steps) if step.get("script") == PLAN_CODE), default=0)
    name, start = (REFACTOR_WORK, 0) if again == REFACTOR else (CODE_WORK, planned)
    made = [step for step in steps[start:] if any(artifact["name"] == name for artifact in step["artifacts"])]
    return _reported(made[-1:] if again == REFACTOR else made)


def identity(run: StepRun, again: str) -> tuple[str, list[str]]:
    """Tell one report from another, however it is worded and whatever its sessions change.

    All sessions that change files report the same things, so what one of them reported and had
    diagnosed is not diagnosed again for another.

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
    report: Report = REPORTS[again]
    return tuple(
        new_step(key, "Build what needed the missing work", dict(report.params) if key == report.taken_by else {})
        for key in report.resume
    )
