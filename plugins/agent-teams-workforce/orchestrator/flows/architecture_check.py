"""The script step between the architect and the promotion: what code can check, and what is in review.

It runs the matrix check, checks every criterion answer of the architect's result and the Epic's
review log (``log-architecture-review``), holds the result's reach verdicts to the Epic's reach as
the corrected matrix gives it (``matrixtraverse.architecture_review_scope``, the set promotion
approves), and reads from the matrix the documents the Epic reaches that are not effective. It
also holds the architect's filled element checklist (``elementValues``) to the values each element
the Epic adds or changes must state (``matrixchecklist``): a value with no entry, an empty entry,
or a home heading that does not exist or does not state it is a mechanical defect too, while
corrections remain. It then plans what follows by rule: a mechanical defect goes to the agent that
corrects it (the architect, or the architecture maintainer for a decided value its home heading
does not state), a matter the architect could not settle goes to the lead, and otherwise the TRD
write from the architect's decisions when its changes are not yet written (``trd_steps``) and then
the promotion step follow. A matrix problem of another Epic, and a problem of the matrix file left
once the corrections are spent, becomes an ``architecture`` correction record for the Epic whose
architecture corrects it; any other problem left then stops the step. The architect runs the same
checks in its session (``atw-architecture-check``, ``architecture_self_check``). Nothing reviews
the architect's work: the architect reviews and approves its own architecture against the
criteria, and the review log is the record of that review. The step judges nothing and records
nothing in the matrix: every branch is a rule over the matrix, the criteria file, the architect's
result and the review log.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "log-architecture-review" / "scripts"))
from architecture_work_contract import (
    CONCLUSION_UNSETTLED,
    VERDICT_CORRECTED,
    VERDICT_KEPT,
    VERDICT_PRUNED,
    CheckResult,
    validate_write_request,
)
from matrix_contract import (
    KIND_COMPONENT,
    KIND_EPIC,
    KIND_INFRASTRUCTURE,
    KIND_LAYER,
    KIND_REQUIREMENT,
    KIND_SERVICE,
    REL_DRIVES,
    MatrixError,
)
from matrixchecklist import (
    ExpectedValue,
    UnfilledValue,
    expected_values,
    load_checklist,
    sentence,
    skeleton,
    value_problems,
)
from matrixquery import epic_view
from matrixreview import ReviewScope, review_scope
from matrixstore import as_entry_id, file_problems, read_matrix
from matrixtraverse import architecture_review_scope, epic_id, stacks_of
from review_criteria import LEVEL_ARCHITECTURE, LEVEL_TECHNICAL_REQUIREMENT, Criteria, load_criteria
from review_log import ReviewLogError, read_log
from review_log import problems as review_log_problems
from step_journal_contract import STATUS_DONE
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import script_step
from orchestrator.core.journal_steps import (
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
)
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.flows.architecture_files import (
    ARCHITECT,
    ARCHITECTURE_FOLDER,
    ARTIFACT_CHECK,
    CHECK,
    CHECK_DESCRIPTION,
    CHECK_PURPOSE,
    LABEL_SCOPE,
    LEAD,
    MAINTAINER,
    PARAM_REQUEST,
    PROMOTE,
    ArchitectureContext,
    held_file,
    lead_resolved,
    matrix_file,
    read_context,
    read_result,
)
from orchestrator.flows.architecture_index import index_step
from orchestrator.flows.architecture_rounds import value_facts
from orchestrator.flows.spec_review import CRITERIA_FILE
from orchestrator.flows.trd_steps import write_current, write_plan

if TYPE_CHECKING:
    from architecture_work_contract import (
        ArchitectureResult,
        ElementValue,
        FactEntry,
        SourceHeading,
        WriteRequest,
    )
    from matrix_contract import Entry, EntryId, EntryKind
    from matrixquery import EpicView
    from matrixstore import Matrix
    from matrixtraverse import ArchitectureReviewScope
    from step_journal_contract import Artifact, Step, StepPlan

CORRECTION_REF: Final = "correction"
"""The reference of the architect's correction step among the steps a check plans."""
CORRECTION_DESCRIPTION: Final = "Correct what the mechanical check found"
CORRECTION_PURPOSE: Final = (
    "A defect a script can find is corrected by the architect before the architecture is promoted"
)
VALUES_REF: Final = "values"
"""The reference of the step that states the decided element values among the steps a check plans."""
VALUES_DESCRIPTION: Final = "State the decided element values their home headings do not state"
VALUES_PURPOSE: Final = "Each value the solutions architect decided is stated word for word under the heading it cites"
LEAD_DESCRIPTION: Final = "Route what the architect could not settle"
LEAD_PURPOSE: Final = "The team settles an open matter before the architecture is promoted"
PROMOTE_DESCRIPTION: Final = "Set the approved documents effective and record architecture approval"
PROMOTE_PURPOSE: Final = "Approved content becomes effective and every later Epic finds it as effective"
UNLINKED: Final = "links with nothing recorded at the other end"
CORRECTIONS: Final = "corrections"
MAX_CORRECTIONS: Final = 3
"""How many times the mechanical check sends its defects to the agents that correct them.

Once the corrections are spent, an element value left unfilled is no longer a problem of the check
(:func:`_checklist`), a problem of the matrix file left is recorded for the elaboration lane, and
any other problem left stops the step (:func:`_spent`)."""
ARTIFACT_CHECKLIST: Final = "element checklist"
"""The artifact of a check: the values the elements must state and those left unfilled."""
NO_VERDICT_KINDS: Final[frozenset[EntryKind]] = frozenset({KIND_EPIC, KIND_REQUIREMENT})
"""The entries of the reach that come from the PRD, which need no reach verdict."""
HOMED_KINDS: Final[frozenset[EntryKind]] = frozenset({KIND_SERVICE, KIND_COMPONENT, KIND_INFRASTRUCTURE, KIND_LAYER})
"""The kinds of reached entry a stack builds: each has a home stack or is listed under ``excluded``."""
ATTR_RESOURCE_TYPE: Final = "resourceType"
"""The attribute of a matrix entry that names the one AWS resource it is (``matrix-kinds.json``)."""
ENTRY_TOKEN: Final = re.compile(r"^[a-z][A-Za-z]*:\S+$")
"""A word of a problem sentence that is an entry id (``kind:rest``)."""
REQUIREMENT_OWNER: Final = re.compile(rf"\b{KIND_REQUIREMENT}:([^/\s]+)/")
"""A requirement id in a problem sentence, capturing the Epic the requirement belongs to."""
ENTRY_WORDS: Final = (0, 2)
"""The positions of the entry ids in a matrix problem sentence: the start, and the end after the relationship word."""


