"""Find every live copy of a wrong text, and tell which files and beads a correction may change.

A copy is a file or a bead field. A saved revision is live while an open Task names it, or when the
record names it. A Tasks file (``tasks-<slug>.json`` in an Epic's artifact folder) is the record the
Task beads were written from: its text lives on in the beads, so a wrong text it names is corrected
in the bead fields that quote it, and the file itself is never a place. Nothing here changes a
document or a bead.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.models import StepError
from orchestrator.flows.correction_state import SPECIFICATION
from orchestrator.flows.correction_text import Draft, documents

if TYPE_CHECKING:
    from collections.abc import Collection

    from orchestrator.core.correction_owner import Owners
    from orchestrator.core.corrections import Correction
    from orchestrator.core.io import JsonValue

QUOTING_FIELDS: Final = ("description", "acceptance_criteria")
QUOTING_METADATA: Final = ("definition_of_done",)
FIELD_SEPARATOR: Final = "#"
REVISIONS_FOLDER: Final = "revisions"
CHANGEABLE_KINDS: Final = frozenset({"story", "task"})
TASKS_FILE: Final = re.compile(r"tasks-[^/]+\.json")
"""The name of an Epic's Tasks file, whose Tasks are beads."""
ARTIFACTS_FOLDER: Final = "artifacts"


def holds(content: str, wrong: str) -> bool:
    """Tell whether a text holds some words, however its lines are broken.

    Args:
        content: The text.
        wrong: The words.

    Returns:
        True when it does.

    """
    return " ".join(wrong.split()) in " ".join(content.split())


def wrong_text(record: Correction) -> tuple[Path, str] | None:
    """Read the document and the text a record says is wrong.

    Args:
        record: The record.

    Returns:
        Both; None when the record is of missing work.

    """
    if record["kind"] != "wrong-spec":
        return None
    need: dict[str, JsonValue] = json_object(record["need"])
    return Path(str(need["file"])).resolve(), str(need["wrongText"])


def tasks_file_epic(file: Path) -> str | None:
    """Name the Epic whose Tasks file a path is.

    Args:
        file: The path.

    Returns:
        The Epic, the name of the artifact folder that holds the file; None when it is no Tasks file.

    """
    if TASKS_FILE.fullmatch(file.name) is None or file.parent.parent.name != ARTIFACTS_FOLDER:
        return None
    return file.parent.name


def quotes(owners: Owners, epics: Collection[str], wrong: str, waiting: Collection[str]) -> list[Draft]:
    """Find the fields of open Tasks and their open Stories that quote a wrong text.

    Args:
        owners: The tracker.
        epics: The Epics whose Tasks are read.
        wrong: The wrong text.
        waiting: The Tasks that wait for the correction. The description of an open one is always a
            place, because it can state the same wrong fact in other words.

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
    stated_by: set[str] = {f"{task}{FIELD_SEPARATOR}{QUOTING_FIELDS[0]}" for task in waiting}
    return [
        Draft(place, (), content, must_change=False)
        for place, content in texts.items()
        if isinstance(content, str) and (holds(content, wrong) or (content.strip() and place in stated_by))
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
        concerned. A Tasks file has no copies: the Epic whose file it is is among those concerned.

    Raises:
        StepError: The record names no document a correction may change, or one that is missing.

    """
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        message: str = f"{record['id']} is of no wrong text"
        raise StepError(SPECIFICATION, OTHER_CAUSE, (message,))
    file, wrong = stated
    tasks_of: str | None = tasks_file_epic(file)
    in_design: bool = file.is_relative_to(owners.facts.architecture.resolve())
    copies: list[Path] = [] if in_design or tasks_of is not None else owners.copies(file, runs)
    if not in_design and tasks_of is None and not copies:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"{file} is no specification document that exists",))
    waiting: set[str | None] = {
        None if found is None else found.id
        for row in record["waiting"]
        if (found := owners.facts.graph.epic_of(row["task"])) is not None
    }
    epics: set[str] = {name for name in (epic, tasks_of, owners.specification_epic(file), *waiting) if name is not None}
    others: set[Path] = {
        copy
        for found in owners.open_specifications(epics)
        if found.is_file() and holds(found.read_text(encoding="utf-8"), wrong)
        for copy in owners.copies(found, runs)
    }
    files: list[Path] = [*copies, *sorted(others - set(copies))]
    return [
        *documents(files, wrong, frozenset(copies)),
        *quotes(owners, epics, wrong, [row["task"] for row in record["waiting"]]),
    ]


def still_wrong(owners: Owners, record: Correction, runs: Path, epic: str) -> bool:
    """Tell whether any live copy still holds a record's wrong text.

    Args:
        owners: The tracker, the matrix and the roots.
        record: The record of the wrong text.
        runs: The folder that holds the step journals' folder.
        epic: The Epic whose correction this is.

    Returns:
        False when the record's document, its copies and the quotes of it are all corrected. A
        Tasks file is no copy: only the beads that quote it count.

    """
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        return False
    file, wrong = stated
    if tasks_file_epic(file) is None and file.is_file() and holds(file.read_text(encoding="utf-8"), wrong):
        return True
    return any(holds(draft.content or "", wrong) for draft in places_of(owners, record, runs, epic))


def live_document(owners: Owners, record: Correction, file: Path) -> bool:
    """Tell whether a correction may still write a specification document.

    Args:
        owners: The tracker and the roots.
        record: The record the correction is of.
        file: The document.

    Returns:
        True for a specification document or a TRD that an Epic holds. One in a ``revisions``
        folder must be named by an open Task of that Epic, or be the record's own document.

    """
    found: Path = file.resolve()
    epic: str | None = owners.specification_epic(found)
    if epic is None:
        return False
    stated: tuple[Path, str] | None = wrong_text(record)
    if REVISIONS_FOLDER not in found.parts or (stated is not None and found == stated[0]):
        return True
    return found in {path.resolve() for path in owners.open_specifications({epic})}


def live_bead(owners: Owners, bead: str) -> bool:
    """Tell whether a correction may still write a bead's text.

    Args:
        owners: The tracker.
        bead: The bead.

    Returns:
        True for an open Story or Task.

    """
    held = owners.facts.graph.beads.get(bead)
    return held is not None and not held.closed and held.kind in CHANGEABLE_KINDS
