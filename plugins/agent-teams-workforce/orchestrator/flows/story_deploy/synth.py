"""``deploy:synth`` and ``deploy:ssm-check``: what the deploy would create, and whether AWS dev holds what it reads.

``deploy:synth`` synthesizes the checkout's root CDK app through the ``Cdk`` port, after
``task install`` when the Taskfile declares it, and runs the repository's template check on the
assembly (``template_check.py``: exit 1 is a finding, any other failure a broken check). With no
root ``cdk.json`` it reads the dry run of each recorded deploy command instead, refusing a command
that publishes a package. A failure starts a fix round (:mod:`failure`).

``deploy:ssm-check`` asks AWS dev for the SSM parameters the deploy reads. While a missing one is
published by another repository whose Story is not deployed yet, the Story waits. Any other missing
parameter is the Story's own code to fix, so it fails into a fix round. It then asks for the
CloudFormation exports the assembly imports from outside itself (:mod:`export_check`); while one is
missing, the Story waits for the deploy that creates it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

import declaredtasks
from typeguard import TypeCheckError, check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.journal_steps import Completion, StepGroup, directory_artifact, value_artifact
from orchestrator.core.models import StepError, StepWaitError
from orchestrator.flows import build_delivery
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.deploy_support import PLUGIN
from orchestrator.flows.story_deploy import checkout, deploy_plan, export_check, failure, plan, ssm_check

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from atw.ports import SynthResult

    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.tools import CommandResult

CDK_APP: Final = "cdk.json"
INSTALL_TASK: Final = "install"
TEMPLATE_CHECK: Final = PLUGIN / "skills" / "polyrepo-repo" / "scripts" / "code_checks" / "template_check.py"
TEMPLATE_FINDINGS: Final = 1
"""The template check's exit status when it found something the deploy would reject."""
TEMPLATE_SECONDS: Final = 900.0


async def _install(run: StepRun, tree: Path) -> None:
    """Run ``task install`` in the checkout when its Taskfile declares it."""
    declared: frozenset[str] = await asyncio.to_thread(declaredtasks.declared_tasks, tree)
    if INSTALL_TASK in declared:
        await run.tools.command(
            ["task", INSTALL_TASK],
            stage=run.step["description"],
            cwd=tree,
            time_limit=env.seconds(env.Var.SUITE_TIMEOUT),
        )


async def _template_findings(run: StepRun, tree: Path, assembly: Path) -> str | None:
    """Run the template check on the synthesized assembly.

    Returns:
        What it printed when it found something; None when it passed.

    Raises:
        StepError: The check could not run.

    """
    checked: CommandResult = await run.tools.command(
        [sys.executable, str(TEMPLATE_CHECK), str(assembly)],
        stage=run.step["description"],
        cwd=tree,
        time_limit=TEMPLATE_SECONDS,
        check=False,
    )
    printed: str = (checked.stdout + checked.stderr).strip()
    if checked.exit == 0:
        return None
    if checked.exit == TEMPLATE_FINDINGS:
        return f"the template check found what AWS would reject:\n{printed}"
    raise StepError(run.step["description"], OTHER_CAUSE, (f"the template check exited {checked.exit}", printed))


async def _planned(run: StepRun, tree: Path, commands: tuple[str, ...]) -> Completion:
    """Read the SSM parameters the deploy commands read, refusing a command that publishes.

    Returns:
        ``commandReads`` and the SSM check; or the failure of a command that cannot run or publishes.

    """
    stage: str = run.step["description"]
    reads: set[str] = set()
    for command in commands:
        dry: CommandResult = await run.tools.command(
            ssm_check.task_argv(command, checkout.environment(), "--dry"),
            stage=stage,
            cwd=tree,
            check=False,
        )
        published: str = deploy_plan.published_by(dry.stdout)
        refused: str = f"`{command}` publishes a package ({published}); a deploy never publishes" if published else ""
        if dry.exit != 0 or refused:
            return await failure.failed_here(run, plan.STEP_SYNTH, refused or (dry.stdout + dry.stderr))
        reads.update(deploy_plan.parameters_read(dry.stdout))
    names: list[JsonValue] = [*sorted(reads)]
    return Completion(
        artifacts=(value_artifact(plan.ARTIFACT_COMMAND_READS, names),),
        add=(StepGroup((plan.step(plan.KIND_SSM_CHECK),)),),
    )


