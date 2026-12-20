"""``atw-bead create-epic``: the owner's command that creates an Epic for a PRD.

It calls the shared ``create_bead`` with kind ``epic``, the label ``mvp:<MVP>`` and the metadata
``prd_path``, the PRD's path relative to the ``skillspoke-docs`` vault. The ``elab_key`` is
``epic:<prd_path>``, so one PRD has one Epic: a second call for the same PRD prints the Epic the
first created. The Epic starts ``open``; the owner sets it ``ready`` when it may be elaborated.
Prints the Epic as one JSON object on stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from atw import env
from atw.adapters.bd import BdCli, BdError
from atw.beads.create import create_bead
from atw.beads.model import KEY_PRD_PATH, MVP_LABEL_PREFIX

if TYPE_CHECKING:
    from atw.beads.model import Bead
    from atw.ports import Beads

EPIC_KEY_PREFIX: Final = "epic:"
VAULT_FOLDER: Final = "skillspoke-docs"
PROJECT_ROOT_ENV: Final = "SKILLSPOKE_ROOT"
MVP_ENV: Final = "SKILLSPOKE_CURRENT_MVP"


class EpicInputError(ValueError):
    """The command was given a PRD or MVP it cannot create an Epic for."""


def vault_root() -> Path:
    """Return the ``skillspoke-docs`` vault folder.

    Returns:
        ``ATW_DOCS_ROOT`` when set, else ``$SKILLSPOKE_ROOT/skillspoke-docs``.

    Raises:
        EpicInputError: Neither variable is set.

    """
    docs_root: str | None = env.get(env.Var.DOCS_ROOT)
    if docs_root:
        return Path(docs_root)
    project_root: str = os.environ.get(PROJECT_ROOT_ENV, "").strip()
    if not project_root:
        message: str = f"set {env.Var.DOCS_ROOT} or {PROJECT_ROOT_ENV} to find the vault the PRD is in"
        raise EpicInputError(message)
    return Path(project_root) / VAULT_FOLDER


def checked_prd(prd: str, vault: Path) -> str:
    """Return the PRD path as stored on the Epic, after checking the file exists in the vault.

    Args:
        prd: The PRD's path relative to the vault.
        vault: The vault folder.

    Returns:
        The path in POSIX form, relative to the vault.

    Raises:
        EpicInputError: The path is absolute, leaves the vault, or names no file.

    """
    relative: PurePosixPath = PurePosixPath(prd.strip())
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        message: str = f"--prd must be a path inside the vault, relative to it: {prd!r}"
        raise EpicInputError(message)
    if not (vault / relative).is_file():
        message = f"no PRD at {vault / relative}"
        raise EpicInputError(message)
    return str(relative)


async def create_epic(beads: Beads, *, title: str, prd_path: str, mvp: str, description: str) -> Bead:
    """Create the Epic of one PRD, or return the one already created for it.

    Args:
        beads: The beads port.
        title: The Epic's title.
        prd_path: The PRD's path relative to the vault.
        mvp: The MVP name, for example ``MVP-1``.
        description: The Epic's description.

    Returns:
        The Epic.

    """
    return await create_bead(
        beads,
        kind="epic",
        parent=None,
        key=f"{EPIC_KEY_PREFIX}{prd_path}",
        title=title,
        description=description,
        labels=(f"{MVP_LABEL_PREFIX}{mvp}",),
        metadata={KEY_PRD_PATH: prd_path},
    )


def _parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog="atw-bead", description=__doc__)
    commands: argparse._SubParsersAction[argparse.ArgumentParser] = parser.add_subparsers(
        dest="command",
        required=True,
    )
    epic: argparse.ArgumentParser = commands.add_parser("create-epic", help="create the Epic of one PRD")
    epic.add_argument("--title", required=True, help="the Epic's title")
    epic.add_argument("--prd", required=True, help="the PRD's path relative to the skillspoke-docs vault")
    epic.add_argument(
        "--mvp",
        default=os.environ.get(MVP_ENV, ""),
        help=f"the MVP the Epic belongs to, for example MVP-1 (default: ${MVP_ENV})",
    )
    epic.add_argument("--description", default="", help="the Epic's description (default: names the PRD)")
    epic.add_argument(
        "-C",
        dest="control",
        default=env.get(env.Var.CONTROL_REPO) or "",
        help=f"the control repository, whose beads database is the central one (default: ${env.Var.CONTROL_REPO})",
    )
    return parser


def _run(args: argparse.Namespace) -> dict[str, str]:
    """Check the input and create the Epic.

    Args:
        args: The parsed ``create-epic`` arguments.

    Returns:
        The Epic's id and title, its PRD path and its MVP.

    Raises:
        EpicInputError: No MVP was given, or the PRD is not a file in the vault.

    """
    mvp: str = str(args.mvp).strip()
    if not mvp:
        message: str = f"give --mvp or set {MVP_ENV}"
        raise EpicInputError(message)
    prd_path: str = checked_prd(str(args.prd), vault_root())
    beads: BdCli = BdCli(Path(args.control) if args.control else None)
    description: str = str(args.description) or f"PRD: {prd_path}"
    epic: Bead = asyncio.run(
        create_epic(beads, title=str(args.title), prd_path=prd_path, mvp=mvp, description=description),
    )
    return {"id": epic.id, "title": epic.title, "prdPath": prd_path, "mvp": mvp}


def main(argv: list[str] | None = None) -> int:
    """Run ``atw-bead``.

    Args:
        argv: The arguments, or None for ``sys.argv``.

    Returns:
        0 when the Epic exists, 1 when the input or ``bd`` refused it.

    """
    args: argparse.Namespace = _parser().parse_args(argv)
    try:
        created: dict[str, str] = _run(args)
    except (EpicInputError, BdError) as exc:
        sys.stderr.write(f"atw-bead create-epic: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(created) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
