"""``correction.design``: decide the missing or wrong design facts, and prepare their exact text.

The solutions architect decides the facts and their homes. The architecture's maintainer then
writes the edits of those homes only (``correction_review``). No document is changed here, and
no requirements document or section 2 can be a home.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

import strictschema
from matrix_contract import EntryId, MatrixError
from matrixstore import Matrix
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import AgentLaunch, Completion, NewStep, StepGroup, StepRun, file_artifact
from orchestrator.core.models import StepError
from orchestrator.flows.architecture_files import ARCHITECT, MAINTAINER
from orchestrator.flows.correction_matrix import Element, add_elements
from orchestrator.flows.correction_resolve import SCOPE
from orchestrator.flows.correction_review import first_text
from orchestrator.flows.correction_state import (
    DECISION,
    DESIGN,
    PROBLEM,
    problem_file,
    read_facts,
    record_file,
    work_folder,
)
from orchestrator.flows.correction_text import SCHEMAS, Draft, documents, save_places

if TYPE_CHECKING:
    from step_journal_contract import StepPlan

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import OutputValidator

DESIGN_SCHEMA: Final[Path] = SCHEMAS / "correction-design.schema.json"
HOMES: Final = "correction.homes"
HOME_FOLDERS: Final = ("arc42", "detailed")
CONSTRAINTS: Final = ("arc42", "02-architecture-constraints")
DOCUMENT_SUFFIX: Final = ".md"


class Source(TypedDict):
    """Exact text of a file."""

    path: str
    text: str


class Fact(TypedDict):
    """What the check and the next step read of a decided fact."""

    document: str
    matrixId: str | None
    sources: list[Source]


class Decision(TypedDict):
    """What the check and the next step read of a correction's design."""

    facts: list[Fact]
    alreadyStated: list[Source]
    addedElements: list[Element]
    refused: str | None


def is_home(file: Path, architecture: Path) -> bool:
    """Tell whether a correction may write a design document.

    Args:
        file: The document, which need not exist.
        architecture: The architecture root.

    Returns:
        True for a Markdown document under arc42 or detailed, and never for one in section 2.

    """
    root: Path = architecture.resolve()
    found: Path = file.resolve()
    inside: bool = any(found.is_relative_to(root / name) for name in HOME_FOLDERS)
    return inside and found.suffix == DOCUMENT_SUFFIX and not found.is_relative_to(root.joinpath(*CONSTRAINTS))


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


def design(run: StepRun) -> Completion:
    """Start the decision of the facts a correction needs.

    Returns:
        The solutions architect's step.

    Raises:
        StepError: The wrong text is in a document no correction may change.

    """
    stated: tuple[Path, str] | None = wrong_text(corrections.read(record_file(run)))
    if stated is not None and not is_home(stated[0], read_facts(run.tools, DESIGN).architecture):
        raise StepError(DESIGN, OTHER_CAUSE, (f"only its owner changes {stated[0]}",))
    step: StepPlan = {
        "description": "Decide the design facts this correction needs",
        "purpose": "The text states only decided facts",
        "agent": ARCHITECT,
        "inputs": [],
    }
    return Completion(add=(StepGroup((NewStep(step, {"scope": run.params()["scope"]}),)),))


def _unquoted(sources: list[Source]) -> list[str]:
    return [
        f"{row['path']} does not hold this exact text: {row['text']}"
        for row in sources
        if not Path(row["path"]).is_file() or row["text"] not in Path(row["path"]).read_text(encoding="utf-8")
    ]


def _unknown(decision: Decision, facts: Facts) -> list[str]:
    """Check the matrix entries a decision names.

    Returns:
        Each added element that already exists, and each entry that neither exists nor is added.

    """
    added: set[str] = {row["id"] for row in decision["addedElements"]}
    named: set[str] = {row["matrixId"] for row in decision["facts"] if row["matrixId"] is not None}
    named |= {name for row in decision["addedElements"] for name in (row["stack"], *row["publishedBy"])}
    existing: set[str] = {name for name in added | named if facts.matrix.find(EntryId(name)) is not None}
    return [
        *(f"{name} is already in the matrix, so it is no added element" for name in sorted(added & existing)),
        *(f"{name} is in neither the matrix nor addedElements" for name in sorted(named - existing - added)),
    ]


def _refused(elements: list[Element], facts: Facts) -> list[str]:
    """Add a design's elements to a copy of the matrix.

    Returns:
        Why the matrix refuses them; empty when it does not.

    """
    try:
        add_elements(Matrix(facts.matrix.document()), elements)
    except MatrixError as error:
        return [str(error)]
    return []


