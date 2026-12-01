"""Write a correction's text, have it reviewed once, and have it corrected at most once.

The design step and the specification step both plan these steps, each with its own author and
its own reviewer. They only prepare files: ``correction.apply`` makes the edits.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypedDict

import strictschema
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object, write_json
from orchestrator.core.journal_steps import AgentLaunch, Completion, NewStep, StepGroup, StepRun, file_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows.architecture_files import MAINTAINER
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_matrix import PLANNED_FOLDER, Element, planned
from orchestrator.flows.correction_state import DECISION, read_facts, record_file, work_folder
from orchestrator.flows.correction_text import SCHEMAS, proposed, read_places, read_text, text_check
from orchestrator.flows.elaboration_files import AUTHOR_CONTRACTS, AUTHOR_DATA_MODEL, REVIEWER

if TYPE_CHECKING:
    from matrixstore import Matrix
    from step_journal_contract import StepPlan

    from orchestrator.core.corrections import Facts
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import OutputValidator

REVIEW_SCHEMA: Final[Path] = SCHEMAS / "correction-review.schema.json"
DESIGN_REVIEWER: Final = "architecture-conformance-reviewer"
SETTLE: Final = "correction.settle"
REJECTED_FILE: Final = "rejected.json"
REJECTED: Final = "earlier rejected text"
PLACES: Final = "places"
TEXT: Final = "text"
REVIEW: Final = "review"

type Part = Literal["design", "specification"]
REVIEWERS: Final[dict[Part, str]] = {"design": DESIGN_REVIEWER, "specification": REVIEWER}


class Round(TypedDict):
    """What each of these steps is handed: the part, its author, its places and its input files."""

    part: Part
    author: str
    places: str
    wrong: str | None
    files: dict[str, str]
    text: str | None
    review: str | None


class Finding(TypedDict):
    """One finding of the review."""

    place: str
    text: str
    problem: str
    doneWhen: str
    contradictsAuthority: bool


def text_name(part: Part) -> str:
    """Name the artifact of a part's settled text.

    Args:
        part: The part of the correction.

    Returns:
        The name; its places file has the name ``places_name`` gives.

    """
    return f"{part} text"


def places_name(part: Part) -> str:
    """Name the artifact of a part's places file.

    Args:
        part: The part of the correction.

    Returns:
        The name.

    """
    return f"{part} places"


def first_text(part: Part, author: str, places: Path, wrong: str | None, files: dict[str, str]) -> NewStep:
    """Plan the session that writes a part's text; its review and the rest follow from it.

    Args:
        part: The part of the correction.
        author: The agent that owns the documents.
        places: The places file.
        wrong: The wrong text, when the correction is of one.
        files: What else the author and the reviewer work from, by label.

    Returns:
        The step.

    """
    return _author_step({
        "part": part,
        "author": author,
        "places": str(places),
        "wrong": wrong,
        "files": files,
        "text": None,
        "review": None,
    })


def _author_step(held: Round) -> NewStep:
    step: StepPlan = {
        "description": f"Write the {held['part']} text"
        if held["review"] is None
        else f"Correct the {held['part']} text",
        "purpose": "Every place says what its authority says",
        "agent": held["author"],
        "inputs": [],
    }
    return NewStep(step, json_object(dict(held)))


def _round(run: StepRun) -> Round:
    return check_type(dict(run.params()), Round)


def _files(held: Round) -> tuple[tuple[str, Path], ...]:
    """List the files a session works from.

    Returns:
        Each label and path: the part's own files, its places, and its text and review so far.

    """
    named: dict[str, str | None] = {
        **held["files"],
        PLACES: held["places"],
        TEXT: held["text"],
        REVIEW: held["review"],
    }
    return tuple((label, Path(path)) for label, path in named.items() if path is not None)


def settled_text(run: StepRun, part: Part) -> dict[str, str]:
    """Read what a part's places say after its settled text.

    Args:
        run: A step after the part.
        part: The part.

    Returns:
        The text of each place; empty when the part has no settled text.

    """
    text, places = latest(run, text_name(part)), latest(run, places_name(part))
    if not isinstance(text, str) or not isinstance(places, str):
        return {}
    return proposed(read_text(Path(text)), read_places(Path(places)))


def planned_documents(run: StepRun, facts: Facts) -> dict[str, str]:
    """Name each design document as its correction will leave it, for sessions that cite its new headings.

    Args:
        run: A step of the specification part.
        facts: The tracker and the matrix now.

    Returns:
        Each proposed document's file, by a label that names the document.

    """
    planned_facts(run, facts)
    root: Path = facts.architecture.resolve()
    folder: Path = work_folder(run) / "specification" / PLANNED_FOLDER
    names: list[Path] = [Path(place).relative_to(root) for place in settled_text(run, "design")]
    return {f"proposed design document {name}": str(folder / name) for name in names}


def planned_facts(run: StepRun, facts: Facts) -> Facts:
    """Read a correction's facts as they will be once its settled design is applied.

    Args:
        run: A step of the specification part.
        facts: The tracker and the matrix now.

    Returns:
        The facts, with the matrix ``correction_matrix.planned`` gives.

    """
    decided: JsonValue = latest(run, DECISION)
    added: list[Element] = (
        check_type(strict_json(Path(decided))["addedElements"], list[Element]) if isinstance(decided, str) else []
    )
    root: Path = facts.architecture.resolve()
    texts: dict[str, str] = {
        str(Path(name).relative_to(root)): said for name, said in settled_text(run, "design").items()
    }
    folder: Path = work_folder(run) / "specification"
    matrix: Matrix = run.tools.portfolio(run.step["description"], planned, facts.matrix, added, texts, folder)
    return replace(facts, matrix=matrix)


def author(run: StepRun) -> AgentLaunch:
    """Build the session that writes a part's text, or corrects it once after its review.

    Returns:
        The launch; its output is checked against the places, and nothing else is written.

    """
    held: Round = _round(run)
    corrects: bool = held["review"] is not None
    places: Path = Path(held["places"])
    rejected: Path = places.parent / REJECTED_FILE
    now: Facts = read_facts(run.tools, run.step["description"])
    facts: Facts = now if held["part"] == "design" else planned_facts(run, now)
    earlier: tuple[tuple[str, Path], ...] = ((REJECTED, rejected),) if rejected.is_file() else ()

    def accept(_: StepRun, output: Path) -> Completion:
        after: Round = {**held, "text": str(output)}
        settle: StepPlan = {"description": SETTLE, "purpose": "Wrong text never replaces wrong text", "script": SETTLE}
        review: StepPlan = {
            "description": f"Review the {held['part']} text",
            "purpose": "The text is checked once by an agent that did not write it",
            "agent": REVIEWERS[held["part"]],
            "inputs": [],
        }
        return Completion(add=(StepGroup((NewStep(settle if corrects else review, json_object(dict(after))),)),))

    return AgentLaunch(
        output=places.parent / ("corrected-text.json" if corrects else "text.json"),
        validate=text_check(places, held["wrong"], facts),
        outcome="The exact edits that make every place in the places file correct.",
        accept=accept,
        request=(
            "Correct your text for every finding of its review, and return all of its edits"
            if corrects
            else "Write the exact text of this correction. Edit no document: the flow applies your edits"
        ),
        files=(*_files(held), *earlier),
    )


def review_check(held: Round) -> OutputValidator:
    """Build the check of a review: its contract, and that each finding quotes the proposed text.

    Args:
        held: The round under review.

    Returns:
        A check that raises ``ValueError``, or ``jsonschema.ValidationError``; both send the
        session to its one correction.

    """
    contents: dict[str, str] = _contents(held)

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        strictschema.validate(document, strict_json(REVIEW_SCHEMA), location=REVIEW_SCHEMA)
        unquoted: list[str] = [
            f"{row['place']}: its proposed text does not hold {row['text']!r}"
            for row in _findings(path)
            if row["text"] not in contents.get(row["place"], "")
        ]
        if unquoted:
            message: str = "; ".join(unquoted)
            raise ValueError(message)
        return document

    return check


def _contents(held: Round) -> dict[str, str]:
    """Work out what each place says after the round's text.

    Returns:
        The texts by place.

    """
    return proposed(read_text(Path(str(held["text"]))), read_places(Path(held["places"])))


def _findings(path: Path) -> list[Finding]:
    return check_type(strict_json(path)["findings"], list[Finding])


def reviewer(run: StepRun) -> AgentLaunch:
    """Build the one review of a part's text.

    Returns:
        The launch; any finding goes to the author once.

    """
    held: Round = _round(run)

    def accept(_: StepRun, output: Path) -> Completion:
        after: Round = {**held, "review": str(output)}
        settle: StepPlan = {"description": SETTLE, "purpose": "Wrong text never replaces wrong text", "script": SETTLE}
        step: NewStep = _author_step(after) if _findings(output) else NewStep(settle, json_object(dict(after)))
        return Completion(add=(StepGroup((step,)),))

    return AgentLaunch(
        output=Path(held["places"]).parent / "review.json",
        validate=review_check(held),
        outcome="Every fault of the correction's text.",
        accept=accept,
        request="Review the text of this correction against what it must state, and nothing else",
        files=_files(held),
    )


def settle(run: StepRun) -> Completion:
    """Accept a part's text, unless it still contradicts its authority after its one correction.

    A finding is open while its quoted text is still in the proposed text. An open finding that is
    no contradiction is recorded, and the correction goes on.

    Returns:
        The settled text and its places file.

    Raises:
        StepError: An open finding says that the text contradicts its authority.

    """
    held: Round = _round(run)
    contents: dict[str, str] = _contents(held)
    reviewed: list[Finding] = _findings(Path(held["review"])) if held["review"] else []
    open_findings: list[Finding] = [row for row in reviewed if row["text"] in contents[row["place"]]]
    wrong: list[Finding] = [row for row in open_findings if row["contradictsAuthority"]]
    if wrong:
        attempt: corrections.Attempt = corrections.read(record_file(run))["attempts"][-1]
        rejected: dict[str, JsonValue] = json_object({
            "attempt": attempt["startedAt"],
            "text": read_text(Path(str(held["text"]))),
            "findings": wrong,
        })
        write_json(Path(held["places"]).parent / REJECTED_FILE, rejected)
        evidence: tuple[str, ...] = tuple(f"{row['place']}: {row['problem']}" for row in wrong)
        raise StepError(SETTLE, OTHER_CAUSE, evidence)
    for row in open_findings:
        record_for_run(
            run,
            str(run.bead),
            kind="contract-finding",
            detail=" ".join(f"{row['place']}: {row['problem']}".split()),
            evidence=(str(held["review"]),),
        )
    return Completion(
        artifacts=(
            file_artifact(text_name(held["part"]), Path(str(held["text"]))),
            file_artifact(places_name(held["part"]), Path(held["places"])),
        ),
    )


def attach(registry: Registry) -> None:
    """Register the authors' and reviewers' sessions, and the step that settles their reviews.

    Args:
        registry: The correction flow's registry.

    """
    registry.agent_step(MAINTAINER, AUTHOR_CONTRACTS, AUTHOR_DATA_MODEL)(author)
    registry.agent_step(DESIGN_REVIEWER, REVIEWER)(reviewer)
    registry.script_step(SETTLE)(settle)
