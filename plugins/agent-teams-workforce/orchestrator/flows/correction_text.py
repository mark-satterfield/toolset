"""The exact text edits of a correction: the places they may change, what they give, and their check.

A place is one text with its copies: a document and every file that holds the same bytes, or one
field of a bead. Its original is saved in the correction's work folder. An edit names a place and
text found in its original exactly once, so applying it is one exact replacement in every copy,
or none. Nothing here changes a document or a bead.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import jsonschema
import strictschema
from regression import criteria_ids
from typeguard import check_type

from orchestrator.core.agents import strict_json
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.flows.elaboration_files import CRITERIA, DATA_MODEL, SPEC
from orchestrator.flows.spec_authoring import document_checker

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from orchestrator.core.corrections import Facts
    from orchestrator.core.models import OutputValidator

SCHEMAS: Final[Path] = Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas"
TEXT_SCHEMA: Final[Path] = SCHEMAS / "correction-text.schema.json"
PLACES_FILE: Final = "places.json"
ORIGINALS: Final = "originals"
STATE_LINE: Final = "lifecycle_state:"
CRITERIA_SUFFIX: Final = ".criteria.md"
DATA_MODEL_SUFFIX: Final = ".data-model.md"
SPECIFICATION_PREFIX: Final = "spec-"
DOCUMENT_ERRORS: Final = (ValueError, LookupError, jsonschema.ValidationError)
"""What a scripted document check raises for a document it refuses."""


class Place(TypedDict):
    """One text a correction may change, as the places file states it."""

    place: str
    paths: list[str]
    original: str
    before: str | None
    mustChange: bool


class Change(TypedDict):
    """One exact replacement in one place."""

    place: str
    oldText: str
    newText: str


class NewDocument(TypedDict):
    """A document that does not exist yet."""

    place: str
    content: str


class AlreadyCorrect(TypedDict):
    """A place that needs no change, with the text that proves it."""

    place: str
    text: str


class Text(TypedDict):
    """The edits of one correction."""

    changes: list[Change]
    newDocuments: list[NewDocument]
    alreadyCorrect: list[AlreadyCorrect]
    summary: str


@dataclass(frozen=True)
class Draft:
    """One place before it is saved.

    Attributes:
        place: A document's absolute path, or ``<bead id>#<field>``.
        paths: Every file with this text; empty for a bead's field.
        content: The text; None for a document that does not exist yet.
        must_change: Whether the text is known to be wrong, so it cannot be already correct.

    """

    place: str
    paths: tuple[str, ...]
    content: str | None
    must_change: bool


def documents(files: Sequence[Path], wrong: str | None, stated: frozenset[Path]) -> list[Draft]:
    """Make one place of each distinct text among some documents.

    Args:
        files: The existing documents, in order. The first with a text names its place.
        wrong: The wrong text, for a correction of one.
        stated: The document the record names, and its copies: where they hold the wrong text it
            must change. Another document can hold the same words about something else.

    Returns:
        The places. Documents with the same text are one place, so their copies stay the same.

    """
    grouped: dict[str, list[Path]] = {}
    for file in files:
        grouped.setdefault(file.read_text(encoding="utf-8"), []).append(file)
    return [
        Draft(
            str(held[0]),
            tuple(str(file) for file in held),
            content,
            wrong is not None and wrong in content and not stated.isdisjoint(held),
        )
        for content, held in grouped.items()
    ]


def save_places(folder: Path, drafts: Sequence[Draft]) -> Path:
    """Save each place's original, and the file that lists the places.

    Args:
        folder: The folder of this part of the correction.
        drafts: The places.

    Returns:
        The places file.

    """
    originals: Path = folder / ORIGINALS
    if originals.exists():
        shutil.rmtree(originals)
    originals.mkdir(parents=True)
    places: list[Place] = []
    for number, draft in enumerate(drafts):
        original: Path = originals / f"{number}-{Path(draft.place).name}"
        original.write_text(draft.content or "", encoding="utf-8")
        before: str | None = (
            None if draft.content is None else hashlib.sha256(draft.content.encode("utf-8")).hexdigest()
        )
        places.append({
            "place": draft.place,
            "paths": list(draft.paths),
            "original": str(original),
            "before": before,
            "mustChange": draft.must_change,
        })
    path: Path = folder / PLACES_FILE
    write_json(path, {"places": json_object({"places": places})["places"]})
    return path


def read_places(path: Path) -> dict[str, Place]:
    """Read a places file.

    Returns:
        Each place by its name.

    """
    held: list[Place] = check_type(strict_json(path)["places"], list[Place])
    return {place["place"]: place for place in held}


def read_text(path: Path) -> Text:
    """Read a correction's text against its contract.

    A file that does not fit its contract raises ``jsonschema.ValidationError``.

    Returns:
        The edits.

    """
    document: dict[str, JsonValue] = strict_json(path)
    strictschema.validate(document, strict_json(TEXT_SCHEMA), location=TEXT_SCHEMA)
    return check_type(document, Text)


def replaced(original: str, changes: Sequence[Change]) -> str:
    """Make every replacement at once, each found in the original.

    Args:
        original: The text before the correction.
        changes: Its replacements.

    Returns:
        The text after it.

    Raises:
        ValueError: A replacement changes nothing, its old text is not there exactly once, or two
            replacements overlap.

    """
    unfit: list[str] = [
        row["oldText"] for row in changes if row["oldText"] == row["newText"] or original.count(row["oldText"]) != 1
    ]
    if unfit:
        message: str = f"each oldText is found exactly once and differs from its newText; not so for {unfit}"
        raise ValueError(message)
    ordered: list[Change] = sorted(changes, key=lambda row: original.index(row["oldText"]))
    parts: list[str] = []
    end: int = 0
    for row in ordered:
        start: int = original.index(row["oldText"])
        if start < end:
            message = f"two changes overlap at {row['oldText']!r}"
            raise ValueError(message)
        parts.extend((original[end:start], row["newText"]))
        end = start + len(row["oldText"])
    return "".join((*parts, original[end:]))


def proposed(text: Text, places: Mapping[str, Place]) -> dict[str, str]:
    """Work out what each place says after the correction.

    Args:
        text: The edits.
        places: The places.

    Returns:
        The text of every place, changed or not, by its name.

    Raises:
        ValueError: An edit names no place, or the wrong kind of place, or does not fit its original.

    """
    changed: set[str] = {row["place"] for row in text["changes"]}
    created: dict[str, str] = {row["place"]: row["content"] for row in text["newDocuments"]}
    existing: set[str] = {name for name, place in places.items() if place["before"] is not None}
    misplaced: set[str] = (changed - existing) | (set(created) - (set(places) - existing))
    if misplaced or len(created) != len(text["newDocuments"]):
        message: str = f"a change names a place that exists, and a new document one that does not: {sorted(misplaced)}"
        raise ValueError(message)
    found: dict[str, str] = {}
    for name, place in places.items():
        original: str = Path(place["original"]).read_text(encoding="utf-8")
        changes: list[Change] = [row for row in text["changes"] if row["place"] == name]
        found[name] = created.get(name) or replaced(original, changes)
    return found


def _uncovered(text: Text, places: Mapping[str, Place]) -> list[str]:
    """Check that every place has its edits, or the text that proves it needs none.

    Returns:
        What is wrong with each place that has neither, both, or a proof it does not hold.

    """
    edited: set[str] = {row["place"] for row in text["changes"]} | {row["place"] for row in text["newDocuments"]}
    proofs: list[AlreadyCorrect] = text["alreadyCorrect"]
    unproved: list[str] = [
        f"{row['place']} cannot be already correct: the text is not in it, or it holds the wrong text"
        for row in proofs
        if row["place"] not in places
        or places[row["place"]]["mustChange"]
        or row["text"] not in Path(places[row["place"]]["original"]).read_text(encoding="utf-8")
    ]
    proved: set[str] = {row["place"] for row in proofs}
    return unproved + [
        f"{name} needs either its edits or one proof that it is already correct"
        for name in sorted(set(places) | edited | proved)
        if (name in edited) == (name in proved)
    ]


def _is_json(content: str) -> bool:
    try:
        json.loads(content)
    except ValueError:
        return False
    return True


def _state_lines(content: str) -> list[str]:
    return [line for line in content.splitlines() if line.startswith(STATE_LINE)]


def _document_name(name: str) -> str | None:
    """Tell which of a Story's specification documents a file is.

    Returns:
        Its artifact name; None for any other document.

    """
    if not name.startswith(SPECIFICATION_PREFIX):
        return None
    if name.endswith(CRITERIA_SUFFIX):
        return CRITERIA
    return DATA_MODEL if name.endswith(DATA_MODEL_SUFFIX) else SPEC


def _accepted(name: str, path: Path, facts: Facts) -> str | None:
    """Run a specification document's own scripted check.

    Returns:
        Why it refuses the document; None when it does not.

    """
    try:
        document_checker(name, None, facts.matrix, facts.architecture)(path)
    except DOCUMENT_ERRORS as error:
        return str(error)
    return None


def _criteria_problems(place: Place, before: str, content: str, *, adds: bool) -> list[str]:
    """Check that a criteria document keeps every criterion's id, and gains one when text is added.

    Returns:
        What is wrong with it.

    """
    old: set[str] = criteria_ids(before)
    new: set[str] = criteria_ids(content)
    if adds and not old < new:
        return [f"{place['place']}: an addition keeps the id of every criterion and adds at least one"]
    if not adds and old != new:
        return [f"{place['place']}: a correction keeps the id of every criterion"]
    return []


def _broken(place: Place, content: str, facts: Facts, folder: Path, *, adds: bool) -> list[str]:
    """Find what an edit breaks in a place that was right before it.

    A problem the original already has is no reason to refuse a correction of other text. A
    document that does not exist yet has no original, so its own check must pass.

    Returns:
        Each problem.

    """
    original: Path = Path(place["original"])
    before: str = original.read_text(encoding="utf-8")
    problems: list[str] = []
    if place["before"] is not None and _state_lines(before) != _state_lines(content):
        problems.append(f"{place['place']}: its lifecycle_state must stay as it is")
    if _is_json(before) and not _is_json(content):
        problems.append(f"{place['place']}: it must stay a JSON document")
    name: str | None = _document_name(Path(place["place"]).name)
    if name is None:
        return problems
    if name == CRITERIA:
        problems.extend(_criteria_problems(place, before, content, adds=adds))
    after: Path = folder / Path(place["place"]).name
    after.write_text(content, encoding="utf-8")
    refused: str | None = _accepted(name, after, facts)
    if refused is not None and (place["before"] is None or _accepted(name, original, facts) is None):
        problems.append(refused)
    return problems


def text_check(places_file: Path, wrong: str | None, facts: Facts) -> OutputValidator:
    """Build the check of a correction's text.

    Args:
        places_file: The places the text may change; it covers each of them.
        wrong: The wrong text, which no changed place may still hold; None for a fact that is missing.
        facts: The matrix and the architecture that a specification document's own check reads.

    Returns:
        A check that raises ``ValueError``, or ``jsonschema.ValidationError``; both send the
        session to its one correction.

    """
    places: dict[str, Place] = read_places(places_file)
    adds: bool = wrong is None

    def check(path: Path) -> None:
        text: Text = read_text(path)
        contents: dict[str, str] = proposed(text, places)
        edited: set[str] = {row["place"] for row in (*text["changes"], *text["newDocuments"])}
        folder: Path = places_file.parent / "checked"
        folder.mkdir(exist_ok=True)
        problems: list[str] = _uncovered(text, places)
        problems.extend(
            f"{name} still holds the wrong text" for name in sorted(edited) if wrong and wrong in contents[name]
        )
        problems.extend(
            f"{row['place']}: an addition to a specification document keeps the text it is added to: {row['oldText']}"
            for row in text["changes"]
            if adds and _document_name(Path(row["place"]).name) is not None and row["oldText"] not in row["newText"]
        )
        problems.extend(
            problem
            for name in sorted(edited)
            for problem in _broken(places[name], contents[name], facts, folder, adds=adds)
        )
        if problems:
            message: str = "; ".join(problems)
            raise ValueError(message)

    return check
