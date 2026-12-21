"""The Story deploy flow: the deploy pipeline's steps of one Story, from its recorded progress.

The plan is the deploy pipeline's up-front steps (``pipeline-steps.json``, ``deploy``), rebuilt
from the Story's ``run_progress`` and the completion records of its done steps
(``core/progress_run.py``). The runner runs the first step that is not done until none is left.
A step that waits for something outside the Story raises ``StepWaitError``, which hands the Story
back ``again`` with reason ``backoff``; a fix round's open pull request hands it back with reason
``pull-request`` until GitHub reports it merged or closed. Each step's code is registered in
:func:`registry`, one module per part of the deploy: ``workspace``, ``synth``, ``deploy``,
``failure`` and ``fix`` (the fix rounds) and ``closing``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from orchestrator.core import pipeline_steps, step_journal
from orchestrator.core.agents import AgentRunner
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.item_args import KEYS
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_run import JournalRunner, bring_to_code, require_handled
from orchestrator.core.models import RunContext, StepError, StepWaitError
from orchestrator.core.plan_contract import BEAD_TYPE_STORY, PIPELINE_DEPLOY
from orchestrator.core.progress_plan import Identity
from orchestrator.core.progress_run import FlowPlan, ProgressRun
from orchestrator.core.tools import Tools
from orchestrator.flows.story_deploy import closing, deploy, fix, plan, synth, workspace

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.contracts import Handback  # isort: skip

if TYPE_CHECKING:
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import ScriptHandler
    from orchestrator.core.plan_contract import StepPlan

EVIDENCE_DIR: Final = "deploy-evidence"


def registry() -> Registry:
    """Register the code of every deploy script key.

    Returns:
        A registry isolated from elaboration and the build.

    """
    code: Registry = Registry()
    handlers: dict[str, ScriptHandler] = {
        plan.KIND_MECHANISM: closing.mechanism,
        plan.KIND_WORKSPACE: workspace.workspace,
        plan.KIND_SYNTH: synth.synth,
        plan.KIND_SSM_CHECK: synth.ssm_check_step,
        plan.KIND_DEPLOY: deploy.deploy,
        plan.KIND_VERIFY: deploy.verify,
        plan.KIND_FIX: fix.fix_step,
        plan.KIND_FIX_PULL_REQUEST: fix.pull_request,
        plan.KIND_FIX_MERGE_WAIT: fix.merge_wait,
        plan.KIND_BUILT_VERSION: closing.built,
        plan.KIND_MARK_VERIFIED: closing.mark_verified,
        plan.KIND_CLOSE: closing.close,
    }
    for key, handler in handlers.items():
        code.script_step(key)(handler)
    return code


def _identity(context: RunContext) -> Identity:
    """Name the Story and its Epic, where its completion records are kept.

    Returns:
        The Story's identity.

    Raises:
        StepError: The Story's arguments name no Epic.

    """
    epic: JsonValue = context.args.get(KEYS.KEY_EPIC_ID)
    if not isinstance(epic, str) or not epic:
        raise StepError(context.stage, OTHER_CAUSE, (f"{context.bead} has no Epic ancestor",))
    return Identity(
        bead=context.bead,
        epic=epic,
        bead_type=BEAD_TYPE_STORY,
        pipeline=PIPELINE_DEPLOY,
        work_root=env.path(env.Var.WORK_ROOT),
    )


async def _run_next(context: RunContext, runner: JournalRunner) -> Handback | bool:
    """Run the plan's next step, or hand the Story back when the step cannot go on yet.

    Returns:
        ``again`` with reason ``pull-request`` while the next step waits for an open fix pull
        request, ``again`` with reason ``backoff`` for a step that waits, else whether a step ran.

    """
    held: Handback | None = await fix.waiting(context, step_journal.read_journal(runner.path))
    if held is not None:
        return held
    try:
        return await runner.run_next()
    except StepWaitError as waiting:
        return Handback(outcome="again", stage=waiting.stage, message=waiting.headline, reason="backoff")


async def run(context: RunContext) -> Handback:
    """Run one Story's deploy: the steps of its plan that are not done.

    Args:
        context: The item's run context, with the arguments of ``item_args.deploy_arguments``.

    Returns:
        ``advanced`` once every step is done; ``again`` while a step waits.

    Raises:
        TypeError: The context violates the shared contract.

    """
    if not isinstance(context, RunContext):
        message: str = "Story deploy requires RunContext"
        raise TypeError(message)
    plans: list[StepPlan] = pipeline_steps.plans(PIPELINE_DEPLOY)
    code: Registry = registry()
    identity: Identity = _identity(context)
    progress: ProgressRun = await ProgressRun.open(context.ports.beads, identity, FlowPlan(context.flow, plans))
    runner: JournalRunner = JournalRunner(
        progress.path,
        AgentRunner(context),
        Tools(context.work / EVIDENCE_DIR),
        code,
        progress=progress,
    )
    bring_to_code(progress.path, plans, code)
    require_handled(step_journal.read_journal(progress.path), code)
    while True:
        ran: Handback | bool = await _run_next(context, runner)
        if isinstance(ran, Handback):
            return ran
        if not ran:
            break
    story: JsonValue = json_object(context.args[KEYS.KEY_STORY]).get("id")
    return Handback(outcome="advanced", stage=PIPELINE_DEPLOY, message=f"{story} deployed to AWS dev and verified")
