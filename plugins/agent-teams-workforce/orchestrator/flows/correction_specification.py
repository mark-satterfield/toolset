"""``correction.specification``: prepare the exact specification text a correction needs.

For missing work, the author adds its text to the documents of the open Story that takes it. For a
wrong text, its owner gets every live copy: the working and filed documents, the revisions
open Tasks name, and each quote in an open Task or its Story. No document or bead is changed
here, and a requirements document is never a place.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import PipelineDefectError, StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_copies import places_of, wrong_text
from orchestrator.flows.correction_design import read_decision
from orchestrator.flows.correction_resolve import SCOPE
from orchestrator.flows.correction_review import first_text, text_name
from orchestrator.flows.correction_state import (
    DECISION,
    PROBLEM,
    SPECIFICATION,
    problem_file,
    read_facts,
    record_file,
    runs_folder,
    work_folder,
)
from orchestrator.flows.correction_story import (
    SPECIFICATIONS,
    STORY,
    StoryChoice,
    needed_entries,
    open_story,
    work_repository,
)
from orchestrator.flows.correction_text import (
    CRITERIA_SUFFIX,
    DATA_MODEL_SUFFIX,
    Draft,
    documents,
    save_places,
)
from orchestrator.flows.elaboration_files import AUTHOR_CONTRACTS, AUTHOR_DATA_MODEL

if TYPE_CHECKING:
    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_registry import Registry
    from orchestrator.flows.correction_matrix import Element


def choose_story(run: StepRun, record: Correction, facts: Facts) -> StoryChoice:
    """Choose where a record's missing work goes.

    Args:
        run: The running step.
        record: The record.
        facts: The tracker and the matrix.

    Returns:
        The choice.

    Raises:
        StepError: No document and no matrix entry names the work's repository.

    """
    decided: JsonValue = latest(run, DECISION)
    added: list[Element] = (
        read_decision(strict_json(Path(decided)))["addedElements"] if isinstance(decided, str) else []
    )
    scope: dict[str, JsonValue] = strict_json(Path(check_type(run.params()["scope"], str)))
    entries: list[str] = needed_entries(record, added, facts)
    stated: str | None = check_type(scope["repository"], str | None)
    repository: str | None = run.tools.portfolio(SPECIFICATION, work_repository, stated, entries, added, facts)
    if repository is None:
        message: str = f"nothing names the repository that builds what {record['id']} needs"
        raise StepError(SPECIFICATION, OTHER_CAUSE, (message,))
    epic: str = str(run.bead)
    source: JsonValue = run.tools.portfolio(
        SPECIFICATION,
        open_story,
        facts,
        epic,
        repository,
        entries,
        runs_folder(run),
    )
    return {
        "epic": epic,
        "repository": repository,
        "entries": entries,
        "source": None if source is None else json_object(source),
    }


def additions(owners: Owners, source: dict[str, JsonValue], runs: Path) -> list[Draft]:
    """List the places that missing text is added to.

    Args:
        owners: The tracker, the matrix and the roots.
        source: The files of the Story that takes the work.
        runs: The folder that holds the step journals' folder.

    Returns:
        Every live copy of the Story's three specification documents. The criteria must change.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    copies: list[Path] = [
        copy
        for name in SPECIFICATIONS
        for copy in (owners.copies(Path(files[name]), runs) or [Path(files[name]).resolve()])
    ]
    drafts: list[Draft] = documents(list(dict.fromkeys(copies)), None, frozenset())
    return [replace(draft, must_change=draft.place.endswith(CRITERIA_SUFFIX)) for draft in drafts]


def _missing_text(run: StepRun, record: Correction) -> Completion:
    """Choose the Story of missing work, and start adding its text.

    Returns:
        The choice, with the step of the author of the contracts and the criteria.

    Raises:
        PipelineDefectError: The work needs a new Story.

    """
    facts: Facts = read_facts(run.tools, SPECIFICATION)
    choice: StoryChoice = choose_story(run, record, facts)
    source: dict[str, JsonValue] | None = choice["source"]
    if source is None:
        unwritten: NotImplementedError = NotImplementedError("the documents of a new Story have no code yet")
        raise PipelineDefectError(SPECIFICATION, unwritten)
    places: Path = save_places(work_folder(run) / "specification", additions(Owners(facts), source, runs_folder(run)))
    held: dict[str, JsonValue] = {name: latest(run, name) for name in (SCOPE, DECISION, text_name("design"))}
    files: dict[str, str] = {PROBLEM: str(problem_file(run, record))}
    files.update({name: check_type(path, str) for name, path in held.items() if path is not None})
    files["repository context"] = check_type(source["files"], dict[str, str])["repository context"]
    return Completion(
        artifacts=(value_artifact(STORY, json_object(dict(choice))),),
        add=(StepGroup((first_text("specification", AUTHOR_CONTRACTS, places, None, files),)),),
    )


def specification(run: StepRun) -> Completion:
    """Save the places of a correction's specification text, and start its author.

    Returns:
        The step of the agent that owns the document; nothing when a wrong design text is in no
        specification. For missing work, see ``_missing_text``.

    """
    record: Correction = corrections.read(record_file(run))
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        return _missing_text(run, record)
    owners: Owners = Owners(read_facts(run.tools, SPECIFICATION))
    drafts: list[Draft] = places_of(owners, record, runs_folder(run), str(run.bead))
    if not drafts:
        return Completion()
    places: Path = save_places(work_folder(run) / "specification", drafts)
    decided: dict[str, JsonValue] = {name: latest(run, name) for name in (DECISION, text_name("design"))}
    files: dict[str, str] = {PROBLEM: str(problem_file(run, record))}
    files.update({name: check_type(path, str) for name, path in decided.items() if path is not None})
    agent: str = AUTHOR_DATA_MODEL if stated[0].name.endswith(DATA_MODEL_SUFFIX) else AUTHOR_CONTRACTS
    return Completion(add=(StepGroup((first_text("specification", agent, places, stated[1], files),)),))


def attach(registry: Registry) -> None:
    """Register the specification's step.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(SPECIFICATION)(specification)