async def synth(run: StepRun) -> Completion:
    """Synthesize the checkout's CDK app and check its templates, or plan its deploy commands.

    Returns:
        The assembly, or the commands' reads, and the SSM check; or the failure and its fix round.

    """
    tree: Path = checkout.worktree(run)
    if not (tree / CDK_APP).is_file():
        return await _planned(run, tree, await checkout.commands(run, tree))
    await _install(run, tree)
    environment: str = checkout.environment()
    made: SynthResult = await run.ports.cdk.synth(tree, profile=checkout.profile(), context={"env": environment})
    if not made.ok:
        return await failure.failed_here(run, plan.STEP_SYNTH, made.output)
    found: str | None = await _template_findings(run, tree, made.assembly)
    if found is not None:
        return await failure.failed_here(run, plan.STEP_SYNTH, found)
    return Completion(
        artifacts=(directory_artifact(plan.ARTIFACT_ASSEMBLY, made.assembly),),
        add=(StepGroup((plan.step(plan.KIND_SSM_CHECK),)),),
    )


async def ssm_check_step(run: StepRun) -> Completion:
    """Check that AWS dev holds every SSM parameter the deploy reads.

    Returns:
        The parameters and ``deploy:deploy``; or, for a parameter the Story's own code must provide,
        the failure and its fix round.

    Raises:
        StepWaitError: A missing parameter is published by another repository whose Story is not
            deployed yet.
        StepError: The assembly, a dry run, AWS dev or the matrix could not be read.

    """
    tree: Path = checkout.worktree(run)
    recorded: JsonValue = latest(run, plan.ARTIFACT_ASSEMBLY) if (tree / CDK_APP).is_file() else None
    source: ssm_check.DeployReads = ssm_check.DeployReads(
        tree=tree,
        repository=build_delivery.repository_name(checkout.repository(run), run.step["description"]),
        assembly=Path(check_type(recorded, str)) if recorded is not None else None,
        commands=await checkout.commands(run, tree),
    )
    try:
        checked: ssm_check.DeployCheck = await ssm_check.deploy_check(run.ports.aws, run.ports.beads, source)
    except ssm_check.SsmCheckError as error:
        raise StepError(run.step["description"], OTHER_CAUSE, (str(error),)) from error
    if checked.wait is not None:
        raise StepWaitError(run.step["description"], f"{run.bead} {checked.wait.headline}")
    if checked.missing:
        output: str = (
            f"AWS dev holds no SSM parameter {', '.join(checked.missing)}, which the deploy reads; no other "
            "repository's Story that is not deployed yet publishes it, so the Story's own code must provide it "
            "or stop reading it"
        )
        return await failure.failed_here(run, plan.STEP_DEPLOY, output)
    if source.assembly is not None:
        await _exports_held(run, source.assembly)
    return Completion(
        artifacts=(value_artifact(plan.ARTIFACT_SSM_PARAMETERS, list(checked.read)),),
        add=(StepGroup((plan.step(plan.KIND_DEPLOY),)),),
    )


async def _exports_held(run: StepRun, assembly: Path) -> None:
    """Check that AWS dev holds every CloudFormation export the assembly imports from outside itself.

    Raises:
        StepWaitError: An imported export is missing; another repository's deploy creates it.
        StepError: The assembly or AWS dev's exports could not be read.

    """
    try:
        needed: ssm_check.Reads = export_check.imports(ssm_check.stacks_in(assembly))
        missing: list[str] = await export_check.missing_exports(run.ports.aws, needed, checkout.profile())
    except (ssm_check.SsmCheckError, OSError, ValueError, TypeCheckError) as error:
        raise StepError(run.step["description"], OTHER_CAUSE, (str(error),)) from error
    if missing:
        headline: str = f"{run.bead} waits for CloudFormation export(s) AWS dev does not hold: {', '.join(missing)}"
        raise StepWaitError(run.step["description"], headline)
