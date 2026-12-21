"""``deploy:workspace``: wait for the Story's Tasks to land, then check out develop fresh.

Every Task of the Story has landed once its status is ``built``, ``deployed`` or ``closed``. A
repository that deploys continues with ``deploy:synth``; one that must deploy and has no ``deploy``
task (``no-deploy-task``) starts a fix round, whose fixer adds the task; any other goes straight to
the built version.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, directory_artifact
from orchestrator.core.models import StepWaitError
from orchestrator.flows.deploy_mechanism import NO_DEPLOY_TASK
from orchestrator.flows.story_deploy import checkout, failure, plan

from atw.beads.model import BUILT, CLOSED, DEPLOYED  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from pathlib import Path

    from atw.beads.model import Bead

    from orchestrator.core.journal_steps import StepRun

LANDED: Final = frozenset({BUILT, DEPLOYED, CLOSED})
"""The statuses of a Task whose pull request has merged into develop."""


async def _unlanded(run: StepRun) -> list[str]:
    """Name the Story's Tasks that have not landed on develop yet.

    Returns:
        Each such Task as ``<id> (<status>)``.

    """
    tasks: list[JsonValue] = check_type(run.context.args.get("tasks") or [], list[JsonValue])
    beads: list[Bead] = [
        await run.tools.beads(run.step["description"], run.ports.beads.show, str(json_object(task)["id"]))
        for task in tasks
    ]
    return [f"{bead.id} ({bead.status})" for bead in beads if bead.status not in LANDED]


async def workspace(run: StepRun) -> Completion:
    """Check out develop fresh once every Task of the Story has landed.

    Returns:
        The checkout, then ``deploy:synth`` when the repository deploys to AWS, or the fix round of
        a ``no-deploy-task``.

    Raises:
        StepWaitError: A Task has not landed on develop yet.

    """
    waiting: list[str] = await _unlanded(run)
    if waiting:
        message: str = f"{run.bead} waits for its Tasks to land on develop: {', '.join(waiting)}"
        raise StepWaitError(run.step["description"], message)
    tree: Path = await checkout.fresh_checkout(run)
    found: plan.Mechanism = checkout.mechanism(run)
    recorded: Completion = Completion(artifacts=(directory_artifact(plan.ARTIFACT_WORKTREE, tree),))
    if found.reason.startswith(NO_DEPLOY_TASK):
        missing: dict[str, JsonValue] = {"step": plan.STEP_DEPLOY, "output": found.reason}
        planned: Completion = await failure.failed(run, missing, await checkout.head(run, tree))
        return Completion(artifacts=(*recorded.artifacts, *planned.artifacts), add=planned.add)
    if not found.deploys:
        return recorded
    return Completion(artifacts=recorded.artifacts, add=(StepGroup((plan.step(plan.KIND_SYNTH),)),))
