"""``deploy:deploy`` and ``deploy:verify``: deploy the checkout to AWS dev and prove the deploy worked.

``deploy:deploy`` deploys every stack of the root CDK app through the ``Cdk`` port, each tagged
``DeployedCommit`` with the develop commit it holds, or runs the recorded deploy commands with
``ENV=<environment>`` when there is no root ``cdk.json``. ``deploy:verify`` waits until no stack of
the assembly is in progress, counts the deploy only when every stack is created or updated, then
runs the repository's deployment validation tests (``task test:deployment``) when its Taskfile
declares them. A failure records each resource CloudFormation failed in the stack's latest operation
and starts a fix round (:mod:`failure`).
"""

from __future__ import annotations

import asyncio
import itertools
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import declaredtasks
from story_deploy_args import VERIFIED_STATUSES
from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, value_artifact
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.story_deploy import checkout, failure, plan, ssm_check
from orchestrator.flows.story_deploy.synth import CDK_APP

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.adapters.cdk import DEPLOY_SECONDS  # isort: skip

if TYPE_CHECKING:
    from atw.ports import Aws, DeployResult, StackEvent, StackState

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.tools import CommandResult

DEPLOYED_COMMIT_TAG: Final = "DeployedCommit"
IN_PROGRESS: Final = "_IN_PROGRESS"
FAILED: Final = "_FAILED"
STACK_TYPE: Final = "AWS::CloudFormation::Stack"
CANCELLED_REASON: Final = "Resource creation cancelled"
"""The reason CloudFormation gives every resource it stopped because another one failed."""
SETTLE_SECONDS: Final = 1800.0
FIRST_POLL: Final = 5.0
LAST_POLL: Final = 60.0
AWS_PROFILE_VARIABLE: Final = "AWS_PROFILE"


def _with_profile(argv: list[str]) -> list[str]:
    """Run a task command under the deploy's AWS profile.

    Returns:
        The command, started by ``env AWS_PROFILE=<profile>``.

    """
    return ["env", f"{AWS_PROFILE_VARIABLE}={checkout.profile()}", *argv]


async def _commands(run: StepRun, tree: Path, commands: tuple[str, ...]) -> tuple[int, str]:
    """Run the recorded deploy commands in order, stopping at the first that fails.

    Returns:
        The exit status of the last command run, and what the commands printed.

    """
    printed: list[str] = []
    for command in commands:
        ran: CommandResult = await run.tools.command(
            _with_profile(ssm_check.task_argv(command, checkout.environment())),
            stage=run.step["description"],
            cwd=tree,
            time_limit=DEPLOY_SECONDS,
            check=False,
        )
        printed.append(ran.stdout + ran.stderr)
        if ran.exit != 0:
            return ran.exit, "\n".join(printed)
    return 0, "\n".join(printed)


async def deploy(run: StepRun) -> Completion:
    """Deploy the checkout to AWS dev.

    Returns:
        ``deployOutput`` and ``deploy:verify``, whatever the deploy's exit status.

    """
    tree: Path = checkout.worktree(run)
    if (tree / CDK_APP).is_file():
        tags: dict[str, str] = {DEPLOYED_COMMIT_TAG: await checkout.head(run, tree)}
        done: DeployResult = await run.ports.cdk.deploy(
            tree,
            (),
            profile=checkout.profile(),
            tags=tags,
            context={"env": checkout.environment()},
        )
        exit_code, output = done.exit_code, done.output
    else:
        exit_code, output = await _commands(run, tree, await checkout.commands(run, tree))
    recorded: dict[str, JsonValue] = {plan.DEPLOY_EXIT_CODE: exit_code, plan.DEPLOY_TAIL: failure.tail(output)}
    return Completion(
        artifacts=(value_artifact(plan.ARTIFACT_DEPLOY_OUTPUT, recorded),),
        add=(StepGroup((plan.step(plan.KIND_VERIFY),)),),
    )


async def _settled(aws: Aws, stack: ssm_check.Stack) -> StackState | None:
    """Wait until a stack is not in progress, polling with a growing delay.

    Returns:
        Its last state; None when it does not exist.

    """
    deadline: float = time.monotonic() + SETTLE_SECONDS
    delay: float = FIRST_POLL
    state: StackState | None = await aws.stack_state(stack.name, profile=checkout.profile(), region=stack.region)
    while state is not None and state.status.endswith(IN_PROGRESS) and time.monotonic() < deadline:
        await asyncio.sleep(delay)
        delay = min(delay * 2, LAST_POLL)
        state = await aws.stack_state(stack.name, profile=checkout.profile(), region=stack.region)
    return state


