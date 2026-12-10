"""Fix a failing lint or hooks check with the lint finding fixer, while each round shrinks its findings.

When a deterministic check whose findings the lint finding fixer fixes (``build_checks.LINT_KINDS``:
``task lint`` and the commit hooks run on the Task's changed paths) fails on a passing suite, the
step that ran it (``build:green-check`` or ``build:red-check``) calls :func:`route` with the failing
check's result instead of asking the suite judge: a deterministic finding needs no judgment. The
result's ``findings`` names the complete findings file ``build_checks`` wrote (``build_findings``:
hook or check, file, line, rule, message).

:func:`route` records the findings as ``checkFindings`` (``check``, ``command``, ``evidence``,
``findings``, ``keys``) and plans the next round:

- The checker could not run (``unrunnable``: an exit status other than 0 or 1, a missing command,
  a traceback): the worktree's environment is repaired once per failure, in any dispatch
  (``build_hooks.run_repair``, recorded as ``checkRepair``), and the check runs again. When the same
  failure comes back after that repair, a ``tooling-finding`` names the check and its output, and
  the Task is held until its worktree changes: only the repository's tooling owner can correct it.
- The first failure since the Task last waited for a correction of its specification:
  ``build:lint-fix`` (:func:`fix`) hands every finding to ``lint-finding-fixer`` with the request
  the hook fixer gets (``build_hooks.fix_request``), then the check runs again.
- After a round whose fixer reported ``specConflicts``: ``build:hook-spec`` records the
  specification text for the elaboration lane (``build_hook_spec.planned`` with ``lintFixWork`` and
  ``checkFindings``), and the Task waits for it, resuming at the judgment ``phase`` names.
- After a round that left fewer distinct findings than the round before it, within
  ``build_rounds()`` rounds: when the fixer reported ``behaviorChanges``, the implementation lead
  selects the specialists that own them and their code work runs; otherwise the fixer gets another
  round. Then the check runs again.
- Otherwise the step records a ``check-rejected`` finding listing every remaining finding and the
  Task is held until its worktree changes, with no failure.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_carried, build_findings, build_hook_spec, build_hooks
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, artifact_document, build_rounds
from orchestrator.flows.build_state import new_step as _new

if TYPE_CHECKING:
    from step_journal_contract import Step, ValueArtifact

    from orchestrator.core.journal_steps import NewStep

STAGE: Final = "build:lint-fix"
WORK: Final = "lintFixWork"
"""The lint finding fixer's accepted work, whose ``specConflicts`` and ``behaviorChanges`` route the next round."""
FINDINGS: Final = "checkFindings"
"""The value artifact a failing lint or hooks check is recorded as: check, command, evidence, findings, keys."""
REPAIR: Final = "checkRepair"
"""What the step ran to repair the environment of a check that could not run, and for which failure."""
TAIL_LINES: Final = 40


def _file_findings(failed: dict[str, JsonValue]) -> tuple[build_findings.Finding, ...]:
    """Read the findings file a failing check's result names.

    Returns:
        Its findings.

    """
    document: dict[str, JsonValue] = json_object(
        json.loads(Path(check_type(failed["findings"], str)).read_text(encoding="utf-8")),
    )
    return tuple(
        build_findings.Finding(
            check_type(entry["source"], str),
            check_type(entry["file"], str | None),
            check_type(entry["line"], int | None),
            check_type(entry["rule"], str | None),
            check_type(entry["message"], str),
        )
        for entry in (json_object(item) for item in check_type(document["findings"], list[JsonValue]))
    )


def _rounds(run: StepRun, check: str) -> list[dict[str, JsonValue]]:
    """List this check's correction rounds since the Task last waited for a correction of its specification.

    Returns:
        The ``checkFindings`` of each done step that recorded this check's findings and planned a
        step that is done, oldest first.

    """
    steps: list[Step] = build_hooks.since_specification(run)
    done: set[str] = {step["id"] for step in steps}
    return [
        json_object(artifact["value"])
        for step in steps
        if not done.isdisjoint(step_journal.planned_by(step))
        for artifact in step["artifacts"]
        if artifact["kind"] == "value"
        and artifact["name"] == FINDINGS
        and json_object(artifact["value"]).get("check") == check
    ]


def _reported(run: StepRun, field: str) -> bool:
    """Tell whether the latest accepted lint fix reported entries in the named field.

    Returns:
        True when ``lintFixWork`` names one or more.

    """
    if latest(run, WORK) is None:
        return False
    return bool(check_type(artifact_document(run, WORK).get(field, []), list[JsonValue]))


def _repair(run: StepRun, failed: dict[str, JsonValue], again: NewStep) -> Completion:
    """Repair the environment of a check that could not run, once per failure, then run it again.

    Returns:
        The recorded repair and the check again. When the same failure was repaired before, in any
        dispatch, a ``tooling-finding`` names the check and its output, and ``TaskHeldError``
        propagates from ``build_hooks.held``.

    """
    check: str = check_type(failed["check"], str)
    tail: str = "\n".join(check_type(failed["tail"], str).splitlines()[-TAIL_LINES:])
    digest: str = hashlib.sha256(json.dumps([check, failed["command"], tail]).encode()).hexdigest()
    evidence: str = check_type(failed["evidence"], str)
    if build_hooks.repaired_before(run, REPAIR, digest):
        build_carried.record_tooling(
            run,
            f"check {check}",
            f"cannot run after its environment was repaired: {tail}",
            (evidence,),
        )
        headline: str = (
            f"{run.bead} is stopped until its worktree changes: the repository's {check} check `{failed['command']}` "
            f"still cannot run after its environment was repaired, which the repository's tooling owner must "
            f"correct:\n{tail}"
        )
        build_hooks.held(run, StepError(str(run.step["script"]), OTHER_CAUSE, (headline, evidence)), headline)
    repaired: dict[str, JsonValue] = {
        "digest": digest,
        "check": check,
        "command": failed["command"],
        "evidence": evidence,
        "commands": build_hooks.run_repair(run, hooks=check == "hooks"),
    }
    return Completion(artifacts=(value_artifact(REPAIR, repaired),), add=(StepGroup((again,)),))


