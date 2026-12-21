"""The item process's arguments, read from the bead and the environment.

The SDLC process starts ``run.py <flow> --bead <id> --handback <path>`` and passes no arguments
file. This module rebuilds the arguments a flow reads in ``RunContext.args`` from the bead, its
Story and Epic ancestors, a Story's child Tasks, and the ``ATW_*`` environment, with the keys the
flows already read.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beads_contract
import strictschema
from atw import env
from atw.beads.epic_cli import vault_root
from atw.beads.model import BUILD_TYPES, KEY_ELAB_KEY, KEY_PRD_PATH, KEY_REPO_PATH
from atw.log import utc_stamp
from composites_contract import PRD_TO_SPEC, STORY_DEPLOY, TASK_TO_DEPLOY
from infra_vocabulary import INFRA_VOCABULARY, INFRA_VOCABULARY_ARG

from orchestrator.core.io import JsonValue, json_object

if TYPE_CHECKING:
    from atw.beads.model import Bead
    from atw.ports import Beads
    from bead_metadata import Criteria

EPIC_TYPE: Final = "epic"
STORY_TYPE: Final = "story"
TRD_FOLDER: Final = "trds"
PRD_FOLDER: Final = "prds"
MOCKS_DIR_ENV: Final = "CUSTOMIZABLE_DESIGN_SYSTEM_MOCKS_DIR"
SHELLS_DIR_ENV: Final = "CUSTOMIZABLE_DESIGN_SYSTEM_SHELLS_DIR"
CREATE_MARKER: Final = "polyrepo-create"
STORY_KEY_PREFIX: Final = "story:"
"""The prefix of a Story's ``elab_key``; the rest is the Story's slug."""
DEPLOY_SCHEMA: Final = (
    Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "schemas" / "story-deploy-args.schema.json"
)
DEPLOY_INPUT_DEF: Final = "StoryDeployInput"


@dataclass(frozen=True, slots=True)
class ArgumentKeys:
    """The names of the arguments a flow reads in ``RunContext.args``, and of their nested fields."""

    KEY_PRD: str = "prd"
    KEY_EPIC: str = "epic"
    KEY_BEADS_REPO_PATH: str = "beadsRepoPath"
    KEY_ARCH_PATH: str = "archPath"
    KEY_TRD_PATH: str = "trdPath"
    KEY_DESIGN_SYSTEM: str = "designSystem"
    KEY_EXECUTION_ID: str = "executionId"
    KEY_FABLE_UNTIL: str = "fableUntil"
    KEY_BEAD: str = "bead"
    KEY_PR_COMMAND: str = "prCommand"
    KEY_STORY: str = "story"
    KEY_REPO_PATH: str = KEY_REPO_PATH
    KEY_EPIC_ID: str = "epicId"
    KEY_STORY_SLUG: str = "storySlug"
    KEY_TASKS: str = "tasks"
    KEY_AWS_PROFILE: str = "awsProfile"
    KEY_DEPLOY_ENV: str = "deployEnv"
    PRD_ID: str = "id"
    PRD_TITLE: str = "title"
    PRD_PATH: str = "path"
    EPIC_KEY: str = "key"
    EPIC_ID: str = "id"
    EPIC_TYPE: str = "type"
    EPIC_TITLE: str = "title"
    EPIC_PRD_REF: str = "prdRef"
    EPIC_TYPE_VALUE: str = EPIC_TYPE
    DS_PACKAGES_DIR: str = "packagesDir"
    DS_MOCKS_DIR: str = "mocksDir"
    DS_SHELLS_DIR: str = "shellsDir"


KEYS: Final = ArgumentKeys()
FLOWS: Final[frozenset[str]] = frozenset({PRD_TO_SPEC, TASK_TO_DEPLOY, STORY_DEPLOY})
"""The flows whose arguments this module builds: the ones a lane starts as an item process."""


class ItemArgumentsError(ValueError):
    """The bead or the environment does not give an argument the flow needs."""


def execution_id() -> str:
    """Return the run's identity: the SDLC process's Execution Start, or now when run by hand.

    Returns:
        ``ATW_EXECUTION_START``, else the current UTC time to the second.

    """
    return env.get(env.Var.EXECUTION_START) or utc_stamp(datetime.now(UTC), millis=False)


async def ancestors(beads: Beads, bead: Bead) -> list[Bead]:
    """Read a bead's ancestors through its ``parent`` chain, nearest first.

    Args:
        beads: The beads port.
        bead: The bead.

    Returns:
        Every ancestor, stopping at a repeated id.

    """
    chain: list[Bead] = []
    seen: set[str] = {bead.id}
    parent: str = bead.parent
    while parent and parent not in seen:
        seen.add(parent)
        found: Bead = await beads.show(parent)
        chain.append(found)
        parent = found.parent
    return chain


def _first(chain: list[Bead], kind: str) -> Bead | None:
    return next((bead for bead in chain if bead.type == kind), None)


def _design_system(*, with_cds: bool) -> dict[str, JsonValue]:
    found: dict[str, JsonValue] = {}
    packages: str | None = env.get(env.Var.DESIGN_PACKAGES_DIR)
    if packages:
        found[KEYS.DS_PACKAGES_DIR] = packages
    if with_cds:
        for key, name in ((KEYS.DS_MOCKS_DIR, MOCKS_DIR_ENV), (KEYS.DS_SHELLS_DIR, SHELLS_DIR_ENV)):
            value: str = os.environ.get(name, "").strip()
            if value:
                found[key] = value
    return {KEYS.KEY_DESIGN_SYSTEM: found} if found else {}


def prd_file(epic: Bead) -> Path:
    """Return the PRD file an Epic's ``prd_path`` names in the vault.

    Args:
        epic: The Epic.

    Returns:
        The absolute PRD path.

    Raises:
        ItemArgumentsError: The Epic names no PRD, or its PRD file is not in the vault.

    """
    recorded: str = epic.meta(KEY_PRD_PATH).strip()
    if not recorded:
        message: str = f"{epic.id} records no {KEY_PRD_PATH}; `atw-bead create-epic` records the Epic's PRD"
        raise ItemArgumentsError(message)
    path: Path = (vault_root() / recorded).resolve()
    if not path.is_file():
        message = f"the {KEY_PRD_PATH} of {epic.id}, {recorded}, names no file in the vault {vault_root()}"
        raise ItemArgumentsError(message)
    return path


def elaboration_arguments(epic: Bead) -> dict[str, JsonValue]:
    """Build the arguments of ``prd-to-spec`` for an Epic.

    Args:
        epic: The Epic bead.

    Returns:
        ``prd``, ``epic``, ``beadsRepoPath``, ``executionId``, and ``archPath``, ``trdPath`` and
        ``designSystem`` when they resolve.

    Raises:
        ItemArgumentsError: The bead is not an Epic, or its PRD does not resolve.

    """
    if epic.type != EPIC_TYPE:
        message: str = f"{PRD_TO_SPEC} works on an Epic; {epic.id} is a {epic.type}"
        raise ItemArgumentsError(message)
    prd: Path = prd_file(epic)
    args: dict[str, JsonValue] = {
        KEYS.KEY_PRD: {KEYS.PRD_ID: prd.stem, KEYS.PRD_TITLE: epic.title or prd.stem, KEYS.PRD_PATH: str(prd)},
        KEYS.KEY_EPIC: {
            KEYS.EPIC_KEY: epic.id,
            KEYS.EPIC_ID: epic.id,
            KEYS.EPIC_TYPE: EPIC_TYPE,
            KEYS.EPIC_TITLE: epic.title,
            KEYS.EPIC_PRD_REF: str(prd),
        },
        KEYS.KEY_BEADS_REPO_PATH: str(env.path(env.Var.CONTROL_REPO)),
        KEYS.KEY_EXECUTION_ID: execution_id(),
    }
    arch: str | None = env.get(env.Var.ARCH_PATH)
    if arch:
        args[KEYS.KEY_ARCH_PATH] = arch
    if prd.parent.name == PRD_FOLDER:
        args[KEYS.KEY_TRD_PATH] = str(prd.parent.parent / TRD_FOLDER / f"{prd.stem}-trd.md")
    args.update(_design_system(with_cds=True))
    return args


def _has_commit(git: Path) -> bool:
    head: str = (git / "HEAD").read_text(encoding="utf-8").strip()
    if not head.startswith("ref: "):
        return True
    ref: str = head.removeprefix("ref: ").strip()
    if (git / ref).is_file():
        return True
    packed: Path = git / "packed-refs"
    return packed.is_file() and any(
        line.split(" ", 1)[-1].strip() == ref for line in packed.read_text(encoding="utf-8").splitlines()
    )


def story_checkout(story: Bead) -> str | None:
    """Return the checkout a Story's ``repoPath`` names, when it is usable.

    Args:
        story: The Story.

    Returns:
        The absolute checkout path; None when it is unset, not absolute, not on disk, or a
        repository ``polyrepo create`` left before its first commit.

    """
    recorded: str = story.meta(KEY_REPO_PATH).strip()
    if not recorded.startswith("/") or not Path(recorded).is_dir():
        return None
    git: Path = Path(recorded) / ".git"
    if (git / CREATE_MARKER).is_file() and not _has_commit(git):
        return None
    return recorded


def task_block(task: Bead, chain: list[Bead]) -> dict[str, JsonValue]:
    """Build the ``bead`` argument of a Task's build: the Task, its parents and its build contract.

    Args:
        task: The Task.
        chain: Its ancestors, nearest first.

    Returns:
        The block: id, title, description, type, labels, the contract fields ``beads-contract``
        reads from its metadata, ``repoPath`` from its Story, its Epic and Story, and the
        acceptance criteria with their source when inherited.

    """
    block: dict[str, JsonValue] = {"id": task.id, "title": task.title, "description": task.description}
    epic: Bead | None = _first(chain, EPIC_TYPE)
    story: Bead | None = _first(chain, STORY_TYPE)
    if epic is not None:
        block["epic"] = {"id": epic.id, "key": epic.id, "title": epic.title}
    if story is not None:
        block["story"] = {"id": story.id, "title": story.title}
    block.update(json_object(dict(beads_contract.read_contract(json_object(dict(task.record))))))
    checkout: str | None = story_checkout(story) if story is not None else None
    if checkout is not None:
        block[KEY_REPO_PATH] = checkout
    records: list[dict[str, JsonValue]] = [json_object(dict(bead.record)) for bead in (task, *chain)]
    found: Criteria = beads_contract.resolve_criteria(task.id, beads_contract.offline_reader(records))
    if found["criteria"]:
        block["acceptanceCriteria"] = list(found["criteria"])
        if found["inherited"]:
            block["acceptanceCriteriaSource"] = {"beadId": found["sourceId"], "field": found["sourceField"]}
    block["type"] = task.type
    block["labels"] = list(task.labels)
    return block


def build_arguments(task: Bead, chain: list[Bead]) -> dict[str, JsonValue]:
    """Build the arguments of ``task-to-deploy`` for a Task.

    Args:
        task: The Task bead.
        chain: Its ancestors, nearest first.

    Returns:
        ``bead``, ``infraVocabulary``, ``prCommand``, ``executionId`` and, when it
        resolves, ``designSystem``.

    Raises:
        ItemArgumentsError: ``ATW_PR_COMMAND`` is not set.

    """
    command: str | None = env.get(env.Var.PR_COMMAND)
    if command is None:
        message: str = f"{env.Var.PR_COMMAND.value} is not set; it is the command that opens a pull request"
        raise ItemArgumentsError(message)
    run: str = execution_id()
    args: dict[str, JsonValue] = {
        KEYS.KEY_BEAD: task_block(task, chain),
        INFRA_VOCABULARY_ARG: json_object(dict(INFRA_VOCABULARY)),
        KEYS.KEY_PR_COMMAND: command,
        KEYS.KEY_EXECUTION_ID: run,
    }
    args.update(_design_system(with_cds=False))
    return args


def _required(var: env.Var, meaning: str) -> str:
    value: str | None = env.get(var)
    if value is None:
        message: str = f"{var.value} is not set; it is {meaning}"
        raise ItemArgumentsError(message)
    return value


def deploy_arguments(story: Bead, chain: list[Bead], children: list[Bead]) -> dict[str, JsonValue]:
    """Build the arguments of ``story-deploy`` for a Story.

    Args:
        story: The Story bead.
        chain: Its ancestors, nearest first.
        children: Its child beads, in any status.

    Returns:
        The story-deploy input (``story``, ``repoPath``, ``epicId``, ``storySlug``, ``tasks``: the
        child Task and infrastructure beads sorted by id), checked against its schema, with
        ``awsProfile``, ``deployEnv`` and ``executionId``.

    Raises:
        ItemArgumentsError: The bead is not a Story, its ``repoPath`` names no usable checkout, or
            ``ATW_AWS_PROFILE`` or ``ATW_DEPLOY_ENV`` is not set.

    """
    if story.type != STORY_TYPE:
        message: str = f"{STORY_DEPLOY} works on a Story; {story.id} is a {story.type}"
        raise ItemArgumentsError(message)
    checkout: str | None = story_checkout(story)
    if checkout is None:
        message = (
            f"the {KEY_REPO_PATH} of {story.id}, {story.meta(KEY_REPO_PATH)!r}, names no repository on disk "
            "with a first commit"
        )
        raise ItemArgumentsError(message)
    epic: Bead | None = _first(chain, EPIC_TYPE)
    key: str = story.meta(KEY_ELAB_KEY).strip()
    tasks: list[JsonValue] = [
        {"id": child.id, "title": child.title}
        for child in sorted(children, key=lambda bead: bead.id)
        if child.type in BUILD_TYPES
    ]
    deploy_input: dict[str, JsonValue] = {
        KEYS.KEY_STORY: {"id": story.id, "title": story.title},
        KEYS.KEY_REPO_PATH: checkout,
        KEYS.KEY_EPIC_ID: epic.id if epic is not None else "",
        KEYS.KEY_STORY_SLUG: key.removeprefix(STORY_KEY_PREFIX) if key.startswith(STORY_KEY_PREFIX) else "",
        KEYS.KEY_TASKS: tasks,
    }
    schema: JsonValue = json.loads(DEPLOY_SCHEMA.read_text(encoding="utf-8"))
    definitions: JsonValue = json_object(schema)["$defs"]
    strictschema.validate(
        deploy_input,
        {"$defs": definitions, "$ref": f"#/$defs/{DEPLOY_INPUT_DEF}"},
        location=DEPLOY_SCHEMA,
    )
    return {
        **deploy_input,
        KEYS.KEY_AWS_PROFILE: _required(env.Var.AWS_PROFILE, "the AWS profile every cdk and aws command runs under"),
        KEYS.KEY_DEPLOY_ENV: _required(env.Var.DEPLOY_ENV, "the environment the deploy targets"),
        KEYS.KEY_EXECUTION_ID: execution_id(),
    }


async def item_arguments(beads: Beads, flow: str, bead_id: str) -> dict[str, JsonValue]:
    """Read the bead and build the arguments of one flow.

    Args:
        beads: The beads port.
        flow: ``prd-to-spec``, ``task-to-deploy`` or ``story-deploy``.
        bead_id: The bead the flow works on.

    Returns:
        The flow's arguments.

    Raises:
        ItemArgumentsError: The flow is not one a lane starts, or an argument does not resolve.

    """
    bead: Bead = await beads.show(bead_id)
    if flow == PRD_TO_SPEC:
        return elaboration_arguments(bead)
    if flow == TASK_TO_DEPLOY:
        return build_arguments(bead, await ancestors(beads, bead))
    if flow == STORY_DEPLOY:
        children: list[Bead] = await beads.list(parent=bead.id, include_closed=True, brief=True)
        return deploy_arguments(bead, await ancestors(beads, bead), children)
    message: str = f"{flow!r} is not a flow an item process runs: {sorted(FLOWS)}"
    raise ItemArgumentsError(message)
