"""File an elaborated Epic's TRD and specs in the vault: the elaboration's step before ``finish``.

The TRD goes to the path the dispatch names (``trdPath``); each Story's spec documents go to
``<docs>/specs/<PRD stem>/`` beside the PRD's ``prds/`` folder. The Epic records where its TRD was
filed and each Story where its spec documents were, and the filed files are committed and pushed
in the vault. Copying again files the same bytes, so a step that runs again after a failure is safe.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import beadgraph
from bead_metadata import SPEC_ASPECT_KIND, artifact_key
from typeguard import check_type
from vaultgit import commit_paths

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.item_args import KEYS
from orchestrator.core.journal_registry import script_step
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.tools import env_path
from orchestrator.flows.elaboration_files import STORY, TASKS_RESULT, project_root
from orchestrator.flows.elaboration_support import FINISH_PHASE, enter_phase
from orchestrator.flows.spec_authoring import SUFFIX

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.beads.model import BeadChange  # isort: skip - the orchestrator package puts lib/ on sys.path

FILE_IN_VAULT: Final = "elaboration.file_in_vault"
"""The script key of the filing step, as the journal shows it."""
FILED: Final = "filed"
"""The value artifact naming each filed document's path, relative to the project root."""
TRD_FILE: Final = "trd.md"
PRDS_FOLDER: Final = "prds"
SPECS_FOLDER: Final = "specs"
STORY_KEY_PREFIX: Final = "story:"


@dataclass(frozen=True)
class _Filing:
    """One document to copy from the work directory into the vault, and the bead that records it."""

    source: Path
    destination: Path
    bead: str
    key: str


def _story_id(story: dict[str, JsonValue], decomposed: JsonValue) -> str:
    """Name a Story's bead: its own id, else the id the Task write gave it.

    Returns:
        The Story's id, or an empty string when neither names one.

    """
    own: JsonValue = story.get("id")
    if isinstance(own, str) and own:
        return own
    written: JsonValue = json_object(json_object(decomposed or {}).get("story") or {}).get("id")
    return written if isinstance(written, str) else ""


def _spec_filings(run: StepRun, prd: Path) -> list[_Filing]:
    """List each Story's spec documents and where they are filed.

    A Story with no bead id records nothing (the done rule carries it), and a PRD outside a
    ``prds/`` folder has no ``specs/`` folder beside it, so its specs are not filed.

    Returns:
        One filing per spec document of every Story written.

    """
    if prd.parent.name != PRDS_FOLDER:
        return []
    folder: Path = prd.parent.parent / SPECS_FOLDER / prd.stem
    decomposed: dict[str, JsonValue] = {
        check_type(json_object(value).get("repoPath"), str): value for value in run.inputs.values(TASKS_RESULT)
    }
    stories: list[dict[str, JsonValue]] = [json_object(value) for value in run.inputs.values(STORY)]
    keyed: list[tuple[str, str]] = [
        (
            check_type(story.get("elabKey", ""), str).removeprefix(STORY_KEY_PREFIX),
            _story_id(story, decomposed.get(check_type(story.get("repoPath", ""), str), {})),
        )
        for story in stories
    ]
    return [
        _Filing(
            source=run.context.work / f"spec-{slug}{suffix}",
            destination=folder / f"spec-{slug}{suffix}",
            bead=story_id,
            key=artifact_key(SPEC_ASPECT_KIND[suffix.removesuffix(".md").removeprefix(".")], "vault_path"),
        )
        for slug, story_id in keyed
        if slug and story_id
        for suffix in SUFFIX.values()
    ]


def _filings(run: StepRun) -> list[_Filing]:
    """List every document of the Epic to file: its TRD, then its Stories' specs.

    Returns:
        The filings, in that order.

    """
    args: dict[str, JsonValue] = run.context.args
    prd: Path = Path(check_type(json_object(args[KEYS.KEY_PRD])[KEYS.PRD_PATH], str))
    trd_target: JsonValue = args.get(KEYS.KEY_TRD_PATH)
    trd: list[_Filing] = (
        [_Filing(run.context.work / TRD_FILE, Path(trd_target), str(run.bead), artifact_key("trd", "vault_path"))]
        if isinstance(trd_target, str) and trd_target
        else []
    )
    return [*trd, *_spec_filings(run, prd)]


def _copy(filing: _Filing) -> None:
    """Copy one document into the vault.

    Raises:
        StepError: The document is not in the work directory, or it cannot be copied.

    """
    if not filing.source.is_file():
        raise StepError(FINISH_PHASE, OTHER_CAUSE, (f"{filing.source} is not in the work directory to file",))
    try:
        filing.destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(filing.source, filing.destination)
    except OSError as exc:
        raise StepError(FINISH_PHASE, OTHER_CAUSE, (f"filing {filing.source} at {filing.destination}: {exc}",)) from exc


def _recorded(path: Path, root: Path) -> str:
    """Name a filed path relative to the project root, or absolute when it lies outside it.

    Returns:
        The path as the beads record it.

    """
    filed: Path = path.resolve()
    top: Path = root.resolve()
    return filed.relative_to(top).as_posix() if filed.is_relative_to(top) else str(filed)


@script_step(FILE_IN_VAULT)
async def file_in_vault(run: StepRun) -> Completion:
    """File the Epic's TRD and its Stories' specs in the vault, record where, and commit them.

    Returns:
        The filed paths, relative to the project root.

    """
    enter_phase(run.context, run.agents.emit, FINISH_PHASE, FILE_IN_VAULT)
    filings: list[_Filing] = _filings(run)
    for filing in filings:
        _copy(filing)
    root: Path = project_root()
    metadata: dict[str, dict[str, str]] = {}
    for filing in filings:
        metadata.setdefault(filing.bead, {})[filing.key] = _recorded(filing.destination, root)
    port = beadgraph.bd_port(Path(check_type(run.context.args[KEYS.KEY_BEADS_REPO_PATH], str)))
    for bead, pairs in metadata.items():
        await run.tools.beads(FINISH_PHASE, port.update, bead, BeadChange(set_metadata=pairs))
    if filings:
        run.tools.portfolio(
            FINISH_PHASE,
            commit_paths,
            env_path(env.Var.DOCS_ROOT),
            [filing.destination for filing in filings],
            f"docs(sdlc): file the accepted specs and TRD of {run.bead}",
        )
    filed: list[JsonValue] = [_recorded(filing.destination, root) for filing in filings]
    return Completion(artifacts=(value_artifact(FILED, filed),))
