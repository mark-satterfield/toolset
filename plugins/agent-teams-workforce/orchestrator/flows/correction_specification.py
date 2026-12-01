"""``correction.specification``: prepare the exact specification text a correction needs.

For a wrong text, its owner gets every live copy: the working and filed documents, the revisions
open Tasks name, and each quote in an open Task or its Story. No document or bead is changed
here, and a requirements document is never a place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun
from orchestrator.core.models import PipelineDefectError, StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_design import DECISION, wrong_text
from orchestrator.flows.correction_review import first_text, text_name
from orchestrator.flows.correction_state import (
    PROBLEM,
    REGISTRY,
    SPECIFICATION,
    problem_file,
    read_facts,
    record_file,
    runs_folder,
    work_folder,
)
from orchestrator.flows.correction_text import DATA_MODEL_SUFFIX, Draft, documents, save_places
from orchestrator.flows.elaboration_files import AUTHOR_CONTRACTS, AUTHOR_DATA_MODEL

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from orchestrator.core.corrections import Correction
    from orchestrator.core.io import JsonValue

QUOTING_FIELDS: Final = ("description", "acceptance_criteria")
QUOTING_METADATA: Final = ("definition_of_done",)
FIELD_SEPARATOR: Final = "#"


def quotes(owners: Owners, epics: Collection[str], wrong: str) -> list[Draft]:
    """Find the fields of open Tasks and their open Stories that quote a wrong text.

    Args:
        owners: The tracker.
        epics: The Epics whose Tasks are read.
        wrong: The wrong text.

    Returns:
        One place for each field, named ``<bead id>#<field>``, or ``<bead id>#metadata.<key>``.

    """
    beads = owners.facts.graph.beads
    tasks: list[str] = owners.open_tasks(epics)
    stories: set[str] = {parent for task in tasks if (parent := beads[task].parent) is not None}
    open_stories: list[str] = sorted(story for story in stories if story in beads and not beads[story].closed)
    texts: dict[str, JsonValue] = {}
    for bead in (*tasks, *open_stories):
        held: dict[str, JsonValue] = owners.facts.records.get(bead, {})
        stated: JsonValue = held.get("metadata")
        metadata: dict[str, JsonValue] = stated if isinstance(stated, dict) else {}
        texts.update({f"{bead}{FIELD_SEPARATOR}{name}": held.get(name) for name in QUOTING_FIELDS})
        texts.update({f"{bead}{FIELD_SEPARATOR}metadata.{name}": metadata.get(name) for name in QUOTING_METADATA})
    return [
        Draft(place, (), content, must_change=False)
        for place, content in texts.items()
        if isinstance(content, str) and wrong in content
    ]


def places_of(owners: Owners, record: Correction, runs: Path, epic: str) -> list[Draft]:
    """Find every place a wrong text may have to be corrected in.

    Args:
        owners: The tracker, the matrix and the roots.
        record: The record of the wrong text.
        runs: The folder that holds the step journals' folder.
        epic: The Epic whose correction this is.

    Returns:
        The copies of the record's own document, when it is a specification document, then the
        other specification documents and the bead fields that hold the same words, in the Epics
        concerned.

    Raises:
        StepError: The record names no document a correction may change, or one that is missing.

    """
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        message: str = f"{record['id']} is of no wrong text"
        raise StepError(SPECIFICATION, OTHER_CAUSE, (message,))
    file, wrong = stated
    in_design: bool = file.is_relative_to(owners.facts.architecture.resolve())
    copies: list[Path] = [] if in_design else owners.copies(file, runs)
    if not in_design and not copies:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"{file} is no specification document that exists",))
    waiting: set[str | None] = {
        None if found is None else found.id
        for row in record["waiting"]
        if (found := owners.facts.graph.epic_of(row["task"])) is not None
    }
    epics: set[str] = {name for name in (epic, owners.specification_epic(file), *waiting) if name is not None}
    others: set[Path] = {
        copy
        for found in owners.open_specifications(epics)
        if found.is_file() and wrong in found.read_text(encoding="utf-8")
        for copy in owners.copies(found, runs)
    }
    files: list[Path] = [*copies, *sorted(others - set(copies))]
    return [*documents(files, wrong, frozenset(copies)), *quotes(owners, epics, wrong)]


@REGISTRY.script_step(SPECIFICATION)
def specification(run: StepRun) -> Completion:
    """Save every place of a wrong text, and start its correction.

    Returns:
        The step of the agent that owns the document; nothing when a wrong design text is in no
        specification.

    Raises:
        PipelineDefectError: The record is of missing work.

    """
    record: Correction = corrections.read(record_file(run))
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        unwritten: NotImplementedError = NotImplementedError("the text of missing work has no code yet")
        raise PipelineDefectError(SPECIFICATION, unwritten)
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