def validate_review_scope(value: object, where: str = "ReviewScope") -> ReviewScope:
    """Accept a decoded JSON value as the review scope of one Epic.

    Returns:
        The same value, typed.

    Raises:
        ValueError: The value is not what ``atw-matrix review-scope`` prints.

    """
    try:
        return check_type(value, ReviewScope, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    except TypeCheckError as error:
        message: str = f"{where}: {error}"
        raise ValueError(message) from error


def check_step(inputs: list[str], *, corrections: int) -> NewStep:
    """Plan one check step.

    Args:
        inputs: The steps whose artifacts the check is handed, by id or by ref.
        corrections: How many corrections of mechanical defects came before it.

    Returns:
        The planned step; a check that follows a correction is handed how many came before.

    """
    plan: StepPlan = {"description": CHECK_DESCRIPTION, "purpose": CHECK_PURPOSE, "script": CHECK, "inputs": inputs}
    return NewStep(plan, {CORRECTIONS: corrections} if corrections else None)


def _aws_resources(matrix: Matrix, elements: list[str]) -> dict[str, str]:
    """Name the AWS resources among the elements the design adds or changes.

    Returns:
        Each element whose matrix entry has a ``resourceType``, with that type.

    """
    found: dict[str, str] = {}
    element: str
    for element in elements:
        try:
            entry: Entry | None = matrix.find(as_entry_id(element.strip()))
        except MatrixError:
            continue
        kind: JsonValue = None if entry is None else entry.attributes.get(ATTR_RESOURCE_TYPE)
        if isinstance(kind, str):
            found[element] = kind
    return found


def review_log_findings(bead: str, log: Path, matrix: Matrix | None, result: ArchitectureResult) -> list[str]:
    """Check the Epic's review log against the AWS resources the design adds or changes.

    Returns:
        Every problem ``log-architecture-review`` reports for the log; the log's absence or a
        log that is not JSON as one problem.

    """
    try:
        decoded: object = read_log(log)
    except ReviewLogError as error:
        return [str(error)]
    resources: dict[str, str] = {} if matrix is None else _aws_resources(matrix, result["addedOrChangedElements"])
    return review_log_problems(decoded, bead, resources)


def _reach_problems(matrix: Matrix, bead: str, result: ArchitectureResult) -> list[str]:
    """Hold the architect's reach verdicts and exclusions to the Epic's reach in the corrected matrix.

    The reach is recomputed on the matrix as the architect's change file left it, so the set the
    architect reviewed and the set promotion approves are one set.

    Returns:
        One problem for each entry of the reach, other than the Epic and its requirements, with
        no ``kept`` or ``corrected`` verdict (a ``pruned`` one is still reached); and one for each
        reached service, component, piece of infrastructure or layer with no home stack that is
        not listed under ``excluded``.

    """
    scope: ArchitectureReviewScope = architecture_review_scope(matrix, epic_id(bead))
    verdicts: dict[str, str] = {row["id"]: row["verdict"] for row in result["reach"]}
    excluded: set[str] = {row["id"] for row in result["excluded"]}
    problems: list[str] = []
    entry_id: EntryId
    for entry_id in scope.entries:
        entry: Entry = matrix.entry(entry_id)
        verdict: str | None = verdicts.get(entry_id)
        if entry.kind not in NO_VERDICT_KINDS and verdict not in {VERDICT_KEPT, VERDICT_CORRECTED}:
            stated: str = (
                f"its verdict is {VERDICT_PRUNED} but the link that reaches it is still in the matrix"
                if verdict == VERDICT_PRUNED
                else "it has no verdict"
            )
            problems.append(
                f"reach: {entry_id} is in the Epic's reach ({scope.via[entry_id]}) and {stated}: review it and give "
                f"it a {VERDICT_KEPT} or {VERDICT_CORRECTED} verdict, or remove the link that reaches it",
            )
        if entry.kind in HOMED_KINDS and entry_id not in excluded and not stacks_of(matrix, entry_id):
            problems.append(
                f"excluded: {entry_id} is in the Epic's reach and has no home stack: place it in a stack, or list "
                "it under excluded with the reason no stack builds it",
            )
    return problems


def problem_entries(problem: str) -> list[str]:
    """Name the entries a matrix problem sentence starts with.

    Returns:
        The entry id the sentence starts with and the one after its relationship word, when those
        words are entry ids (``kind:rest``), with a trailing colon removed.

    """
    words: list[str] = problem.split(" ", 3)
    found: list[str] = []
    position: int
    for position in ENTRY_WORDS:
        word: str = words[position].rstrip(":") if position < len(words) else ""
        if ENTRY_TOKEN.match(word):
            found.append(word)
    return found


def is_own_problem(problem: str, bead: str, changed: list[str]) -> bool:
    """Tell whether a matrix problem is this Epic's to correct.

    Returns:
        True when an entry the sentence starts with (:func:`problem_entries`) is one the result
        adds or changes, is this Epic's entry, or is one of this Epic's requirements.

    """
    ours: set[str] = {element.strip() for element in changed} | {f"{KIND_EPIC}:{bead}"}
    return any(entry in ours or entry.startswith(f"{KIND_REQUIREMENT}:{bead}/") for entry in problem_entries(problem))


def problem_owner(problem: str, bead: str, matrix: Matrix | None) -> str:
    """Name the Epic another Epic's matrix problem is addressed to.

    Returns:
        The Epic of the first requirement the sentence names; else the Epic the matrix records as
        driving the first entry it starts with; else this Epic.

    """
    requirement: re.Match[str] | None = REQUIREMENT_OWNER.search(problem)
    if requirement is not None:
        return requirement.group(1)
    entries: list[str] = problem_entries(problem)
    if matrix is not None and entries:
        try:
            first: EntryId = as_entry_id(entries[0])
        except MatrixError:
            return bead
        drivers: list[str] = [
            str(relationship.start).removeprefix(f"{KIND_EPIC}:")
            for relationship in matrix.incoming(first, [REL_DRIVES])
            if str(relationship.start).startswith(f"{KIND_EPIC}:")
        ]
        if drivers:
            return drivers[0]
    return bead


def split_matrix_problems(
    problems: list[str],
    bead: str,
    changed: list[str],
    matrix: Matrix | None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Split the matrix file's problems into this Epic's and the other Epics'.

    Returns:
        The problems this Epic corrects (:func:`is_own_problem`), and each other problem with the
        Epic it is addressed to (:func:`problem_owner`).

    """
    own: list[str] = []
    others: list[tuple[str, str]] = []
    problem: str
    for problem in problems:
        if is_own_problem(problem, bead, changed):
            own.append(problem)
        else:
            others.append((problem_owner(problem, bead, matrix), problem))
    return own, others


def _matrix(path: Path) -> tuple[Matrix | None, list[str]]:
    """Read the matrix file and every problem ``atw-matrix check`` reports for it.

    Returns:
        The matrix, or None when its shape cannot be read, with the problem that says why; and
        every problem of the file.

    """
    try:
        matrix: Matrix = read_matrix(path)
    except MatrixError as error:
        return None, [str(error)]
    return matrix, file_problems(path)


def mechanical_problems(
    bead: str,
    matrix: Matrix | None,
    found: list[str],
    result: ArchitectureResult,
    inputs: tuple[Criteria, Path],
) -> tuple[CheckResult, list[tuple[str, str]]]:
    """Run every check code can make on a matrix, the architect's result and the review log.

    The check step runs it on the matrix file; ``atw-architecture-check`` runs it on a copy of
    the matrix with the architect's change file applied, so the architect sees in its session what
    the check step will find.

    Args:
        bead: The Epic.
        matrix: The matrix, or None when its shape cannot be read.
        found: Every problem ``atw-matrix check`` reports for that matrix.
        result: The architect's result.
        inputs: The review criteria, and the Epic's review log.

    Returns:
        The check result with no correction counted: the problems of the matrix that are this
        Epic's (:func:`split_matrix_problems`), an Epic the matrix does not hold, each reach
        verdict and exclusion :func:`_reach_problems` finds, each architecture or
        technical-requirement criterion the result leaves unanswered, and each problem of the
        Epic's review log; and each matrix problem of another Epic with the Epic it is addressed
        to. The reach, criteria and review-log checks run on the matrix whatever its file problems.

    """
    criteria: Criteria
    log: Path
    criteria, log = inputs
    problems: list[str]
    others: list[tuple[str, str]]
    problems, others = (
        (list(found), [])
        if matrix is None
        else split_matrix_problems(found, bead, result["addedOrChangedElements"], matrix)
    )
    if matrix is not None and matrix.find(epic_id(bead)) is None:
        problems.append(f"the matrix has no entry for the Epic {bead}")
    elif matrix is not None:
        problems.extend(_reach_problems(matrix, bead, result))
    answered: set[str] = {answer["criterion"] for answer in result["criteria"]}
    unanswered: list[str] = [
        entry.id
        for level in (LEVEL_ARCHITECTURE, LEVEL_TECHNICAL_REQUIREMENT)
        for entry in criteria.at_level(level)
        if entry.id not in answered
    ]
    problems.extend(f"criterion {name} has no answer in the architecture result" for name in unanswered)
    problems.extend(review_log_findings(bead, log, matrix, result))
    checked: CheckResult = {
        "valid": not problems,
        "problems": problems,
        "unansweredCriteria": unanswered,
        "corrections": 0,
    }
    if others:
        checked["otherEpics"] = [problem for _owner, problem in others]
    return checked, others


def _mechanical(
    run: StepRun,
    result: ArchitectureResult,
    criteria: Criteria,
    log: Path,
) -> tuple[CheckResult, list[tuple[str, str]]]:
    """Run :func:`mechanical_problems` on the matrix file, counting the corrections before this check.

    Returns:
        The check result with the step's ``corrections`` parameter, and each matrix problem of
        another Epic with the Epic it is addressed to.

    """
    matrix: Matrix | None
    found: list[str]
    matrix, found = _matrix(matrix_file())
    checked: CheckResult
    others: list[tuple[str, str]]
    checked, others = mechanical_problems(str(run.bead), matrix, found, result, (criteria, log))
    corrections: JsonValue = run.params().get(CORRECTIONS, 0)
    return {**checked, "corrections": corrections if isinstance(corrections, int) else 0}, others


def handed_checklist(context: ArchitectureContext) -> Path:
    """List, before the architect writes, every entry the architecture check will require of its result.

    The elements are the Epic's reach in the matrix as it is now, with the ``addedOrChangedElements``
    of a result already at the result path (a later round's). For each the check's element checklist
    gives the ``elementValues`` entries to fill (``matrixchecklist.skeleton``), and every reached entry
    other than the Epic and its requirements needs a ``kept`` or ``corrected`` verdict under ``reach``.
    An element the architect adds in the session is listed by ``atw-matrix element-checklist``.

    Returns:
        The written file ``element-checklist-handed.json`` in the helpers folder:
        ``{"elementValues": [...], "reach": [{"id", "via"}], "unknown": [...]}``.

    """
    matrix: Matrix = read_matrix(matrix_file())
    scope: ArchitectureReviewScope = architecture_review_scope(matrix, epic_id(context["bead"]))
    result: Path = Path(context["resultPath"])
    written: JsonValue = json_object(json.loads(result.read_text(encoding="utf-8"))) if result.is_file() else {}
    added: list[str] = check_type(json_object(written).get("addedOrChangedElements", []), list[str])
    reach: list[EntryId] = [entry for entry in scope.entries if matrix.entry(entry).kind not in NO_VERDICT_KINDS]
    expected: list[ExpectedValue]
    unknown: list[str]
    expected, unknown = expected_values(matrix, [*added, *reach], load_checklist())
    path: Path = Path(context["helpersFolder"]) / "element-checklist-handed.json"
    write_json(
        path,
        {
            "elementValues": skeleton(expected),
            "reach": [{"id": entry, "via": scope.via[entry]} for entry in reach],
            "unknown": [element for element in unknown if element in added],
        },
    )
    return path


def checklist_applies(run: StepRun) -> bool:
    """Tell whether the architecture check holds the architect's result to the element checklist.

    A journal whose architecture was promoted before any check listed the element checklist was
    approved without it, and is never sent back through it: a later check does not hold it to the
    checklist. Every other journal is held to it.

    Returns:
        False when the journal holds a done promotion and no done check that recorded the
        element checklist; True otherwise.

    """
    steps: list[Step] = step_journal.steps_in_order(run.journal())
    promoted: bool = any(step.get("script") == PROMOTE and step["status"] == STATUS_DONE for step in steps)
    listed: bool = any(
        step.get("script") == CHECK and step["status"] == STATUS_DONE and held_file(step, ARTIFACT_CHECKLIST)
        for step in steps
    )
    return listed or not promoted


def element_values(
    matrix: Matrix,
    result: ArchitectureResult,
    arch: Path,
) -> tuple[list[ExpectedValue], list[UnfilledValue]]:
    """List the values the elements the result adds or changes must state, and those it leaves unfilled.

    Returns:
        The expected values (``matrixchecklist.expected_values``) of the result's
        ``addedOrChangedElements`` in the matrix, and each one ``matrixchecklist.value_problems``
        finds in its ``elementValues``.

    """
    expected: list[ExpectedValue] = expected_values(matrix, result["addedOrChangedElements"], load_checklist())[0]
    given: list[ElementValue] = result.get("elementValues", [])
    return expected, value_problems(expected, given, arch)


def _element_checklist(
    result: ArchitectureResult,
    arch: Path,
) -> tuple[list[ExpectedValue], list[UnfilledValue]]:
    """Run :func:`element_values` on the matrix file.

    Returns:
        The expected values and the unfilled ones.

    """
    return element_values(read_matrix(matrix_file()), result, arch)


def _value_key(entry: ElementValue | UnfilledValue) -> tuple[str, str, str]:
    """Name one element value by its element, criterion and item.

    Returns:
        The three names.

    """
    return entry["element"], entry["criterion"], entry["item"]


def _filled(entry: ElementValue) -> bool:
    """Tell whether an ``elementValues`` entry states a value and the home heading that states it.

    Returns:
        True when the entry applies and has a value, a home document and a home heading.

    """
    home: SourceHeading | None = entry.get("home")
    return entry["applies"] and bool(entry["value"]) and home is not None and bool(home["source"] and home["heading"])


def split_unfilled(
    result: ArchitectureResult,
    unfilled: list[UnfilledValue],
) -> tuple[list[UnfilledValue], list[ElementValue]]:
    """Split the unfilled values into the architect's and the document writer's.

    A value whose ``elementValues`` entry is filled (:func:`_filled`) is decided: only its home
    heading does not exist yet or does not state it word for word, which writing the document
    corrects. Every other unfilled value is the architect's to fill.

    Returns:
        The unfilled values the architect corrects, and the filled entries whose home heading
        must be written to state them.

    """
    filled: dict[tuple[str, str, str], ElementValue] = {
        _value_key(entry): entry for entry in result.get("elementValues", []) if _filled(entry)
    }
    architect: list[UnfilledValue] = [value for value in unfilled if _value_key(value) not in filled]
    unstated: list[ElementValue] = [filled[_value_key(value)] for value in unfilled if _value_key(value) in filled]
    return architect, unstated


def _value_write(bead: str, facts: list[FactEntry], folder: Path) -> NewStep:
    """Write the request that states the decided values their homes do not state, and plan its writer.

    Returns:
        One ``architecture-maintainer`` step, referenced as :data:`VALUES_REF`, handed the request
        written in the check's folder as its parameter ``request``: each value as a fact for its
        home (``architecture_rounds.value_facts``).

    """
    asked: Path = folder / "element-values.request.json"
    request: WriteRequest = validate_write_request(
        {
            "bead": bead,
            "facts": facts,
            "restatements": [],
            "settlements": [],
            "diagrams": [],
            "resultPath": str(folder / "element-values.result.json"),
        },
    )
    write_json(asked, json_object(request))
    plan: StepPlan = {
        "ref": VALUES_REF,
        "description": VALUES_DESCRIPTION,
        "purpose": VALUES_PURPOSE,
        "agent": MAINTAINER,
    }
    return NewStep(plan, {PARAM_REQUEST: str(asked)})


def _checklist(
    run: StepRun,
    result: ArchitectureResult,
    checked: CheckResult,
    folder: Path,
) -> tuple[CheckResult, list[Artifact], list[FactEntry]]:
    """Hold the architect's result to the element checklist, when the journal is held to it.

    While corrections remain, each value left unfilled is a problem of the check: the
    architect's under ``problems``, and a decided value its home heading does not state under
    ``stateValues`` (:func:`split_unfilled`), which the document writer corrects. Once
    :data:`MAX_CORRECTIONS` corrections are spent it is no problem.

    Returns:
        The check result with each unfilled value added while corrections remain; the checklist
        file as the artifact to record, none when the journal is not held to the checklist
        (:func:`checklist_applies`); and the decided values to write at their homes, as facts.

    """
    if not checklist_applies(run):
        return checked, [], []
    context: ArchitectureContext = read_context(run)
    expected: list[ExpectedValue]
    unfilled: list[UnfilledValue]
    expected, unfilled = run.tools.portfolio(
        CHECK,
        _element_checklist,
        result,
        Path(context["architectureRoot"]),
    )
    path: Path = folder / "element-checklist.json"
    write_json(path, {"expected": expected, "unfilled": unfilled})
    artifacts: list[Artifact] = [file_artifact(ARTIFACT_CHECKLIST, path)]
    if checked["corrections"] >= MAX_CORRECTIONS:
        return checked, artifacts, []
    architect: list[UnfilledValue]
    unstated: list[ElementValue]
    architect, unstated = split_unfilled(result, unfilled)
    problems: list[str] = [*checked["problems"], *(sentence(value) for value in architect)]
    stated: CheckResult = {**checked, "valid": not problems and not unstated, "problems": problems}
    keys: set[tuple[str, str, str]] = {_value_key(entry) for entry in unstated}
    if unstated:
        stated["stateValues"] = [sentence(value) for value in unfilled if _value_key(value) in keys]
    arch: Path = Path(context["architectureRoot"])
    return stated, artifacts, value_facts(arch, result) if unstated else []


def _open_review(bead: str, added_or_changed: list[str]) -> tuple[ReviewScope, EpicView]:
    """Read from the matrix what the promotion of an Epic sets effective.

    Nothing is changed: a document's lifecycle mirrors its arc42 front matter, so what is in
    review is what ``atw-matrix review-scope`` returns, with the documents that describe what
    the architect's result adds or changes.

    Args:
        bead: The Epic.
        added_or_changed: The ids the architect's result lists under ``addedOrChangedElements``.

    Returns:
        The review scope, and what ``atw-matrix epic --unlinked`` returns: the Epic's links with
        nothing recorded at the other end.

    """
    matrix: Matrix = read_matrix(matrix_file())
    return review_scope(matrix, bead, added_or_changed), epic_view(matrix, bead, unlinked=True)


def _promotion(run: StepRun, result: ArchitectureResult) -> Completion:
    """Plan the TRD write from the architect's decisions when it is due, then the promotion, after this check.

    The TRD write is planned unless the last TRD write of the journal is done and applied the
    TRD changes and shared capabilities the result states now (``trd_steps.write_current``): a
    result that changes no TRD requirement leaves the TRD as it was written.

    Returns:
        The completion that plans the TRD write when due and the promotion, each handed this check step.

    """
    promote: StepPlan = {
        "description": PROMOTE_DESCRIPTION,
        "purpose": PROMOTE_PURPOSE,
        "script": PROMOTE,
        "inputs": [run.step["id"]],
    }
    written: bool = write_current(run, result)
    steps: tuple[NewStep, ...] = (
        (NewStep(promote),) if written else (NewStep(write_plan([run.step["id"]])), NewStep(promote))
    )
    return Completion(add=(StepGroup(steps),))


def record_matrix_problem(run: StepRun, owner: str, problem: str) -> Path | None:
    """Record one matrix problem as an ``architecture`` correction record for the Epic that corrects it.

    The record's key is the Epic and the problem's sentence, which names the link and its heading,
    so a problem found again by any check adds nothing to its record (``corrections.record_problem``);
    its evidence is the matrix file, which every finding shares. The elaboration lane's correction
    of the record is one session of the solutions architect (``correction_architecture``).

    Args:
        run: The check step.
        owner: The Epic whose architecture corrects the problem.
        problem: The problem as ``atw-matrix check`` reports it.

    Returns:
        The record's file; None when the problem names no entry, so no record can say what to
        correct, and it is recorded as a ``matrix-problem`` finding for the Epic instead.

    """
    entries: list[str] = problem_entries(problem)
    if not entries:
        record_for_run(run, owner, kind="matrix-problem", detail=problem, evidence=(str(matrix_file()),))
        return None
    found_by: str = "its own architecture check" if owner == str(run.bead) else f"the architecture check of {run.bead}"
    need: corrections.ArchitectureNeed = {
        "epic": owner,
        "problem": problem,
        "matrixIds": entries,
        "statement": (
            f"atw-matrix check reports this problem of the architecture of {owner}, found by {found_by}; the "
            "solutions architect repoints or removes the link it names"
        ),
        "evidence": [str(matrix_file())],
    }
    return corrections.record_problem(
        run.journal_path.parent.parent,
        corrections.architecture_problem(need),
        None,
    )


def _spent(run: StepRun, check: CheckResult, path: Path) -> CheckResult:
    """Settle the problems left once the corrections are spent.

    Each problem of the matrix file that is this Epic's becomes an ``architecture`` correction
    record for this Epic (:func:`record_matrix_problem`), which the elaboration lane corrects. Any
    other problem is the architect's result's own, which no later step corrects: the step stops.

    Returns:
        The check result, valid, with the recorded problems under ``recorded``.

    Raises:
        StepError: A problem is left that is not a problem of the matrix file; the evidence names
            each, and the check file.

    """
    matrix_problems: set[str] = set(_matrix(matrix_file())[1])
    recordable: list[str] = [problem for problem in check["problems"] if problem in matrix_problems]
    recorded: list[str] = [problem for problem in recordable if record_matrix_problem(run, str(run.bead), problem)]
    left: list[str] = [problem for problem in check["problems"] if problem not in recorded]
    if left:
        stopped: str = (
            f"after {MAX_CORRECTIONS} corrections the solutions architect's result for {run.bead} still has "
            f"{len(left)} problem(s) no later step corrects; the architecture of {run.bead} stops until the "
            f"result is corrected ({path})"
        )
        raise StepError(CHECK, OTHER_CAUSE, (stopped, *left))
    return {**check, "valid": True, "problems": [], "recorded": recorded}


def _correction(run: StepRun, check: CheckResult, unstated: list[FactEntry], folder: Path) -> Completion:
    """Send each defect to the agent that corrects it, and check again after the corrections.

    The architect corrects the check's ``problems``; one ``architecture-maintainer`` states the
    decided values their home headings do not state (``stateValues``, :func:`_value_write`). Each
    is planned only when it has something to correct, and they run together.

    Returns:
        The completion that plans the architect's correction and the value write, as needed, then
        one index step and one check step after this one.

    """
    steps: list[NewStep] = []
    refs: list[str] = []
    if unstated:
        steps.append(_value_write(str(run.bead), unstated, folder))
        refs.append(VALUES_REF)
    if check["problems"]:
        plan: StepPlan = {
            "ref": CORRECTION_REF,
            "description": CORRECTION_DESCRIPTION,
            "purpose": CORRECTION_PURPOSE,
            "agent": ARCHITECT,
            "inputs": [run.step["id"]],
        }
        steps.append(NewStep(plan))
        refs.append(CORRECTION_REF)
    again: NewStep = check_step(refs, corrections=check["corrections"] + 1)
    return Completion(add=(StepGroup((*steps, index_step(refs), again)),))


def _review_files(folder: Path, scope: ReviewScope, unlinked: EpicView) -> list[Artifact]:
    """Write what the matrix returned for the review to the Epic's architecture work folder.

    Returns:
        The review scope and the Epic's links with nothing recorded at the other end, as the file
        artifacts the step records.

    """
    scope_path: Path = folder / "review-scope.json"
    write_json(scope_path, scope)
    unlinked_path: Path = folder / "unlinked.json"
    write_json(unlinked_path, json_object(unlinked))
    return [file_artifact(LABEL_SCOPE, scope_path), file_artifact(UNLINKED, unlinked_path)]


@script_step(CHECK)
def check(run: StepRun) -> Completion:
    """Check what code can check, list what is in review, and plan what follows by rule.

    A matrix problem of another Epic is recorded once, as an ``architecture`` correction record for
    that Epic (:func:`record_matrix_problem`), and is never this Epic's problem. A defect is sent
    to the agent that corrects it at most :data:`MAX_CORRECTIONS` times (:func:`_correction`); after
    that an element value left unfilled is no longer a problem (:func:`_checklist`), each problem
    of the matrix file left becomes a correction record for this Epic, and any other problem left
    stops the step (:func:`_spent`). Every file the step writes is in its own folder, named for
    the step, so a later check never overwrites what an earlier one recorded.

    Returns:
        The check result always; the review scope and the Epic's links with nothing recorded at
        the other end when the check passed; and the steps that follow.

    """
    context: ArchitectureContext = read_context(run)
    result: ArchitectureResult = read_result(run, context)
    criteria: Criteria = load_criteria(run.tools.plugin / CRITERIA_FILE)
    folder: Path = run.context.work / ARCHITECTURE_FOLDER / "checks" / run.step["id"]
    checked: CheckResult
    others: list[tuple[str, str]]
    checked, others = run.tools.portfolio(
        CHECK,
        _mechanical,
        run,
        result,
        criteria,
        Path(context["reviewLogPath"]),
    )
    listed: list[Artifact]
    unstated: list[FactEntry]
    checked, listed, unstated = _checklist(run, result, checked, folder)
    check_path: Path = folder / "check.json"
    owner: str
    problem: str
    for owner, problem in others:
        record_matrix_problem(run, owner, problem)
    if not checked["valid"] and checked["corrections"] >= MAX_CORRECTIONS:
        write_json(check_path, checked)
        checked = _spent(run, checked, check_path)
    write_json(check_path, checked)
    recorded: list[Artifact] = [file_artifact(ARTIFACT_CHECK, check_path), *listed]
    if not checked["valid"]:
        return Completion(artifacts=tuple(recorded), add=_correction(run, checked, unstated, folder).add)
    scope: ReviewScope
    unlinked: EpicView
    scope, unlinked = run.tools.portfolio(
        CHECK,
        _open_review,
        str(run.bead),
        result["addedOrChangedElements"],
    )
    recorded.extend(_review_files(folder, scope, unlinked))
    lead: str = LEAD
    if result["conclusion"] == CONCLUSION_UNSETTLED and lead_resolved(run, lead) is None:
        routing: StepPlan = {
            "ref": "lead",
            "description": LEAD_DESCRIPTION,
            "purpose": LEAD_PURPOSE,
            "agent": lead,
            "inputs": [run.step["id"]],
        }
        again: NewStep = check_step(["lead"], corrections=checked["corrections"])
        return Completion(artifacts=tuple(recorded), add=(StepGroup((NewStep(routing), index_step(["lead"]), again)),))
    return Completion(artifacts=tuple(recorded), add=_promotion(run, result).add)
