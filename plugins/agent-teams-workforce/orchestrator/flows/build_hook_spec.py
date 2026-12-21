"""Have the implementers make the code pass a check the specification text conflicts with.

A step whose producer reported in ``specConflicts`` that the approved specification requires code a
lint, format, type, synth or hook finding rejects plans ``build:hook-spec`` with :func:`planned`,
naming the accepted work that reports the conflicts (``work``: ``hookFixWork`` after a hook fix,
``lintFixWork`` after a check fix, ``codeWork`` or ``refactorWork`` after the implementers or the
refactoring) and the value artifact whose command evidence reports the findings (``authority``:
``commitHookRejection``, ``checkFindings``, or a ``greenRun`` or ``redRun`` whose deterministic check
failed). ``build_hooks.correction`` plans it with ``hookFixWork`` and ``commitHookRejection``.

The build trusts the specification and builds what works: the check wins, and no rule is
suppressed or reconfigured. This step has the implementation lead select the specialists who change
the code so that it passes the check, departing from the specification text where they must, and
report each departure; the Story's deploy records what was built in the architecture. The same
conflicts are handed over once: when the checks still report them after that, the attempt fails as for
any rejection (``build_hooks.fail_with_finding``). A conflict whose finding the command evidence no longer
reports is left out; with none left, the step plans nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, ScriptHandler, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_findings, build_hooks
from orchestrator.flows.build_sessions import OutputContract, accepted_steps, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, artifact_document, artifact_file, new_step

if TYPE_CHECKING:
    from orchestrator.core.journal_steps import NewStep

WORK_PARAM: Final = "work"
AUTHORITY_PARAM: Final = "authority"
HANDED: Final = "specConflictsHanded"
"""The sorted findings of the conflicts this step handed to the implementers."""


def planned(
    work: str,
    authority: str,
    description: str = "Make the code pass the checks the specification conflicts with",
) -> NewStep:
    """Plan the step that hands the specification conflicts a check or the hooks report to the implementers.

    Args:
        work: The accepted work whose ``specConflicts`` name the findings (``hookFixWork``,
            ``lintFixWork``, ``codeWork`` or ``refactorWork``).
        authority: The value artifact whose ``evidence`` (a command evidence file) reports the findings
            (``commitHookRejection``, ``checkFindings``, ``greenRun`` or ``redRun``).
        description: The step's description.

    Returns:
        The ``build:hook-spec`` step.

    """
    params: dict[str, JsonValue] = {WORK_PARAM: work, AUTHORITY_PARAM: authority}
    return new_step(build_hooks.SPEC_STAGE, description, params)


def _reported(rejection: dict[str, JsonValue]) -> str:
    """Read the complete output that reported the findings.

    Returns:
        The command evidence's output; the recorded trimmed output or tail when the evidence is gone.

    """
    try:
        return build_findings.output_of(Path(check_type(rejection["evidence"], str)))
    except OSError, ValueError, TypeError:
        return check_type(rejection.get("output", rejection.get("tail", "")), str)


def _handed_before(run: StepRun, findings: list[str]) -> bool:
    """Tell whether an earlier step already handed the same conflicts to the implementers.

    Returns:
        True when an accepted step recorded the same findings under ``specConflictsHanded``.

    """
    return any(
        artifact["kind"] == "value" and artifact["name"] == HANDED and artifact["value"] == findings
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
    )


async def record(run: StepRun) -> Completion:
    """Hand the conflicts the checks still report to the implementers, once.

    Args:
        run: The ``build:hook-spec`` step; its ``work`` and ``authority`` parameters name the accepted
            work and the findings' artifact (:func:`planned`), ``hookFixWork`` and
            ``commitHookRejection`` when it names none.

    Returns:
        The implementation lead's selection and its code work; nothing when no conflict is still reported.

    """
    params: dict[str, JsonValue] = dict(run.params())
    work_name: str = check_type(params.get(WORK_PARAM, build_hooks.FIX_WORK), str)
    rejection: dict[str, JsonValue] = json_object(
        latest(run, check_type(params.get(AUTHORITY_PARAM, build_hooks.HOOK_REJECTION), str)),
    )
    work: Path = artifact_file(run, work_name)
    report: str = _reported(rejection)
    conflicts: list[dict[str, JsonValue]] = [
        conflict
        for item in check_type(artifact_document(run, work_name).get(build_hooks.CONFLICTS, []), list[JsonValue])
        if check_type((conflict := json_object(item))["finding"], str) in report
    ]
    if not conflicts:
        return Completion()
    findings: list[str] = sorted({check_type(conflict["finding"], str) for conflict in conflicts})
    if _handed_before(run, findings):
        headline: str = (
            f"{run.bead} cannot go on: the repository's checks still reject its code "
            "after the implementers were asked to depart from the specification:\n"
            f"{chr(10).join(report.splitlines()[: build_hooks.HEADLINE_REPORT_LINES])}"
        )
        await build_hooks.fail_with_finding(
            run,
            "commit-hook-rejected",
            StepError(build_hooks.SPEC_STAGE, OTHER_CAUSE, (headline, str(work))),
            headline,
        )
    selected: Completion = reasoned(
        run,
        build_hooks.SELECTOR,
        OutputContract(CONTRACTS / "build-selection.schema.json", build_hooks.SELECTION),
        "The repository's checks reject code that the Task's approved specification text requires, and no rule may "
        f"be suppressed or reconfigured. The conflicts ({build_hooks.CONFLICTS} of the accepted {work_name}, {work}): "
        f"{json.dumps(conflicts)}. The checks win: name the implementation specialists, in build order, who "
        "change the code so that it passes them, departing from that specification text where they must, and that "
        "state each departure in their report. Never report these conflicts again as specConflicts",
        followups=(new_step(build_hooks.PLAN_CODE, "Make the code pass the checks, departing from the specification"),),
    )
    handed: list[JsonValue] = [*findings]
    return Completion(artifacts=(value_artifact(HANDED, handed), *selected.artifacts), add=selected.add)


HANDLERS: Final[dict[str, ScriptHandler]] = {build_hooks.SPEC_STAGE: record}
"""The build script keys this module handles."""
