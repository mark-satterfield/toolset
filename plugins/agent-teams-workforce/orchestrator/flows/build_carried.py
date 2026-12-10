"""Carry review findings the build does not correct, so they are recorded rather than stop the build.

A review finding is a judgment that something should change, never an error. The build corrects
the findings its own specialists own (implementation, tests and documentation) within the correction
allowance.
A finding owned by the contract or the tooling, and a finding still open when its correction
allowance is spent, is carried: recorded on the deciding step as the ``carriedFindings`` value
artifact and reported in the build handback, and the build continues. A failing deterministic check
(the repository's lint task, an infrastructure Task's CDK synth) is not a review finding and is never
carried: ``build_checks`` routes it to its owner's correction or holds the Task.

A finding owned by the tooling is also recorded as a ``tooling-finding`` finding
(:func:`record_tooling`), where the polyrepo tooling owners (the checks-sync of the control
repository) read it: it names the repository, the review, hook or check, and the evidence. Each
detail is recorded once per repository, however often a build carries it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.findings import findings_file
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import value_artifact
from orchestrator.core.step_findings import record_for_run

if TYPE_CHECKING:
    from collections.abc import Sequence

    from step_journal_contract import Step, ValueArtifact

    from orchestrator.core.journal_steps import StepRun

TOOLING: Final = "tooling"
"""The owner of a finding whose correction is to the repository's hooks, checks or their configuration."""
CARRIED: Final = "carriedFindings"
"""The value artifact that holds the review findings a step carried instead of correcting."""
CARRIED_OWNERS: Final = frozenset({"contract", TOOLING})
"""Owners whose corrections no build specialist makes: the governing requirements, and the tooling."""
DOCUMENTATION: Final = "documentation"
"""The owner of a finding whose correction is to a document, made by a documentation writer."""
TOOLING_FINDING: Final = "tooling-finding"
NOTE: Final = "note"
UNASSIGNED: Final = "unassigned"
KEPT_FIELDS: Final = ("severity", "detail", "file", "line")


def required(findings: list[JsonValue]) -> list[JsonValue]:
    """Select the findings that ask for a change.

    Returns:
        Every finding whose severity is not a note.

    """
    return [finding for finding in findings if json_object(finding)["severity"] != NOTE]


def contract_unless_owned(findings: list[JsonValue]) -> list[JsonValue]:
    """Give each finding no review assigned an owner to the contract, so the build carries it.

    Returns:
        The findings, each one without an owner given the owner ``contract``.

    """
    return [
        finding if json_object(finding).get("owner") else {**json_object(finding), "owner": "contract"}
        for finding in findings
    ]


def owned_elsewhere(findings: list[JsonValue]) -> list[JsonValue]:
    """Select the findings whose correction belongs to the contract or the tooling.

    Returns:
        The findings the build carries instead of correcting.

    """
    return [finding for finding in findings if json_object(finding).get("owner") in CARRIED_OWNERS]


def owned_here(findings: list[JsonValue]) -> list[JsonValue]:
    """Select the findings the build's own specialists correct.

    Returns:
        The findings whose owner is not the contract or the tooling.

    """
    return [finding for finding in findings if json_object(finding).get("owner") not in CARRIED_OWNERS]


def documentation(findings: list[JsonValue]) -> list[JsonValue]:
    """Select the findings whose correction is to a document.

    Returns:
        The findings the documentation writers correct.

    """
    return [finding for finding in findings if json_object(finding).get("owner") == DOCUMENTATION]


def repository_of(run: StepRun) -> str:
    """Name the repository the Task builds.

    Returns:
        The folder name of the bead's ``repoPath``.

    """
    bead: dict[str, JsonValue] = json_object(run.context.args["bead"])
    return Path(check_type(bead["repoPath"], str)).name


def _recorded(run: StepRun, detail: str) -> bool:
    """Tell whether the Task's Epic already holds this tooling finding.

    Returns:
        True when a ``tooling-finding`` line with this detail is in the Epic's findings file.

    """
    path: Path = findings_file(run.context.work.parent, str(run.bead))
    if not path.is_file():
        return False
    folded: str = " ".join(detail.split())
    lines: list[str] = path.read_text(encoding="utf-8").splitlines()
    return any(
        entry.get("kind") == TOOLING_FINDING and entry.get("detail") == folded
        for entry in (json_object(json.loads(line)) for line in lines if line.strip())
    )


def record_tooling(run: StepRun, subject: str, problem: str, evidence: Sequence[str]) -> str:
    """Record, once per repository, that the repository's tooling needs a change only its owner makes.

    Args:
        run: The step that found it.
        subject: The hook, check, review or configuration file concerned.
        problem: What is wrong, with the diff or the output that shows it.
        evidence: Paths or quoted text.

    Returns:
        The finding's detail: the repository, the subject and the problem.

    """
    detail: str = f"{repository_of(run)}: {subject}: {problem}"
    if not _recorded(run, detail):
        record_for_run(run, str(run.bead), kind=TOOLING_FINDING, detail=detail, evidence=evidence)
    return detail


def carry(run: StepRun, review: str, findings: list[JsonValue], reason: str) -> ValueArtifact:
    """Record review findings the build carries instead of correcting.

    Each finding the tooling owns is also recorded as a tooling finding (:func:`record_tooling`).

    Args:
        run: The step that carries them.
        review: The artifact name of the review that raised the findings.
        findings: The findings carried.
        reason: Why the build carries them rather than corrects them.

    Returns:
        The ``carriedFindings`` value artifact.

    """
    for tooling in (json_object(finding) for finding in findings if json_object(finding).get("owner") == TOOLING):
        located: str = ":".join(str(tooling[key]) for key in ("file", "line") if key in tooling)
        record_tooling(run, review, f"{located} {tooling.get('detail')}".strip(), (located or review,))
    entries: list[JsonValue] = []
    finding: JsonValue
    for finding in findings:
        source: dict[str, JsonValue] = json_object(finding)
        entry: dict[str, JsonValue] = {key: source[key] for key in KEPT_FIELDS if key in source}
        entry["owner"] = source.get("owner") or UNASSIGNED
        entry["review"] = review
        entry["reason"] = reason
        entries.append(entry)
    return value_artifact(CARRIED, entries)


def collected(steps: list[Step]) -> list[JsonValue]:
    """Collect every finding the accepted steps carried, once each.

    Args:
        steps: The accepted journal steps, in walk order.

    Returns:
        The carried findings, the first record of each owner and detail kept.

    """
    seen: set[tuple[str, str]] = set()
    found: list[JsonValue] = []
    step: Step
    for step in steps:
        for artifact in step["artifacts"]:
            if artifact["name"] != CARRIED or artifact["kind"] != "value":
                continue
            entry: JsonValue
            for entry in check_type(artifact["value"], list[JsonValue]):
                record: dict[str, JsonValue] = json_object(entry)
                key: tuple[str, str] = (str(record.get("owner")), str(record.get("detail")))
                if key not in seen:
                    seen.add(key)
                    found.append(entry)
    return found
