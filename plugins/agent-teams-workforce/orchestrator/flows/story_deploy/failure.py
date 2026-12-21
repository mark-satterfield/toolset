"""A failed synth, deploy, verification or deployed test: the next fix round, or the attempt's end.

The failure is recorded as ``deployFailure`` with the develop commit it failed on (``failedHead``),
and fix round ``deploy:fix-<n>`` follows the failing step, then a ``deploy:synth`` that starts the
deploy again from develop. Past the attempt's fix limits (``plan.exhausted``) a ``deploy-stopped``
finding is recorded on the Story and the attempt fails; its next attempt has the whole allowance.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import build_hooks
from orchestrator.flows.story_deploy import checkout, plan

if TYPE_CHECKING:
    from collections.abc import Mapping

    from orchestrator.core.journal_steps import NewStep, StepRun
    from orchestrator.core.plan_contract import Step

DEPLOY_STOPPED: Final = "deploy-stopped"
OUTPUT_HELD: Final = 6000
"""How many characters of a failed step's output the fixer is given: its end, where the error is."""


def done_fixes(run: StepRun) -> list[Step]:
    """List the done ``deploy:fix`` steps of the Story, oldest first.

    Returns:
        The steps.

    """
    return [
        step
        for step in step_journal.steps_in_order(run.journal())
        if step.get("script") == plan.KIND_FIX and step["status"] == "done"
    ]


def _record(step: Step) -> dict[str, JsonValue]:
    """Read the ``fix`` record of a done fix step.

    Returns:
        The record; empty when the step recorded none.

    """
    found: list[JsonValue] = [
        artifact["value"]
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == plan.ARTIFACT_FIX
    ]
    return json_object(found[-1]) if found and isinstance(found[-1], dict) else {}


def rounds(run: StepRun) -> int:
    """Count the fix rounds the Story's plan holds, done or not.

    Returns:
        The count, so the next round's number is one more.

    """
    return sum(
        step["description"].startswith(plan.FIX_ROUND_PREFIX) and "script" not in step
        for step in step_journal.steps_in_order(run.journal())
    )


def tail(output: str) -> str:
    """Keep the end of a failed step's output.

    Returns:
        At most ``OUTPUT_HELD`` characters.

    """
    return output[-OUTPUT_HELD:]


async def failed(run: StepRun, failure: Mapping[str, JsonValue], head: str) -> Completion:
    """Record a deploy failure and plan its fix round, or end the attempt past the fix limits.

    Args:
        run: The step that failed.
        failure: The ``DeployFailure`` (``story-deploy-args.schema.json``) without ``earlierFixes``.
        head: The develop commit the checkout held.

    Returns:
        The failure, its commit, the fix round and the synth after it.

    """
    done: list[Step] = done_fixes(run)
    signature: str = plan.failure_signature(failure)
    attempt: list[dict[str, JsonValue]] = [
        _record(step) for step in done if step.get("finished", "") >= run.context.started
    ]
    spent: str | None = plan.exhausted(signature, attempt)
    if spent is not None:
        headline: str = f"{run.bead}: the deploy failed at {failure.get('step')} and {spent}"
        evidence: str = plan.first_error(str(failure.get("output")))
        cause: StepError = StepError(run.step["description"], OTHER_CAUSE, (evidence,))
        await build_hooks.fail_with_finding(run, DEPLOY_STOPPED, cause, headline)
    records: list[dict[str, JsonValue]] = [_record(step) for step in done]
    told: list[str] = plan.earlier_fixes(records) + [
        plan.identical(record) for record in attempt if record.get(plan.FIX_SIGNATURE) == signature
    ]
    full: dict[str, JsonValue] = {**failure, "earlierFixes": list(told)}
    fix_round: NewStep = plan.fix_round(rounds(run) + 1, full)
    return Completion(
        artifacts=(value_artifact(plan.ARTIFACT_FAILURE, full), value_artifact(plan.ARTIFACT_FAILED_HEAD, head)),
        add=(StepGroup((fix_round, plan.step(plan.KIND_SYNTH))),),
    )


async def failed_here(run: StepRun, step: str, output: str, **found: JsonValue) -> Completion:
    """Record the failure of one deploy step on the current checkout.

    Args:
        run: The step that failed.
        step: The failure step (``plan.STEP_SYNTH`` and the others).
        output: What the step printed.
        found: ``stacks`` and ``resourceFailures``, where the step read them.

    Returns:
        What :func:`failed` returns.

    """
    head: str = await checkout.head(run, checkout.worktree(run))
    return await failed(run, {"step": step, "output": tail(output), **found}, head)