def design_check(facts: Facts) -> OutputValidator:
    """Build the check of a correction's design: its contract, homes, sources and matrix entries.

    Args:
        facts: The matrix and the architecture.

    Returns:
        A check that raises ``ValueError``, or ``jsonschema.ValidationError``; both send the
        session to its one correction.

    """

    def check(path: Path) -> dict[str, JsonValue]:
        document: dict[str, JsonValue] = strict_json(path)
        strictschema.validate(document, strict_json(DESIGN_SCHEMA), location=DESIGN_SCHEMA)
        decision: Decision = read_decision(document)
        stated: bool = bool(decision["facts"] or decision["alreadyStated"])
        problems: list[str] = [
            f"{row['document']} is no document a correction may write"
            for row in decision["facts"]
            if not is_home(Path(row["document"]), facts.architecture)
        ]
        problems.extend(
            _unquoted([*decision["alreadyStated"], *(row for fact in decision["facts"] for row in fact["sources"])]),
        )
        unknown: list[str] = _unknown(decision, facts)
        problems.extend(unknown or _refused(decision["addedElements"], facts))
        if stated == (decision["refused"] is not None):
            problems.append("state the facts or where they are already stated, or else why you refuse")
        if problems:
            message: str = "; ".join(problems)
            raise ValueError(message)
        return document

    return check


def read_decision(document: dict[str, JsonValue]) -> Decision:
    """Read what later steps need of a correction's design.

    Args:
        document: The design, already checked against its contract.

    Returns:
        The decision.

    """

    def only(name: str, kind: type[Fact | Element]) -> list[dict[str, JsonValue]]:
        rows: list[dict[str, JsonValue]] = check_type(document[name], list[dict[str, JsonValue]])
        return [{key: row[key] for key in kind.__annotations__} for row in rows]

    return check_type(
        {
            "facts": only("facts", Fact),
            "alreadyStated": document["alreadyStated"],
            "addedElements": only("addedElements", Element),
            "refused": document["refused"],
        },
        Decision,
    )


def architect(run: StepRun) -> AgentLaunch:
    """Build the session that decides the facts a correction needs.

    Returns:
        The launch, whose result plans the step that finds the homes.

    """
    scope: JsonValue = run.params()["scope"]
    problem: Path = problem_file(run, corrections.read(record_file(run)))
    facts: Facts = read_facts(run.tools, ARCHITECT)

    def accept(_: StepRun, output: Path) -> Completion:
        step: StepPlan = {
            "description": "Find the homes of the decided facts",
            "purpose": "Only the facts' own homes are written",
            "script": HOMES,
        }
        return Completion(
            artifacts=(file_artifact(DECISION, output),),
            add=(StepGroup((NewStep(step, {"decision": str(output), "problem": str(problem)}),)),),
        )

    return AgentLaunch(
        output=work_folder(run) / "design" / "decision.json",
        validate=design_check(facts),
        outcome="The decided design facts this correction needs, each with its one home.",
        accept=accept,
        request="Correct one design fact: decide only what this correction record needs",
        files=((PROBLEM, problem), *(((SCOPE, Path(scope)),) if isinstance(scope, str) else ())),
    )


def homes(run: StepRun) -> Completion:
    """Save the homes of the decided facts as the only places the maintainer may edit.

    Returns:
        The maintainer's step; nothing when every fact is already stated and no text is wrong.

    Raises:
        StepError: The architect refused to decide, with its reason.

    """
    decided: str = check_type(run.params()["decision"], str)
    decision: Decision = read_decision(strict_json(Path(decided)))
    if decision["refused"] is not None:
        raise StepError(DESIGN, OTHER_CAUSE, (decision["refused"],))
    stated: tuple[Path, str] | None = wrong_text(corrections.read(record_file(run)))
    wrong: str | None = None if stated is None else stated[1]
    known: list[Path] = [] if stated is None else [stated[0]]
    named: list[Path] = list(dict.fromkeys([*known, *(Path(row["document"]).resolve() for row in decision["facts"])]))
    if not named:
        return Completion()
    drafts: list[Draft] = [
        *documents([file for file in named if file.is_file()], wrong, frozenset(known)),
        *(Draft(str(file), (str(file),), None, must_change=False) for file in named if not file.is_file()),
    ]
    places: Path = save_places(work_folder(run) / "design", drafts)
    files: dict[str, str] = {DECISION: decided, PROBLEM: check_type(run.params()["problem"], str)}
    return Completion(add=(StepGroup((first_text("design", MAINTAINER, places, wrong, files),)),))


def attach(registry: Registry) -> None:
    """Register the design's steps.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(DESIGN)(design)
    registry.agent_step(ARCHITECT)(architect)
    registry.script_step(HOMES)(homes)
