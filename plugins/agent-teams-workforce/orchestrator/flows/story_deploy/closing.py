"""The deploy's steps around the deploy itself: mechanism, built version, verified mark and close.

``deploy:mechanism`` and ``deploy:built-version`` run their own steps under them, the
``deploy_mechanism`` read and the ``built_version`` reconciliation, in the Story's plan.
``deploy:close`` records the verified mark on what the Story built in the matrix and removes the
deploy's checkout; the deploy lane sets the Story's status to ``deployed`` when the attempt ends.
"""

from __future__ import annotations

import dataclasses
import os
from typing import TYPE_CHECKING, Final

import matrixcode
import matrixtasks
from matrix_contract import ROLE_BUILD_DRIVER
from matrixstore import matrix_path
from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, value_artifact
from orchestrator.flows import built_version, deploy_mechanism
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.deploy_support import PLUGIN
from orchestrator.flows.story_deploy import checkout, plan

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from pathlib import Path

    from matrixcode import StoryVerified
    from matrixtasks import EpicWork

    from orchestrator.core.journal_steps import StepRun
    from orchestrator.core.models import RunContext

DEPSCORE: Final = PLUGIN / "scripts" / "portfolio" / "depscore.py"
COUNTED: Final = ("differences", "builtFiles")
"""The lists of the built-version result that ``built`` records as counts."""


def _journal(run: StepRun) -> dict[str, JsonValue]:
    """Name the step whose own steps a nested run performs.

    Returns:
        The ``JournalRef`` (``story-deploy-args.schema.json``).

    """
    return {"path": str(run.journal_path), "run": run.context.run_id, "step": str(run.step["id"])}


def _nested(run: StepRun, **args: JsonValue) -> RunContext:
    """Give a nested run the step's context with its own arguments.

    Returns:
        The context.

    """
    return dataclasses.replace(run.context, args={"story": run.context.args["story"], **args})


async def mechanism(run: StepRun) -> Completion:
    """Read whether the Story's repository deploys to AWS, and how.

    Returns:
        ``mechanism``.

    """
    result: dict[str, JsonValue] = await deploy_mechanism.run(_nested(run, repoPath=str(checkout.repository(run))))
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_MECHANISM, result["mechanism"]),))


async def built(run: StepRun) -> Completion:
    """Compare what the Story built with its architecture and reconcile the built version.

    Returns:
        ``built``: the result's stage, with counts in place of its lists.

    """
    tree: Path = checkout.worktree(run)
    result: dict[str, JsonValue] = await built_version.run(
        _nested(
            run,
            repoPath=str(tree),
            repoName=checkout.repository(run).name,
            archPath=str(env.path(env.Var.ARCH_PATH)),
            depscore={"script": str(DEPSCORE), "repo": str(env.path(env.Var.CONTROL_REPO))},
            journal=_journal(run),
        ),
    )
    counted: dict[str, JsonValue] = {
        name: len(value) if isinstance(value, list) else 0 for name in COUNTED for value in (result.get(name),)
    }
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_BUILT, {"stage": result.get("stage"), **counted}),))


async def mark_verified(run: StepRun) -> Completion:
    """Record the develop commit the verified deploy ran from.

    Returns:
        ``matrixVerified`` as ``{ commit }``.

    """
    commit: str = await checkout.head(run, checkout.worktree(run))
    return Completion(artifacts=(value_artifact(plan.ARTIFACT_MATRIX_VERIFIED, {"commit": commit}),))


async def close(run: StepRun) -> Completion:
    """Mark what the Story built verified in the matrix, and remove the deploy's checkout.

    Returns:
        ``closed`` and ``matrixVerified`` with the entries marked and the ids that matched none.

    """
    stage: str = run.step["description"]
    story: str = str(run.bead)
    commit: JsonValue = json_object(latest(run, plan.ARTIFACT_MATRIX_VERIFIED)).get("commit")
    work: EpicWork = await run.tools.beads(stage, matrixtasks.epic_work, story, run.ports.beads)
    path: Path = matrix_path(None, dict(os.environ))
    marked: StoryVerified = await run.tools.portfolio(
        stage,
        matrixcode.record_verified,
        path,
        story,
        ROLE_BUILD_DRIVER,
        work,
    )
    await checkout.remove_tree(run.tools, checkout.repository(run), checkout.worktree(run), stage)
    verified: dict[str, JsonValue] = {
        "commit": commit,
        "entries": [str(entry) for entry in marked["entries"]],
        "unmatched": check_type(list(marked["unmatched"]), list[JsonValue]),
    }
    return Completion(
        artifacts=(
            value_artifact(plan.ARTIFACT_CLOSED, value=True),
            value_artifact(plan.ARTIFACT_MATRIX_VERIFIED, verified),
        ),
    )
