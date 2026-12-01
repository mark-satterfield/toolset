"""Read whether a Story's repository has anything to deploy to AWS, without an agent session.

It has when one of its stacks records a deploy command in the matrix, or when the code to deploy
holds a CDK app: a repository can hold one before the matrix records its command. Whether the
repository publishes a package plays no part. A repository with a CDK app at its root is deployed
with ``cdk``; any other is deployed by its recorded commands, which the ruling carries.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.tools import Tools
from orchestrator.flows.deploy_support import PLUGIN, arguments, command, handback

STAGE: Final = "deploy:mechanism"
CDK_APP_FILE: Final = "cdk.json"
INTEGRATION_REF: Final = "refs/remotes/origin/develop"


def _has(tools: Tools, tree: Path, revision: str) -> bool:
    """Tell whether a repository holds an object.

    Returns:
        True when git resolves the revision.

    """
    found = tools.command(
        ["git", "rev-parse", "--verify", "--quiet", revision],
        stage=STAGE,
        cwd=tree,
        check=False,
    )
    return found.exit == 0


def holds_cdk_app(tools: Tools, tree: Path, story: str) -> bool:
    """Tell whether the code a Story deploys holds a CDK app at its root.

    Args:
        tools: The command boundary.
        tree: The repository.
        story: The Story.

    Returns:
        True when the Story's branch, or the integration branch while it has none, holds ``cdk.json``.

    """
    branch: str = f"refs/heads/story/{story}"
    code: str = branch if _has(tools, tree, branch) else INTEGRATION_REF
    return _has(tools, tree, f"{code}:{CDK_APP_FILE}")


def run(context: RunContext) -> dict[str, JsonValue]:
    """Resolve whether the Story's repository deploys, from its stack declarations and its code.

    Returns:
        The mechanism handback.

    Raises:
        StepError: Git or the matrix query fails, or the matrix holds no stack of the repository.

    """
    args = arguments(context, "DeployMechanismArgs")
    tree = Path(check_type(args["repoPath"], str))
    story: str = check_type(json_object(args["story"])["id"], str)
    tools = Tools(context.work / "evidence")
    remote = tools.git(tree, ["remote", "get-url", "origin"], stage=STAGE).stdout.strip()
    repository = remote.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    queried = command(tools, STAGE, [str(PLUGIN / "bin" / "atw-matrix"), "stacks", "--repository", repository])
    stacks = check_type(queried["stacks"], list[dict[str, JsonValue]])
    if not stacks:
        message = f"{repository}: the matrix holds no stack of this repository"
        msg = "no-deploy-mechanism"
        raise StepError(msg, OTHER_CAUSE, (message,))
    recorded = [json_object(json_object(row["stack"]).get("commands") or {}).get("deploy") for row in stacks]
    commands: list[JsonValue] = [*dict.fromkeys(str(item) for item in recorded if item)]
    app: bool = holds_cdk_app(tools, tree, story)
    found: list[str] = [
        *(["a recorded deploy command"] if commands else []),
        *(["a CDK app"] if app else []),
    ]
    mechanism: dict[str, JsonValue] = {
        "repository": str(tree),
        "deploys": bool(commands) or app,
        "commands": commands,
        "reason": f"{repository} has {' and '.join(found) or 'no recorded deploy command and no CDK app'}",
    }
    return handback(context, "ask", f"{repository}: whether it deploys to AWS was read", mechanism=mechanism)