def _selection(run: StepRun, again: NewStep) -> Completion:
    """Have the implementation lead select the specialists whose code work fixes what the fixer cannot.

    Returns:
        The lead's selection and its code work, then the check again.

    """
    findings: JsonValue = artifact_document(run, WORK).get(build_hooks.BEHAVIOR, [])
    selected: Completion = reasoned(
        run,
        build_hooks.SELECTOR,
        OutputContract(CONTRACTS / "build-selection.schema.json", build_hooks.SELECTION),
        "The whole suite passes, but a deterministic lint check fails and the lint finding fixer reported findings "
        f"whose only fix changes tested behavior or a public contract ({build_hooks.BEHAVIOR} of the accepted "
        f"{WORK}: {json.dumps(findings)}). Select the implementation specialists that own their correction, in "
        "build order: the specialist of the code each finding names (for a CDK construct, cdk-stack-author or the "
        "CDK specialist of that construct). It is never a carried tooling finding",
        followups=(_new(build_hooks.PLAN_CODE, "Correct the lint findings that change behavior or a contract"),),
    )
    return Completion(artifacts=selected.artifacts, add=(*selected.add, StepGroup((again,))))


def _held(run: StepRun, failed: dict[str, JsonValue], findings: tuple[build_findings.Finding, ...]) -> None:
    """Hold the Task whose check findings no round reduces any more, listing every remaining finding.

    ``TaskHeldError`` always propagates from ``build_hooks.hold``.

    """
    headline: str = (
        f"{run.bead} is stopped until its worktree changes: the repository's {failed['check']} check "
        f"`{failed['command']}` still fails and its correction rounds no longer reduce its findings:\n"
        f"{build_findings.listing(findings)}"
    )
    cause: StepError = StepError(str(run.step["script"]), OTHER_CAUSE, (headline, check_type(failed["findings"], str)))
    build_hooks.hold(run, "check-rejected", cause, headline)


def route(run: StepRun, failed: dict[str, JsonValue], check_again: str, phase: str) -> Completion:
    """Plan the next round for a failing lint or hooks check, as the module's docstring states.

    Args:
        run: The step that ran the check (``build:green-check`` or ``build:red-check``).
        failed: The failing check's suite-shaped result from ``build_checks.run_checks``: ``check`` in
            ``build_checks.LINT_KINDS``, ``command``, ``tail``, ``evidence``, ``findings`` (the findings
            file) and ``unrunnable``.
        check_again: The step that runs the suite and checks again after the round (for example
            ``build:green-check``).
        phase: The judgment a specification correction resumes at (``build:green-reviewed`` or
            ``build:suite-reviewed``).

    Returns:
        The recorded ``checkFindings`` and the round's steps, then ``check_again``. A Task whose
        findings no round reduces is held (``TaskHeldError`` propagates).

    """
    again: NewStep = _new(check_again, "Run the whole suite and checks after the lint findings are fixed")
    if failed.get("unrunnable") is True:
        return _repair(run, failed, again)
    check: str = check_type(failed["check"], str)
    findings: tuple[build_findings.Finding, ...] = _file_findings(failed)
    keys: list[str] = build_findings.keys(findings)
    recorded: dict[str, JsonValue] = {
        "check": check,
        "command": failed["command"],
        "evidence": failed["evidence"],
        "findings": failed["findings"],
        "keys": [*keys],
    }
    artifacts: tuple[ValueArtifact, ...] = (value_artifact(FINDINGS, recorded),)
    rounds: list[dict[str, JsonValue]] = _rounds(run, check)
    fix_step: NewStep = _new(STAGE, f"Fix the findings of the {check} check")
    if not rounds:
        return Completion(artifacts=artifacts, add=(StepGroup((fix_step, again)),))
    if _reported(run, build_hooks.CONFLICTS):
        spec: NewStep = build_hook_spec.planned(
            WORK,
            FINDINGS,
            "Record the specification the lint check rejects",
            phase,
        )
        return Completion(artifacts=artifacts, add=(StepGroup((spec,)),))
    previous: list[str] = check_type(rounds[-1].get("keys", []), list[str])
    if len(rounds) >= build_rounds() or not build_findings.shrank(previous, keys):
        _held(run, failed, findings)
    if _reported(run, build_hooks.BEHAVIOR):
        selected: Completion = _selection(run, again)
        return Completion(artifacts=(*artifacts, *selected.artifacts), add=selected.add)
    return Completion(artifacts=artifacts, add=(StepGroup((fix_step, again)),))


def fix(run: StepRun) -> Completion:
    """Start the lint finding fixer on every finding of the latest failing lint or hooks check.

    Returns:
        The fixer's session, whose accepted work is ``lintFixWork``.

    """
    recorded: dict[str, JsonValue] = json_object(latest(run, FINDINGS))
    source: str = (
        f"The whole suite passes, but the repository's deterministic {recorded['check']} check "
        f"`{recorded['command']}` fails"
    )
    return reasoned(
        run,
        build_hooks.FIXER,
        OutputContract(CONTRACTS / "build-implementation.schema.json", WORK),
        build_hooks.fix_request(
            Path(check_type(recorded["findings"], str)),
            source,
            check_type(recorded["evidence"], str),
        ),
    )


HANDLERS: Final = {STAGE: fix}
"""The build script keys this module handles."""
