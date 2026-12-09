"""Record the specification text the repository's commit hooks reject, and wait for its correction.

A committing step whose hooks still reject its commit after its one correction round, and whose
fixer reported in ``specConflicts`` that the approved specification requires the rejected code,
plans ``build:hook-spec`` (``build_hooks.correction``). This step records each such text as a
``wrong-spec`` correction (``build_corrections.wrong_text``) whose authority is the hooks' own
finding, so the elaboration lane corrects the specification so that the code it requires passes
the hooks; no rule is suppressed or reconfigured. The Task waits at ``build:correction-ready``
with its ``holdInputs``, like every other correction wait, and resumes at its green-phase
judgment: the suite is judged against the corrected text, the tests and code that hold the old
text are corrected, and the step commits again with a fresh correction round.

A conflict whose finding the hooks no longer report, or whose text cannot be recorded, is a
finding; when nothing is left to wait for, the Task is held as for any rejection
(``build_hooks.hold``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows import build_correction_wait, build_corrections, build_hooks
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.build_state import artifact_document, artifact_file, new_step

AGAIN: Final = "build:green-reviewed"
"""The judgment the Task resumes at once its specification is corrected: the green suite, judged anew."""
AUTHORITY: Final = "hook-findings.txt"
"""The plain-text copy of the hooks' output that each record cites as its authority."""


def _authority(run: StepRun, rejection: dict[str, JsonValue]) -> Path:
    """Write the hooks' output as plain text, under a heading that names the hooks.

    Returns:
        The file.

    """
    path: Path = run.context.work / "build" / str(run.step["id"]) / AUTHORITY
    path.parent.mkdir(parents=True, exist_ok=True)
    hooks: list[str] = check_type(rejection["hooks"], list[str])
    path.write_text(f"# {', '.join(hooks)}\n\n{check_type(rejection['output'], str)}\n", encoding="utf-8")
    return path


def _entry(
    conflict: dict[str, JsonValue],
    authority: Path,
    heading: str,
    evidence: list[JsonValue],
) -> dict[str, JsonValue]:
    """State one conflict as the wrong text the elaboration lane corrects.

    Returns:
        The entry ``build_corrections.wrong_text`` reads.

    """
    finding: str = check_type(conflict["finding"], str)
    reason: str = (
        f"{check_type(conflict['reason'], str)} The repository's commit hooks reject the code this text "
        f"requires ({finding}). Correct the text so that the code it requires passes them; no rule may be "
        "suppressed or reconfigured."
    )
    return {
        "file": conflict["specFile"],
        "wrongText": conflict["specText"],
        "reason": reason,
        "authority": {"path": str(authority), "heading": heading, "text": finding},
        "evidence": evidence,
    }


def record(run: StepRun) -> Completion:
    """Record the specification text the hooks reject, and plan the wait for its correction.

    Args:
        run: The ``build:hook-spec`` step.

    Returns:
        The records the Task waits for and the correction wait, which resumes the green-phase judgment.

    """
    rejection: dict[str, JsonValue] = json_object(latest(run, build_hooks.HOOK_REJECTION))
    report: str = check_type(rejection["output"], str)
    work: Path = artifact_file(run, build_hooks.FIX_WORK)
    authority: Path = _authority(run, rejection)
    heading: str = authority.read_text(encoding="utf-8").splitlines()[0]
    consumer: build_corrections.Consumer = build_corrections.consumer_of(run, str(work))
    evidence: list[JsonValue] = [rejection["evidence"], str(authority)]
    waited: list[str] = []
    conflicts: list[JsonValue] = check_type(
        artifact_document(run, build_hooks.FIX_WORK).get(build_hooks.CONFLICTS, []),
        list[JsonValue],
    )
    for item in conflicts:
        conflict: dict[str, JsonValue] = json_object(item)
        if check_type(conflict["finding"], str) not in report:
            _carried(run, work, f"the hooks no longer report {conflict['finding']}")
            continue
        try:
            problem: corrections.Problem = build_corrections.wrong_text(
                consumer,
                _entry(conflict, authority, heading, evidence),
            )
            waited.append(str(consumer.record(problem)))
        except (build_corrections.RefusedError, corrections.CorrectionError) as error:
            _carried(run, work, str(error))
    unsettled: list[str] = [
        path for path in waited if not corrections.settled(corrections.read(Path(path)), consumer.bead.id)
    ]
    if not unsettled:
        headline: str = (
            f"{run.bead} is stopped until its worktree changes: the repository's commit hooks still reject "
            "its commit, and no specification correction is left to wait for:\n"
            f"{chr(10).join(report.splitlines()[: build_hooks.HEADLINE_REPORT_LINES])}"
        )
        build_hooks.hold(
            run,
            "commit-hook-rejected",
            StepError(build_hooks.SPEC_STAGE, OTHER_CAUSE, (headline, str(work))),
            headline,
        )
    wait: build_corrections.Wait = build_corrections.Wait(records=unsettled)
    gate = new_step(
        build_correction_wait.GATE,
        "Wait for the specification the commit hooks reject to be corrected",
        {"again": AGAIN},
    )
    return Completion(
        artifacts=(value_artifact(build_correction_wait.WAIT, wait.artifact()),),
        add=(StepGroup((gate,)),),
    )


def _carried(run: StepRun, work: Path, detail: str) -> None:
    """Record a conflict that cannot become a specification correction as a finding for the Task."""
    record_for_run(run, str(run.bead), kind="commit-hook-rejected", detail=detail, evidence=(str(work),))


HANDLERS: Final = {build_hooks.SPEC_STAGE: record}
"""The build script keys this module handles."""
