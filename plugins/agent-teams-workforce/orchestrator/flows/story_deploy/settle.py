"""Stack recovery for a deploy, and settling a fix round's ``deploy:fix`` with no agent where the cause is known.

``deploy:deploy`` recovers the assembly's stacks before it deploys (:func:`recover`). A
``deploy:fix`` that has not started its fixer yet is settled without an agent (:func:`without_agent`)
when:

- develop moved past the commit the deploy failed on: develop is checked out fresh (``changed``);
- the failed output names an SSM parameter or CloudFormation export missing upstream: the SSM check
  after the round waits for it (``upstream``);
- stack recovery deleted a stack or cleared an orphan (``recovered``), or a stack stands differently
  in AWS dev than when the deploy failed (``stale``).

The synth after the round deploys again. A settled fix counts against the attempt's fix limits like
any other. What recovery refused because the recovery itself lacks an entry fails the attempt with a
``deploy-stopped`` finding; what it refused because of the repository's design goes to the fixer with
the design problem added to the failure.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import TypeCheckError, check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, directory_artifact, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_hooks
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.story_deploy import checkout, failure, plan, ssm_check, stack_recovery
from orchestrator.flows.story_deploy.synth import CDK_APP

if TYPE_CHECKING:
    from collections.abc import Mapping

    from atw.ports import StackState

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.plan_contract import Artifact

FIX_CHANGED: Final = "changed"
FIX_UPSTREAM: Final = "upstream"
FIX_RECOVERED: Final = "recovered"
FIX_STALE: Final = "stale"
_UPSTREAM_SSM: Final = re.compile(r"Unable to fetch parameters \[(?P<names>[^\]]+)\]")
_UPSTREAM_EXPORT: Final = re.compile(r"No export named (?P<name>\S+?) found")


def cleared(run: StepRun) -> frozenset[str]:
    """Read the names of the orphans and released resources the Story's deploy cleared before.

    Returns:
        The names.

    """
    held: JsonValue = latest(run, plan.ARTIFACT_CLEARED)
    return frozenset(name for name in held if isinstance(name, str)) if isinstance(held, list) else frozenset()


def _stacks(run: StepRun) -> list[ssm_check.Stack]:
    """Read the stacks of the newest synthesized assembly.

    Returns:
        The stacks; none when no synth recorded an assembly.

    Raises:
        StepError: The assembly cannot be read.

    """
    assembly: JsonValue = latest(run, plan.ARTIFACT_ASSEMBLY)
    if not isinstance(assembly, str):
        return []
    try:
        return ssm_check.stacks_in(Path(assembly))
    except (OSError, ValueError, TypeCheckError) as error:
        raise StepError(run.step["description"], OTHER_CAUSE, (f"{assembly} could not be read: {error}",)) from error


async def recover(run: StepRun) -> tuple[stack_recovery.Outcome, tuple[Artifact, ...]]:
    """Clear the assembly's stacks that CloudFormation must clear before it deploys them again.

    Returns:
        What recovery did and refused, and the updated ``clearedOrphans`` when it cleared a resource.

    Raises:
        StepError: A template cannot be read, the profile reaches another account, or AWS refused a call.

    """
    before: frozenset[str] = cleared(run)
    try:
        outcome: stack_recovery.Outcome = await stack_recovery.recover(
            run.ports.aws,
            checkout.profile(),
            _stacks(run),
            before,
        )
    except stack_recovery.RecoveryError as error:
        raise StepError(run.step["description"], OTHER_CAUSE, (str(error),)) from error
    if not outcome.deleted_resources:
        return outcome, ()
    names: list[JsonValue] = [*sorted(before | set(outcome.deleted_resources))]
    return outcome, (value_artifact(plan.ARTIFACT_CLEARED, names),)


def upstream_missing(output: str) -> list[str]:
    """Name the SSM parameters and CloudFormation exports a failed deploy found missing upstream.

    Returns:
        The names its output reports as missing, sorted.

    """
    names: set[str] = {name.strip() for found in _UPSTREAM_SSM.finditer(output) for name in found["names"].split(",")}
    names |= {found["name"] for found in _UPSTREAM_EXPORT.finditer(output)}
    return sorted(name for name in names if name)


async def _develop_moved(run: StepRun) -> Path | None:
    """Check out develop fresh when it moved past the commit the deploy failed on.

    Returns:
        The fresh checkout; None when develop did not move or no commit was recorded.

    """
    failed_head: JsonValue = latest(run, plan.ARTIFACT_FAILED_HEAD)
    if not isinstance(failed_head, str):
        return None
    repo: Path = checkout.repository(run)
    stage: str = run.step["description"]
    await run.tools.git(repo, ["fetch", "origin"], stage=stage)
    develop: str = (await run.tools.git(repo, ["rev-parse", checkout.ORIGIN_DEVELOP], stage=stage)).stdout.strip()
    if develop == failed_head:
        return None
    return await checkout.fresh_checkout(run)


async def _stale(run: StepRun, failed: Mapping[str, JsonValue]) -> bool:
    """Tell whether a stack stands differently in AWS dev now than when the deploy failed.

    Returns:
        True when a recorded stack's current status differs from the status the failure recorded.

    """
    rows: list[JsonValue] = check_type(failed.get("stacks") or [], list[JsonValue])
    recorded: dict[str, str] = {
        str(row.get("name")): str(row.get("status")) for row in rows if isinstance(row, dict) and row.get("name")
    }
    stacks: list[ssm_check.Stack] = [stack for stack in _stacks(run) if stack.name in recorded]
    states: list[StackState | None] = [
        await run.ports.aws.stack_state(stack.name, profile=checkout.profile(), region=stack.region) for stack in stacks
    ]
    current: dict[str, str] = {
        stack.name: state.status if state else "MISSING" for stack, state in zip(stacks, states, strict=True)
    }
    return any(current[name] != recorded[name] for name in current)


def _recovered_in_vain(run: StepRun) -> bool:
    """Tell whether the Story's newest fix only deleted stacks, so the same deploy ran again and failed.

    Returns:
        True when it did; False when it cleared an orphan, was any other fix, or there was none.

    """
    fixed: JsonValue = latest(run, plan.ARTIFACT_FIX)
    return (
        isinstance(fixed, dict)
        and fixed.get(plan.FIX_CAUSE) == FIX_RECOVERED
        and not fixed.get(plan.FIX_DELETED_ORPHANS)
    )


def _settled(
    failed: Mapping[str, JsonValue],
    summary: Mapping[str, JsonValue],
    artifacts: tuple[Artifact, ...] = (),
) -> Completion:
    """Complete a fix step no agent worked on; the synth after the round deploys again.

    Returns:
        The ``fix`` record, signed with the failure it settled, and the step's other records.

    """
    record: dict[str, JsonValue] = {**summary, plan.FIX_SIGNATURE: plan.failure_signature(failed)}
    return Completion(artifacts=(*artifacts, value_artifact(plan.ARTIFACT_FIX, record)))


async def _refused(
    run: StepRun,
    failed: Mapping[str, JsonValue],
    refused: list[stack_recovery.Refusal],
) -> dict[str, JsonValue]:
    """Hand what stack recovery refused to whoever can remove it.

    Returns:
        The failure, its output followed by what the repository's design must change.

    """
    gaps: list[stack_recovery.Refusal] = [found for found in refused if found.kind in stack_recovery.PIPELINE_GAPS]
    if gaps:
        named: str = "; ".join(refusal.text() for refusal in gaps)
        types: str = ", ".join(sorted({refusal.resource_type for refusal in gaps}))
        evidence: str = f"{named}; stack_recovery.NAME_PROPERTIES has no entry that clears {types} by its name"
        headline: str = f"{run.bead}: AWS dev holds what blocks the deploy, and the stack recovery cannot clear it"
        await build_hooks.fail_with_finding(
            run,
            failure.DEPLOY_STOPPED,
            StepError(run.step["description"], OTHER_CAUSE, (evidence,)),
            headline,
        )
    repository: str = checkout.repository(run).name
    statements: list[str] = [refusal.design_problem(repository) for refusal in refused]
    return {**failed, "output": "\n".join([str(failed.get("output") or ""), *statements]).strip()}


async def _by_change(run: StepRun, failed: Mapping[str, JsonValue]) -> Completion | None:
    """Settle a failure a newer develop answers, or whose cause is missing upstream.

    Returns:
        The completed fix step; None when neither applies.

    """
    fresh: Path | None = await _develop_moved(run)
    if fresh is not None:
        return _settled(failed, {plan.FIX_CAUSE: FIX_CHANGED}, (directory_artifact(plan.ARTIFACT_WORKTREE, fresh),))
    upstream: list[str] = upstream_missing(str(failed.get("output") or ""))
    if upstream:
        return _settled(failed, {plan.FIX_CAUSE: FIX_UPSTREAM, "missing": [*upstream]})
    return None


async def without_agent(run: StepRun) -> Completion | dict[str, JsonValue]:
    """Settle the fix round's failure without an agent where a deterministic cause shows.

    Returns:
        The completed fix step; or the failure the fixer works from.

    """
    failed: dict[str, JsonValue] = json_object(run.params()[plan.PARAM_FAILURE])
    if run.step["steps"]:
        return failed
    changed: Completion | None = await _by_change(run, failed)
    if changed is not None:
        return changed
    no_stack: bool = failed.get("step") == plan.STEP_SYNTH or not (checkout.worktree(run) / CDK_APP).is_file()
    if no_stack or _recovered_in_vain(run):
        return failed
    outcome, artifacts = await recover(run)
    if outcome.refused:
        return await _refused(run, failed, outcome.refused)
    if not outcome.changed and not await _stale(run, failed):
        return failed
    summary: dict[str, JsonValue] = {
        plan.FIX_CAUSE: FIX_RECOVERED if outcome.changed else FIX_STALE,
        plan.FIX_DELETED_STACKS: [*outcome.deleted_stacks],
        plan.FIX_DELETED_ORPHANS: [*outcome.deleted_resources],
    }
    return _settled(failed, summary, artifacts)
