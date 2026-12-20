"""The item process's arguments, read from the bead and the environment.

The SDLC process starts ``run.py <flow> --bead <id> --handback <path>`` and passes no arguments
file. This module rebuilds the arguments a flow reads in ``RunContext.args`` from the bead, its
Story and Epic ancestors, and the ``ATW_*`` environment, with the keys the flows already read.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beads_contract
from atw import env
from atw.beads.epic_cli import vault_root
from atw.beads.model import KEY_PRD_PATH, KEY_REPO_PATH
from atw.log import utc_stamp
from composites_contract import PRD_TO_SPEC, TASK_TO_DEPLOY
from infra_vocabulary import INFRA_VOCABULARY, INFRA_VOCABULARY_ARG
from step_journal_contract import BeadId

from orchestrator.core import step_journal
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
    KEY_JOURNAL: str = "journal"
    KEY_PR_COMMAND: str = "prCommand"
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
    JOURNAL_PATH: str = "path"
    JOURNAL_RUN: str = "run"


KEYS: Final = ArgumentKeys()
FLOWS: Final[frozenset[str]] = frozenset({PRD_TO_SPEC, TASK_TO_DEPLOY})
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


def build_arguments(task: Bead, chain: list[Bead], work: Path) -> dict[str, JsonValue]:
    """Build the arguments of ``task-to-deploy`` for a Task.

    Args:
        task: The Task bead.
        chain: Its ancestors, nearest first.
        work: The Task's work directory, which names where step journals are held.

    Returns:
        ``bead``, ``infraVocabulary``, ``prCommand``, ``journal``, ``executionId`` and, when it
        resolves, ``designSystem``.

    Raises:
        ItemArgumentsError: ``ATW_PR_COMMAND`` is not set.

    """
    command: str | None = env.get(env.Var.PR_COMMAND)
    if command is None:
        message: str = f"{env.Var.PR_COMMAND.value} is not set; it is the command that opens a pull request"
        raise ItemArgumentsError(message)
    run: str = execution_id()
    journal: Path = step_journal.journal_path(step_journal.journals_directory(work), BeadId(task.id))
    args: dict[str, JsonValue] = {
        KEYS.KEY_BEAD: task_block(task, chain),
        INFRA_VOCABULARY_ARG: json_object(dict(INFRA_VOCABULARY)),
        KEYS.KEY_PR_COMMAND: command,
        KEYS.KEY_JOURNAL: {KEYS.JOURNAL_PATH: str(journal), KEYS.JOURNAL_RUN: run},
        KEYS.KEY_EXECUTION_ID: run,
    }
    args.update(_design_system(with_cds=False))
    return args


async def item_arguments(beads: Beads, flow: str, bead_id: str, work: Path) -> dict[str, JsonValue]:
    """Read the bead and build the arguments of one flow.

    Args:
        beads: The beads port.
        flow: ``prd-to-spec`` or ``task-to-deploy``.
        bead_id: The bead the flow works on.
        work: The bead's work directory.

    Returns:
        The flow's arguments.

    Raises:
        ItemArgumentsError: The flow is not one a lane starts, or an argument does not resolve.

    """
    bead: Bead = await beads.show(bead_id)
    if flow == PRD_TO_SPEC:
        return elaboration_arguments(bead)
    if flow == TASK_TO_DEPLOY:
        return build_arguments(bead, await ancestors(beads, bead), work)
    message: str = f"{flow!r} is not a flow an item process runs: {sorted(FLOWS)}"
    raise ItemArgumentsError(message)