def _operation_start(stack: str, event: StackEvent) -> bool:
    """Tell whether an event starts an operation of the stack itself.

    Returns:
        True for the stack's own ``*_IN_PROGRESS`` event that has no reason other than a user's.

    """
    return event.logical_id == stack and event.resource_type == STACK_TYPE and event.status.endswith(IN_PROGRESS)


async def _resource_failures(aws: Aws, stack: ssm_check.Stack) -> list[JsonValue]:
    """Read the resources the stack's latest operation failed, without those it only cancelled.

    Returns:
        One ``ResourceFailure`` per failed resource, newest first.

    """
    events: list[StackEvent] = await aws.stack_events(stack.name, profile=checkout.profile(), region=stack.region)
    latest_operation = itertools.takewhile(lambda event: not _operation_start(stack.name, event), events)
    return [
        {
            "stack": stack.name,
            "logicalId": event.logical_id,
            "type": event.resource_type,
            "status": event.status,
            "reason": event.reason,
        }
        for event in latest_operation
        if event.status.endswith(FAILED) and CANCELLED_REASON not in event.reason
    ]


async def _stack_states(run: StepRun, tree: Path) -> list[tuple[ssm_check.Stack, StackState | None]]:
    """Read the settled state of every stack of the recorded assembly.

    Returns:
        Each stack with its state; none without a root CDK app.

    """
    if not (tree / CDK_APP).is_file():
        return []
    assembly: Path = Path(check_type(latest(run, plan.ARTIFACT_ASSEMBLY), str))
    stacks: list[ssm_check.Stack] = ssm_check.stacks_in(assembly)
    states: list[StackState | None] = list(await asyncio.gather(*(_settled(run.ports.aws, stack) for stack in stacks)))
    return list(zip(stacks, states, strict=True))


async def _deployed_tests(run: StepRun, tree: Path) -> CommandResult | None:
    """Run the repository's deployment validation tests against AWS dev when its Taskfile declares them.

    Returns:
        Their result; None when the Taskfile declares none.

    """
    declared: frozenset[str] = await asyncio.to_thread(declaredtasks.declared_tasks, tree)
    if declaredtasks.DEPLOYMENT_TESTS not in declared:
        return None
    argv: list[str] = ["task", declaredtasks.DEPLOYMENT_TESTS, f"{ssm_check.TASK_ENV}{checkout.environment()}"]
    return await run.tools.command(
        _with_profile(argv),
        stage=run.step["description"],
        cwd=tree,
        time_limit=env.seconds(env.Var.SUITE_TIMEOUT),
        check=False,
    )


async def verify(run: StepRun) -> Completion:
    """Prove the deploy: every stack created or updated, and the deployment validation tests passed.

    Returns:
        The stacks' states; or the failure and its fix round.

    """
    tree: Path = checkout.worktree(run)
    deployed: dict[str, JsonValue] = json_object(latest(run, plan.ARTIFACT_DEPLOY_OUTPUT))
    settled: list[tuple[ssm_check.Stack, StackState | None]] = await _stack_states(run, tree)
    stacks: list[JsonValue] = [
        {"name": stack.name, "status": state.status if state else "MISSING", "reason": state.reason if state else ""}
        for stack, state in settled
    ]
    unverified: list[ssm_check.Stack] = [
        stack for stack, state in settled if state is None or state.status not in VERIFIED_STATUSES
    ]
    if deployed.get(plan.DEPLOY_EXIT_CODE) != 0 or unverified:
        failures: list[JsonValue] = [
            row for stack in unverified for row in await _resource_failures(run.ports.aws, stack)
        ]
        output: str = str(deployed.get(plan.DEPLOY_TAIL) or "")
        step: str = plan.STEP_DEPLOY if deployed.get(plan.DEPLOY_EXIT_CODE) != 0 else plan.STEP_VERIFY
        return await failure.failed_here(run, step, output, stacks=stacks, resourceFailures=failures)
    tested: CommandResult | None = await _deployed_tests(run, tree)
    if tested is not None and tested.exit != 0:
        return await failure.failed_here(run, plan.STEP_DEPLOYED_TESTS, tested.stdout + tested.stderr, stacks=stacks)
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_STACKS, stacks),))
