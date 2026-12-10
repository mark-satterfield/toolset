"""``correction.design``: decide the missing or wrong design facts, and prepare their exact text.

The solutions architect decides the facts and their homes. The architecture's maintainer then
writes the edits of those homes only (``correction_review``). No document is changed here, and
no requirements document or section 2 can be a home.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

import strictschema
from matrix_contract import KIND_STACK, EntryId, MatrixError
from matrixstore import Matrix, as_entry_id, kind_of
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue
from orchestrator.core.journal_steps import AgentLaunch, Completion, NewStep, StepGroup, StepRun, file_artifact
from orchestrator.core.models import StepError
from orchestrator.flows import correction_architecture
from orchestrator.flows.architecture_files import ARCHITECT, MAINTAINER
from orchestrator.flows.correction_copies import wrong_text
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
from orchestrator.flows.repo_scoping import repository_name
from orchestrator.flows.repository_creation import existing_path, inventory_row

if TYPE_CHECKING:
    from step_journal_contract import StepPlan

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.core.journal_registry import Registry
    from orchestrator.core.models import OutputValidator
    from orchestrator.core.tools import Tools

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
    heading: str
    matrixId: str | None
    sources: list[Source]


class Home(TypedDict):
    """A document and its heading line."""

    path: str
    heading: str


class Replaced(TypedDict):
    """Specification text that asks for an output the design does not need, and what decides otherwise."""

    file: str
    wrongText: str
    reason: str
    authority: Home


class Decision(TypedDict):
    """What the check and the next step read of a correction's design."""

    facts: list[Fact]
    alreadyStated: list[Source]
    addedElements: list[Element]
    replacedTexts: list[Replaced]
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


def _planned(elements: list[Element], facts: Facts) -> Matrix | MatrixError:
    """Add a design's elements to a copy of the matrix.

    Returns:
        The copy; why the matrix refuses them when it does.

    """
    planned: Matrix = Matrix(facts.matrix.document())
    try:
        add_elements(planned, elements)
    except MatrixError as error:
        return error
    return planned


def _appless(elements: list[Element], planned: Matrix, tools: Tools) -> list[str]:
    """Check that each added stack whose repository does not exist states the app it is created in.

    Args:
        elements: The elements the design adds.
        planned: The matrix with them added (:func:`_planned`).
        tools: The command boundary, which reads the repository inventory.

    Returns:
        Each such stack that states no app, and why the repository of one cannot be named.

    """
    stacks: list[str] = [
        row["id"]
        for row in elements
        if kind_of(as_entry_id(row["id"])) == KIND_STACK and not str(row.get("app", "")).strip()
    ]
    problems: list[str] = []
    for stack in stacks:
        try:
            name: str = repository_name(planned, as_entry_id(stack))
        except ValueError as error:
            problems.append(str(error))
            continue
        if existing_path(inventory_row(tools, name)) is None:
            problems.append(f"{stack} is a new stack whose repository does not exist: state the app it is created in")
    return problems


def _unfounded(decision: Decision, record: Correction, facts: Facts) -> list[str]:
    """Check the texts a decision says ask for an output the design does not need.

    Returns:
        Why such a text cannot be corrected, and each authority that will not exist.

    """
    rows: list[Replaced] = decision["replacedTexts"]
    if not rows:
        return []
    homes: set[tuple[Path, str]] = {(Path(row["document"]).resolve(), row["heading"]) for row in decision["facts"]}
    owners: Owners = Owners(facts)
    foreign: list[str] = [row["file"] for row in rows if owners.specification_epic(Path(row["file"])) is None]
    proofs: list[tuple[Path, str]] = [
        (Path(row["authority"]["path"]).resolve(), row["authority"]["heading"]) for row in rows
    ]
    absent: list[tuple[Path, str]] = [
        (file, heading)
        for file, heading in proofs
        if (file, heading) not in homes
        and not (file.is_file() and heading in file.read_text(encoding="utf-8").splitlines())
    ]
    return [
        *(["replacedTexts is only for missing work"] if record["kind"] == "wrong-spec" else []),
        *(["replacedTexts and addedElements cannot both be given"] if decision["addedElements"] else []),
        *(f"{file} is no Epic's specification document" for file in foreign),
        *_unquoted([{"path": row["file"], "text": row["wrongText"]} for row in rows]),
        *(f"{file} has no heading {heading!r}, and no fact adds it" for file, heading in absent),
    ]


def design_check(facts: Facts, record: Correction, tools: Tools) -> OutputValidator:
    """Build the check of a correction's design: its contract, homes, sources, matrix entries and replaced texts.

    Args:
        facts: The matrix and the architecture.
        record: The record the design is for.
        tools: The command boundary, which reads whether a new stack's repository exists.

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
        problems.extend(_unfounded(decision, record, facts))
        unknown: list[str] = _unknown(decision, facts)
        planned: Matrix | MatrixError = _planned(decision["addedElements"], facts)
        if isinstance(planned, MatrixError):
            problems.extend(unknown or [str(planned)])
        else:
            problems.extend([*unknown, *_appless(decision["addedElements"], planned, tools)])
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
        return [{key: row[key] for key in kind.__annotations__ if key in row} for row in rows]

    return check_type(
        {
            "facts": only("facts", Fact),
            "alreadyStated": document["alreadyStated"],
            "addedElements": only("addedElements", Element),
            "replacedTexts": document["replacedTexts"],
            "refused": document["refused"],
        },
        Decision,
    )


def architect(run: StepRun) -> AgentLaunch:
    """Build the session that decides the facts a correction needs, or corrects an ``architecture`` record.

    Returns:
        The launch, whose result plans the step that finds the homes; for the step
        ``correction_architecture.fix_step`` plans, that module's launch (``correction_architecture.fix``).

    """
    if run.step["description"] == correction_architecture.FIX_DESCRIPTION:
        return correction_architecture.fix(run)
    scope: JsonValue = run.params()["scope"]
    record: Correction = corrections.read(record_file(run))
    problem: Path = problem_file(run, record)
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
        validate=design_check(facts, record, run.tools),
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
