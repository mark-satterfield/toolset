"""Record the specification text a check or the commit hooks reject, and wait for its correction.

A step whose producer reported in ``specConflicts`` that the approved specification requires code a
lint, format, type, synth or hook finding rejects plans ``build:hook-spec`` with :func:`planned`,
naming the accepted work that reports the conflicts (``work``: ``hookFixWork`` after a hook fix,
``lintFixWork`` after a check fix, ``codeWork`` or ``refactorWork`` after the implementers or the
refactoring) and the value artifact whose command evidence reports the findings (``authority``:
``commitHookRejection``, ``checkFindings``, or a ``greenRun`` or ``redRun`` whose deterministic check
failed). ``build_hooks.correction`` plans it with ``hookFixWork`` and ``commitHookRejection``.

This step records each such text as a ``wrong-spec`` correction (``build_corrections.wrong_text``)
whose authority is the finding itself, so the elaboration lane corrects the specification so that
the code it requires passes the check; no rule is suppressed or reconfigured. The Task waits at
``build:correction-ready`` with its ``holdInputs``, like every other correction wait, and resumes
at its green-phase judgment (``again``, ``build:green-reviewed`` unless the planning step names
another): the suite is judged against the corrected text, the tests and code that hold the old text
are corrected, and the step that found the findings runs again.

A conflict whose finding the command evidence no longer reports, or whose text cannot be recorded,
is a finding; when nothing is left to wait for, the Task is held as for any rejection
(``build_hooks.hold``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows import build_correction_wait, build_corrections, build_findings, build_hooks
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.build_state import artifact_document, artifact_file, new_step

if TYPE_CHECKING:
    from orchestrator.core.journal_steps import NewStep

AGAIN: Final = "build:green-reviewed"
"""The judgment the Task resumes at once its specification is corrected: the green suite, judged anew."""
AUTHORITY: Final = "hook-findings.txt"
"""The plain-text copy of the check's or hooks' output that each record cites as its authority."""
WORK_PARAM: Final = "work"
AUTHORITY_PARAM: Final = "authority"
AGAIN_PARAM: Final = "again"


def planned(
    work: str,
    authority: str,
    description: str = "Record the specification the checks reject",
    again: str = AGAIN,
) -> NewStep:
    """Plan the step that records the specification text a check or the hooks reject.

    Args:
        work: The accepted work whose ``specConflicts`` name the findings (``hookFixWork``,
            ``lintFixWork``, ``codeWork`` or ``refactorWork``).
        authority: The value artifact whose ``evidence`` (a command evidence file) reports the findings,
            and whose ``hooks`` or ``check`` names what reported them (``commitHookRejection``,
            ``checkFindings``, ``greenRun`` or ``redRun``).
        description: The step's description.
        again: The step the Task resumes at once the specification is corrected.

    Returns:
        The ``build:hook-spec`` step.

    """
    params: dict[str, JsonValue] = {WORK_PARAM: work, AUTHORITY_PARAM: authority, AGAIN_PARAM: again}
    return new_step(build_hooks.SPEC_STAGE, description, params)


def _reporter(rejection: dict[str, JsonValue]) -> str:
    """Name what reported the findings: the hooks, else the check.

    Returns:
        The hook ids, or the check.

    """
    hooks: JsonValue = rejection.get("hooks")
    if hooks is not None:
        return ", ".join(check_type(hooks, list[str]))
    return check_type(rejection["check"], str)


def _reported(rejection: dict[str, JsonValue]) -> str:
    """Read the complete output that reported the findings.

    Returns:
        The command evidence's output; the recorded trimmed output or tail when the evidence is gone.

    """
    try:
        return build_findings.output_of(Path(check_type(rejection["evidence"], str)))
    except OSError, ValueError, TypeError:
        return check_type(rejection.get("output", rejection.get("tail", "")), str)


def _authority(run: StepRun, reporter: str, report: str) -> Path:
    """Write the output as plain text, under a heading that names what reported it.

    Returns:
        The file.

    """
    path: Path = run.context.work / "build" / str(run.step["id"]) / AUTHORITY
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {reporter}\n\n{report}\n", encoding="utf-8")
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
        f"{check_type(conflict['reason'], str)} The repository's checks reject the code this text "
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


def _recorded(run: StepRun, work: Path, rejection: dict[str, JsonValue], conflicts: list[JsonValue]) -> list[str]:
    """Record each conflict whose finding the command evidence still reports as a wrong-spec correction.

    Args:
        run: The ``build:hook-spec`` step.
        work: The accepted work that reports the conflicts.
        rejection: The artifact whose command evidence reports the findings.
        conflicts: The work's ``specConflicts``.

    Returns:
        Each record's path; a conflict that cannot be recorded is a finding instead.

    """
    report: str = _reported(rejection)
    authority: Path = _authority(run, _reporter(rejection), report)
    heading: str = authority.read_text(encoding="utf-8").splitlines()[0]
    consumer: build_corrections.Consumer = build_corrections.consumer_of(run, str(work))
    evidence: list[JsonValue] = [rejection["evidence"], str(authority)]
    waited: list[str] = []
    for item in conflicts:
        conflict: dict[str, JsonValue] = json_object(item)
        if check_type(conflict["finding"], str) not in report:
            _carried(run, work, f"the checks no longer report {conflict['finding']}")
            continue
        try:
            problem: corrections.Problem = build_corrections.wrong_text(
                consumer,
                _entry(conflict, authority, heading, evidence),
            )
            waited.append(str(consumer.record(problem)))
        except (build_corrections.RefusedError, corrections.CorrectionError) as error:
            _carried(run, work, str(error))
    return waited


def record(run: StepRun) -> Completion:
    """Record the specification text a check or the hooks reject, and plan the wait for its correction.

    Args:
        run: The ``build:hook-spec`` step; its ``work`` and ``authority`` parameters name the accepted
            work and the findings' artifact (:func:`planned`), ``hookFixWork`` and
            ``commitHookRejection`` when it names none.

    Returns:
        The records the Task waits for and the correction wait, which resumes at ``again``.

    """
    params: dict[str, JsonValue] = dict(run.params())
    work_name: str = check_type(params.get(WORK_PARAM, build_hooks.FIX_WORK), str)
    rejection: dict[str, JsonValue] = json_object(
        latest(run, check_type(params.get(AUTHORITY_PARAM, build_hooks.HOOK_REJECTION), str)),
    )
    work: Path = artifact_file(run, work_name)
    conflicts: list[JsonValue] = check_type(
        artifact_document(run, work_name).get(build_hooks.CONFLICTS, []),
        list[JsonValue],
    )
    bead: str = str(run.bead)
    unsettled: list[str] = [
        path
        for path in _recorded(run, work, rejection, conflicts)
        if not corrections.settled(corrections.read(Path(path)), bead)
    ]
    if not unsettled:
        report: str = _reported(rejection)
        headline: str = (
            f"{run.bead} is stopped until its worktree changes: the repository's checks still reject "
            "its code, and no specification correction is left to wait for:\n"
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
        "Wait for the specification the checks reject to be corrected",
        {"again": check_type(params.get(AGAIN_PARAM, AGAIN), str)},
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
