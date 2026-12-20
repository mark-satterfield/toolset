"""One repository's specification documents and its Story, as steps of the Epic's journal.

The span step plans one container per repository with its first step, the repository context.
That step gathers what the repository builds, writes the spec pack its spec sessions read
(``spec_pack``), and plans the rest as the kinds of entry the Story builds call for
(:func:`story_surfaces`): for a document the Story does not need, the script step that writes
it; for a frontend repository whose Story builds a UI item the UI bundle listing and the UI
design-source session, which runs together with the data-model session, then its normalization;
one ``api-specification-author`` session that writes the contracts, when the Story needs them,
and then the acceptance criteria, from the data model already written, which runs together with
the data-model access-pattern review for a repository whose stacks hold a DynamoDB store and
whose Story builds a data store; the UI section; the review; the Story document; and the Story
bead write. Each step takes
the files it reads from the artifacts of the steps its inputs name, and records what it writes
right after writing it.

What a repository's Story is handed about the architecture is the context file
(``spec-context.schema.json``), which names each stack the Story builds in with the entries it
builds there, the documents and headings ``atw-matrix story-scope`` names, and every architecture
and design document of the component the Story builds (``atw-matrix documents``); and the spec
pack (``spec-pack.schema.json``), which holds the constraints and TRD requirements that bind the
entries and the repository's contract files. A session reads the text of a heading the context
names with ``atw-matrix heading``, only when its work turns on it. The authors write specs: every design
detail was decided during architecture and is in those documents and the matrix.

What a spec covers for each entry comes from its verified state (``buildScope``), never from an
architecture delta: where the build is verified at the version before this Epic's change, the
spec covers that change alone; otherwise it covers all the work that brings the build up to the
entry's approved architecture. Every spec document ends with the links to the architecture and
design documents of the component it covers, written by :func:`story_document`.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "scripts"))
import beadgraph
import beadwrite
import cdsbundles
import hierarchy
import specui
from bead_metadata import KEY_ELAB_KEY
from matrix_contract import (
    KIND_COMPONENT,
    KIND_EVENT,
    KIND_FILE,
    KIND_INFRASTRUCTURE,
    KIND_LAYER,
    KIND_PACKAGE,
    KIND_SERVICE,
)
from matrixquery import documents_view, story_scope
from matrixstore import Matrix, as_entry_id, matrix_path, read_matrix
from recon_contract import KEY_MOCKS_DIR
from target_contract import KEY_ELEMENT, KEY_ID, KEY_MATRIX_ID, KEY_PUBLISHED_BY, KEY_TRIGGER
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.agents import check_files, strict_json
from orchestrator.core.driver_contracts import DispatchArguments, dispatch_arguments
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_changes import create_child_journal
from orchestrator.core.journal_registry import agent_step, needs_params, script_step
from orchestrator.core.journal_steps import (
    UNDER_CONTAINER,
    AgentLaunch,
    Completion,
    NewStep,
    StepGroup,
    StepRun,
    file_artifact,
    value_artifact,
)
from orchestrator.core.models import StepError
from orchestrator.flows.architecture_files import ARTIFACT_TRD, read_context
from orchestrator.flows.build_ownership import refuse_ownership_drift, refuse_scope_drift
from orchestrator.flows.elaboration_files import (
    ARTIFACT_ELEMENTS,
    ARTIFACT_SPAN,
    AUTHOR_CONTRACTS,
    AUTHOR_DATA_MODEL,
    CONTEXT,
    CRITERIA,
    DATA_MODEL,
    DATA_MODEL_REVIEWER,
    REPOSITORY,
    REVIEWER,
    SPEC,
    SPEC_CONTEXT,
    SPEC_CONTEXT_SCHEMA,
    SPEC_NOT_APPLICABLE,
    SPEC_PACK,
    SPEC_PACK_SCHEMA,
    STORY,
    STORY_DOCUMENT,
    STORY_DOCUMENT_SCHEMA,
    STORY_DOCUMENT_STEP,
    STORY_WRITE,
    TASK_CONTEXT,
    TASKS_CONTAINER,
    UI_APPEND,
    UI_BUNDLE_LIST,
    UI_BUNDLES,
    UI_BUNDLES_SCHEMA,
    UI_CANDIDATE,
    UI_NORMALIZE,
    UI_SELECTOR,
    UI_SOURCES,
    WARNINGS,
    WORK,
    Repository,
    control_repository,
    creating,
    handed_on,
    objects,
    project_root,
    repository,
    repository_of,
    span_files,
    story_files,
    strings,
    write_contract,
)
from orchestrator.flows.elaboration_support import SPEC_AUTHORING_PHASE, enter_phase
from orchestrator.flows.repo_scoping import BuildContext, build_context, item_stacks
from orchestrator.flows.repository_creation import finish_if_unfinished
from orchestrator.flows.spec_authoring_ui import normalize_ui
from orchestrator.flows.spec_pack import (
    contract_files,
    entry_rows,
    obligated_entries,
    pack_path,
    scope_bindings,
    trd_requirements,
)
from orchestrator.flows.spec_values import DESIGN_VALUES, design_values, design_values_path
from orchestrator.flows.trd_authoring import (
    CRITERIA_FRONT_MATTER,
    SPEC_FRONT_MATTER,
    DocumentValidationError,
    document,
    front_matter,
    front_matter_problem,
)

# isort: split
# The journal modules put the pipeline-contracts scripts directory on sys.path.
from step_journal_contract import BEAD_TYPE_STORY, BeadId

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from matrix_contract import Entry, EntryId
    from matrixquery import Described, StoryScope
    from step_journal_contract import Artifact, Step, StepPlan

    from orchestrator.core.models import OutputValidator, ValidationResult

WORK_DOCUMENT: Final = "document"
"""What a step of an author agent, planned by the repository context step, does."""
KEY_RESOURCE_TYPE: Final = "resourceType"
DYNAMODB_RESOURCE_PREFIX: Final = "dynamodb-"
"""An infrastructure entry whose resource type starts with this prefix is a DynamoDB resource."""
DATA_STORE_RESOURCE_PREFIXES: Final[tuple[str, ...]] = (
    "dynamodb-",
    "rds-",
    "aurora-",
    "neptune-",
    "docdb-",
    "elasticache-",
    "memorydb-",
    "timestream-",
    "opensearch-",
    "keyspaces-",
    "redshift-",
)
"""An infrastructure entry whose resource type starts with one of these is a data store: the data model specifies it."""
INTERFACE_KINDS: Final[frozenset[str]] = frozenset({
    KIND_SERVICE,
    KIND_COMPONENT,
    KIND_EVENT,
    KIND_FILE,
    KIND_PACKAGE,
    KIND_LAYER,
})
"""The kinds of entry that expose or consume an API, event, error or UI contract, which the contracts specify."""
INTERFACE_RESOURCE_PREFIXES: Final[tuple[str, ...]] = (
    "rest-api",
    "websocket-api",
    "api-gateway-",
    "appsync-",
    "eventbridge-",
    "sqs-",
    "sns-",
    "bedrock-agentcore-gateway",
)
"""An infrastructure entry whose resource type starts with one of these carries an API or event contract."""
KEY_DOCUMENT: Final = "document"
"""The parameter that names the spec document a step records as not applicable."""
KEY_DOCUMENTS: Final = "documents"
"""The parameter that names the spec documents an author step works on, in the order it writes them:
by artifact name for the step that writes them, by document kind for a correction or a revision."""
NOT_APPLICABLE_SUBJECT: Final[dict[str, str]] = {
    SPEC: "API, event, error or UI contract",
    DATA_MODEL: "data store",
}
"""What a repository's Story builds none of, when its contracts or its data model is not applicable."""
DOCUMENT_TITLE: Final[dict[str, str]] = {SPEC: "Contracts", DATA_MODEL: "Data model"}
DECISION_IDS: Final = "decision ids"
KEY_STACKS: Final = "stacks"
"""The member of the repository context that lists the stacks the Story builds in, with their entries."""
STORY_SUMMARY: Final = "story write"
SUFFIX: Final[dict[str, str]] = {SPEC: ".md", DATA_MODEL: ".data-model.md", CRITERIA: ".criteria.md"}
OUTCOME: Final[dict[str, str]] = {
    SPEC: "The spec of the API, event and error contracts this repository's Story builds.",
    DATA_MODEL: "The spec of the data this repository's Story builds.",
    CRITERIA: "Acceptance criteria and definition of done for the saved specifications.",
}
"""What a session writes, for each spec document it works on."""
WRITTEN_AS: Final[dict[str, str]] = {SPEC: "the contracts", DATA_MODEL: "the data model", CRITERIA: "the criteria"}
"""How a request names each spec document."""
UI_SCHEMA: Final = "skills/artifact-handoff/schemas/spec-ui.schema.json"
CONTEXT_PURPOSE: Final = "The items this repository builds and the steps that specify them are known"
TASKS_PURPOSE: Final = "The Story has Tasks that name what to build"
SCOPE_ADDITION: Final = "addition"
SCOPE_DELTA: Final = "delta"
SCOPE_FULL: Final = "full"
"""What a spec covers for one entry: this Epic's change alone, or all the work that brings the build
up to the entry's approved architecture."""
KEY_BUILD_SCOPE: Final = "buildScope"
USED_AS_BUILT_HEADING: Final = "Used as built (another Epic's Task builds it; this Epic adds nothing to it):"
"""The Story document's list of the entries every one of its spec documents records under ``usedAsBuilt``."""
FRONT_MATTER_FENCE: Final = "---\n"
"""The line that opens a document's YAML front matter."""
KEY_COMPONENT_DOCUMENTS: Final = "componentDocuments"
LINKS_HEADING: Final = "## Architecture and design documents"
"""The last section of every spec document: the links to the documents of the component it covers."""
DOCUMENT_ENTRY_KINDS: Final[frozenset[str]] = frozenset({"document"})
"""The kinds of the matrix entries that are architecture and design documents (arc42 and ``detailed/``)."""
STORY_KEY_PREFIX: Final = "S"
"""The prefix of a Story's key: the span keys its Stories ``S<n>`` in the order it names their repositories."""


@dataclass(frozen=True)
class Surfaces:
    """Which spec sessions a repository's Story needs, from the kinds of entry it builds."""

    contracts: bool
    """The Story builds an entry with an API, event, error or UI contract."""
    data_model: bool
    """The Story builds a data store."""
    ui: bool
    """The repository is a frontend repository and the Story builds a UI item."""


CRITERION_PREFIX: Final = "AC"
DONE_PREFIX: Final = "DOD"
_CRITERION_LINE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?[*`]*"
    r"(?P<id>(?:AC|DOD)-[A-Za-z0-9][A-Za-z0-9.-]*)[*`]*[:.]?\s*(?P<text>.*)$",
)
"""A list item that opens with a criterion id (``AC-<n>``) or a Definition of Done id (``DOD-<n>``)."""
_HEADING: Final[re.Pattern[str]] = re.compile(r"^\s{0,3}#{1,6}(?:\s|$)")
"""A Markdown heading, which ends the item before it."""
_OPENS_WITH_GIVEN: Final[re.Pattern[str]] = re.compile(r"^[*_`\s]*given\b", re.IGNORECASE)
_KEYWORDS: Final[tuple[str, ...]] = ("When", "Then")
"""The keywords a criterion that opens with ``Given`` also states, in any letter case."""
_LOAD_OR_FAILURE: Final[re.Pattern[str]] = re.compile(
    r"\bexceeds?\b[^.;]*?\bper second\b"
    r"|\bafter\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|`?maxReceiveCount`?)"
    r"\s+(?:[a-z-]+\s+)?receives\b"
    r"|\balarm\s+(?:fires|goes\s+(?:in)?to\s+(?:the\s+)?`?ALARM\b)",
    re.IGNORECASE,
)
"""Wording of an item only generated load or an induced failure shows, which the ``acceptance-criteria`` skill
asserts as configuration instead: a rate above a limit per second, redelivery after a number of receives, an
alarm that fires or goes to ALARM."""
_PERSON_PERFORMED: Final[re.Pattern[str]] = re.compile(
    r"\(\s*human\b(?!-in-the-loop)"
    r"|\bhuman[- ](?:test|tests|tested|testing|review|reviews|reviewed|reviewer|check|checks|checked|checking"
    r"|verified|verification|tester|accessibility|visual|design|sign-?off)"
    r"|\bhuman (?:or|and) (?:integration|browser|gate|device|e2e|end-to-end|automated)\b|\bhuman/"
    r"|\bby (?:a |the )?(?:human|person)\b"
    r"|\bmanual(?:ly)?[- ](?:test|tests|tested|testing|check|checks|checked|review|reviewed|verification|verified"
    r"|inspection|inspected)"
    r"|\bvoiceover\b|\btalkback\b"
    r"|\bsign(?:ed)?[- ]?off\b"
    r"|\b(?:a|the) (?:person|human) (?:reviews|reviewer|checks|inspects|confirms|tabs|compares)\b"
    r"|\breviewed by (?:a |the )(?:person|human|designer|reviewer)\b",
    re.IGNORECASE,
)
"""Wording that gives a person a part in verifying an item, which the ``acceptance-criteria`` skill leaves out.

The list is deliberately narrow, so product wording ("a manual edit", "written by hand", "a
human-in-the-loop confirmation") passes; ``spec-reviewer`` judges what the list does not name.
"""


@dataclass(frozen=True)
class _Item:
    """One criterion or Definition of Done statement: its id and its whole text, wrapped lines joined."""

    id: str
    first: int
    last: int
    text: str

    def where(self) -> str:
        """Name the lines the item spans.

        Returns:
            ``line <n>`` for an item on one line, ``lines <n>-<m>`` for a wrapped one.

        """
        return f"line {self.first}" if self.first == self.last else f"lines {self.first}-{self.last}"


def _criteria_items(lines: Sequence[str]) -> list[_Item]:
    """Read every criterion and Definition of Done statement of a criteria document.

    An item opens on a list item that starts with its id and runs over every following line up to
    the next such list item or the next heading; its text is those lines joined by spaces.

    Returns:
        The items, in document order.

    """
    items: list[_Item] = []
    opened: list[tuple[str, int, list[tuple[int, str]]]] = []
    for number, line in enumerate(lines, start=1):
        found: re.Match[str] | None = _CRITERION_LINE.match(line)
        if found is not None:
            opened.append((found["id"], number, [(number, found["text"].strip())]))
        elif _HEADING.match(line):
            opened.append(("", number, []))
        elif opened and opened[-1][0] and line.strip():
            opened[-1][2].append((number, line.strip()))
    for identifier, first, parts in opened:
        if identifier:
            items.append(_Item(identifier, first, parts[-1][0], " ".join(text for _, text in parts if text)))
    return items


def _missing_keywords(text: str) -> list[str]:
    """Name the keywords a criterion that opens with ``Given`` leaves out.

    Returns:
        ``When`` and ``Then`` where the text does not state each as a word, in any letter case.

    """
    if not _OPENS_WITH_GIVEN.match(text):
        return []
    return [word for word in _KEYWORDS if not re.search(rf"\b{word}\b", text, re.IGNORECASE)]


def criteria_document(path: Path) -> None:
    """Require the structure of a criteria document that Tasks cite by id.

    The structure is the one the ``acceptance-criteria`` skill states under "A criteria
    document's structure": each acceptance criterion is a list item that opens with its id,
    ``AC-<n>``, and each Definition of Done statement one that opens with ``DOD-<n>``; an item runs
    up to the next such list item or heading, so a statement may wrap over several lines. The
    document holds at least one of each, every id once, every id followed by its statement, a
    criterion whose statement opens with ``Given`` also states ``When`` and ``Then``, in any
    letter case, no item uses wording that gives a person a part in verifying it
    (``_PERSON_PERFORMED``), and no item uses wording only generated load or an induced failure
    shows (``_LOAD_OR_FAILURE``).

    Raises:
        ValueError: Every structural problem the document has, one per line.

    """
    seen: dict[str, _Item] = {}
    problems: list[str] = []
    for item in _criteria_items(path.read_text(encoding="utf-8").splitlines()):
        if item.id in seen:
            problems.append(
                f"{item.where()}: {item.id} is also the id on {seen[item.id].where()}; give each its own id",
            )
        seen.setdefault(item.id, item)
        missing: list[str] = _missing_keywords(item.text)
        if not item.text:
            problems.append(f"{item.where()}: {item.id} states nothing after its id")
        elif missing:
            problems.append(
                f"{item.where()}: {item.id} opens with Given but states no {' and no '.join(missing)}; "
                f"add the {' and the '.join(missing)} clause to the item",
            )
        person: re.Match[str] | None = _PERSON_PERFORMED.search(item.text)
        if person is not None:
            problems.append(
                f"{item.where()}: {item.id} gives a person a part in verifying it ({person.group(0)!r}); "
                "remove the item, or replace it only with an easy automated check that proves exactly the "
                'same fact, as the acceptance-criteria skill\'s "Only what an easy automated check proves" states',
            )
        loaded: re.Match[str] | None = _LOAD_OR_FAILURE.search(item.text)
        if loaded is not None:
            problems.append(
                f"{item.where()}: {item.id} needs generated load or an induced failure ({loaded.group(0)!r}); "
                "assert the configuration (throttle, alarm threshold and evaluation periods, maxReceiveCount, "
                "integration timeout) with a CDK synthesis assertion, as the acceptance-criteria skill's "
                '"Load and induced failures are asserted as configuration" states',
            )
    for prefix, what in ((CRITERION_PREFIX, "acceptance criterion"), (DONE_PREFIX, "Definition of Done statement")):
        if not any(criterion.startswith(f"{prefix}-") for criterion in seen):
            problems.append(f"no {what}: each is a list item that opens with its id, {prefix}-<n>")
    if problems:
        message: str = f"the criteria document {path} is not structured as Tasks cite it:\n" + "\n".join(problems)
        raise ValueError(message)


def architecture_root(run: StepRun) -> Path:
    """Name the architecture root of the dispatch.

    Returns:
        The path the dispatch arguments give.

    """
    return Path(check_type(run.context.args[dispatch_arguments().KEY_ARCH_PATH], str)).resolve()


def design_system(run: StepRun) -> dict[str, JsonValue]:
    """Read the design system facts of the dispatch.

    Returns:
        The dispatch's design system argument; empty when it gives none.

    """
    return json_object(run.context.args.get(dispatch_arguments().KEY_DESIGN_SYSTEM) or {})


def context_sources(run: StepRun, result: Path) -> dict[str, JsonValue]:
    """Name what a Story's repository context points to beside the matrix.

    Args:
        run: A step of a run with the elaboration's dispatch arguments.
        result: The architect's result.

    Returns:
        The context's ``prd``, ``architectureResult`` and ``designSystem``.

    """
    dispatch: DispatchArguments = dispatch_arguments()
    prd: str = check_type(json_object(run.context.args[dispatch.KEY_PRD])[dispatch.PRD_PATH], str)
    return {
        "prd": str(Path(prd).resolve()),
        "architectureResult": str(result.resolve()),
        dispatch.KEY_DESIGN_SYSTEM: design_system(run),
    }


def spec_document_path(work: Path, slug: str, name: str) -> Path:
    """Name the file one spec document of a repository is written to in an Epic's work directory.

    Returns:
        ``<work>/spec-<slug><suffix of the document>``.

    """
    return work / f"spec-{slug}{SUFFIX[name]}"


def spec_context_path(work: Path, slug: str) -> Path:
    """Name the repository context of a repository's specs in an Epic's work directory.

    Returns:
        ``<work>/spec-<slug>.context.json``.

    """
    return work / f"spec-{slug}.context.json"


def story_document_path(work: Path, slug: str) -> Path:
    """Name the Story document of a repository in an Epic's work directory.

    Returns:
        ``<work>/story-<slug>.json``.

    """
    return work / f"story-{slug}.json"


def document_file(run: StepRun, held: Repository, name: str) -> Path:
    """Name the file one spec document of a repository is written to.

    Returns:
        The file in the Epic's work directory.

    """
    return spec_document_path(run.context.work, held.slug, name)


def document_check(run: StepRun, name: str) -> OutputValidator:
    """Give the check a spec document must pass each time its author has written it.

    Returns:
        The check :func:`document_checker` gives, from the run's repository context, spec pack,
        matrix and architecture root.

    """
    held_context: Path | None = run.inputs.optional_file(CONTEXT)
    additions: set[str] | None = None if held_context is None else addition_entries(held_context)
    pack: Path | None = run.inputs.optional_file(SPEC_PACK)
    obligations: dict[str, list[str]] | None = None if pack is None else pack_obligations(pack)
    if name == CRITERIA:
        return document_checker(name, additions, None, architecture_root(run), obligations=obligations)
    matrix: Matrix = run.tools.portfolio_read(name, read_matrix, matrix_path(None, os.environ))
    return document_checker(name, additions, matrix, architecture_root(run), obligations=obligations)


def document_checker(
    name: str,
    additions: set[str] | None,
    matrix: Matrix | None,
    arch: Path,
    *,
    obligations: Mapping[str, Sequence[str]] | None,
) -> OutputValidator:
    """Give the check a spec document must pass, the one home of the scripted spec document checks.

    The step runs it on each document its author hands over (:func:`document_check`), and the
    author runs it itself before handing over (``spec_check``, ``atw-spec-check``).

    Args:
        name: The document's artifact name: :data:`SPEC`, :data:`DATA_MODEL` or :data:`CRITERIA`.
        additions: The ``addition`` entries of the repository context, or None without a context.
        matrix: The matrix the citations are checked against; unused for the criteria.
        arch: The architecture root the citations' paths are relative to.
        obligations: Each entry a requirement of the Epic's own TRD applies to, with those
            requirements (:func:`pack_obligations`), or None without a spec pack.

    Returns:
        The check: every architecture citation of the contracts and of the data model names a
        document and heading the matrix holds; the criteria document has the structure Tasks
        cite (:func:`criteria_document`); every entry the document's ``usedAsBuilt`` names
        is an ``addition`` entry of the repository context (:func:`refuse_foreign`); and none is
        an entry a requirement of the Epic's own TRD applies to (:func:`refuse_obligated`).

    Raises:
        ValueError: A contracts or data-model check is asked for without a matrix.

    """
    if name == CRITERIA:

        def criteria_check(path: Path) -> None:
            criteria_document(path)
            listed: list[str] = criteria_used_as_built(path)
            refuse_foreign(path, listed, additions)
            refuse_obligated(path, listed, obligations)

        return criteria_check
    if matrix is None:
        message: str = f"the {name} document's check needs the matrix"
        raise ValueError(message)
    held: Matrix = matrix

    def check(path: Path) -> tuple[list[str], list[str]]:
        found: tuple[list[str], list[str]] = document(path, held, SPEC_FRONT_MATTER, arch)
        listed: list[str] = used_as_built(path)
        refuse_foreign(path, listed, additions)
        refuse_obligated(path, listed, obligations)
        return found

    return check


def refuse_foreign(path: Path, listed: Sequence[str], additions: Collection[str] | None) -> None:
    """Refuse a ``usedAsBuilt`` that names an entry which is no ``addition`` entry of the context.

    Args:
        path: The spec document.
        listed: The entries its ``usedAsBuilt`` names.
        additions: The context's ``addition`` entries; None when the step is handed no context,
            which checks nothing.

    Raises:
        DocumentValidationError: An entry listed is no ``addition`` entry.

    """
    if additions is None:
        return
    foreign: list[str] = [entry for entry in listed if entry not in additions]
    if foreign:
        message: str = (
            f"{path}: usedAsBuilt names entries that are no buildScope entry with scope "
            f"{SCOPE_ADDITION!r} in the repository context: {foreign}"
        )
        raise DocumentValidationError(message)


def refuse_obligated(path: Path, listed: Sequence[str], obligations: Mapping[str, Sequence[str]] | None) -> None:
    """Refuse a ``usedAsBuilt`` that names an entry a requirement of the Epic's own TRD applies to.

    That requirement is the Epic's work on the entry, so a Task builds it and the entry is not
    used as built.

    Args:
        path: The spec document.
        listed: The entries its ``usedAsBuilt`` names.
        obligations: Each entry a requirement of the Epic's own TRD applies to, with those
            requirements; None when the step is handed no spec pack, which checks nothing.

    Raises:
        DocumentValidationError: An entry listed is one a requirement of the Epic's TRD applies to.

    """
    if obligations is None:
        return
    bound: list[str] = [
        f"{entry} (requirement {', '.join(obligations[entry])})" for entry in listed if entry in obligations
    ]
    if bound:
        message: str = (
            f"{path}: usedAsBuilt names entries to which this Epic's TRD requirement applies: {'; '.join(bound)}; "
            "specify the addition each requirement asks for and remove the entry from usedAsBuilt"
        )
        raise DocumentValidationError(message)


def pack_obligations(pack: Path) -> dict[str, list[str]]:
    """Read from a spec pack the entries a requirement of the Epic's own TRD applies to.

    Returns:
        Each such entry with the ids of those requirements (``spec_pack.obligated_entries``).

    """
    return obligated_entries(json_object(strict_json(pack)))


def addition_entries(held_context: Path) -> set[str]:
    """Name the entries a repository's Story uses that another Epic's Task builds.

    Returns:
        The entries of the context's ``buildScope`` with scope ``addition``.

    """
    rows: list[dict[str, JsonValue]] = objects(json_object(strict_json(held_context)).get(KEY_BUILD_SCOPE, []))
    return {str(row["entry"]) for row in rows if row.get("scope") == SCOPE_ADDITION}


def used_as_built(path: Path) -> list[str]:
    """Read the entries the contracts or the data model records as used as built: it specifies no addition to them.

    Returns:
        The front matter's ``usedAsBuilt``; empty when the document records none.

    """
    return check_type(front_matter(path).get("usedAsBuilt", []), list[str])


def criteria_used_as_built(path: Path) -> list[str]:
    """Read the entries the criteria document records as used as built, from its optional front matter.

    Returns:
        The front matter's ``usedAsBuilt``; empty when the document has no front matter or records none.

    Raises:
        DocumentValidationError: The front matter is not valid YAML or does not satisfy its
            definition (:data:`CRITERIA_FRONT_MATTER`).

    """
    if not path.read_text(encoding="utf-8").startswith(FRONT_MATTER_FENCE):
        return []
    front: dict[str, JsonValue] = front_matter(path)
    problem: str | None = front_matter_problem(front, CRITERIA_FRONT_MATTER)
    if problem is not None:
        message: str = f"{path}: {problem}"
        raise DocumentValidationError(message)
    return check_type(front.get("usedAsBuilt", []), list[str])


def story_used_as_built(contracts: Path, data_model: Path, criteria: Path) -> list[str]:
    """Name the entries a Story uses exactly as another Epic's Task builds them.

    An entry counts only when every spec document of the Story lists it under ``usedAsBuilt``, so
    an addition any one document specifies keeps its Task.

    Returns:
        The entries every document lists, in the contracts document's order.

    """
    others: list[set[str]] = [set(used_as_built(data_model)), set(criteria_used_as_built(criteria))]
    return [entry for entry in dict.fromkeys(used_as_built(contracts)) if all(entry in listed for listed in others)]


def author_files(run: StepRun, names: Sequence[str]) -> tuple[tuple[str, Path], ...]:
    """Name the files an author session reads for the spec documents it works on.

    Args:
        run: The author step.
        names: The spec documents the session works on, by artifact name.

    Returns:
        The TRD, the span and the elements; the UI sources for the contracts of a frontend
        repository; for the criteria, the contracts and the data model the session does not
        itself write; the design values (:func:`spec_values.design_values`), every value the cited
        design headings state, which the authors copy verbatim; then the repository context,
        which names the PRD, whose headings the TRD
        cites, and the architecture headings; and the spec pack, which holds the constraints and
        the TRD requirements the session reads.

    """
    files: list[tuple[str, Path]] = [
        (label, run.inputs.file(label)) for label in (ARTIFACT_TRD, ARTIFACT_SPAN, ARTIFACT_ELEMENTS)
    ]
    sources: Path | None = run.inputs.optional_file(UI_SOURCES)
    if SPEC in names and sources is not None:
        files.append((UI_SOURCES, sources))
    if CRITERIA in names:
        files.extend((label, run.inputs.file(label)) for label in (SPEC, DATA_MODEL) if label not in names)
    values: Path | None = run.inputs.optional_file(DESIGN_VALUES)
    files.extend(() if values is None else ((DESIGN_VALUES, values),))
    return (*files, (CONTEXT, run.inputs.file(CONTEXT)), (SPEC_PACK, run.inputs.file(SPEC_PACK)))


def author_dirs(run: StepRun, held: Repository) -> tuple[Path, ...]:
    """Name the directories an author session may read.

    Returns:
        The Epic's work directory, where the session writes, and the repository the Story builds
        in. The architecture documents and headings are named in the repository context.

    """
    return (run.context.work, Path(held.path))


def _step(  # ruff: ignore[too-many-parameters] - One plan field each.
    ref: str,
    description: str,
    purpose: str,
    inputs: list[str],
    *,
    agent: str | None = None,
    script: str | None = None,
    work: str | None = None,
    document: str | None = None,
    documents: Sequence[str] = (),
) -> NewStep:
    """Plan one step of a repository with the parameters that say what it does.

    Returns:
        The planned step; it is handed the planning step's artifacts with its parameters.

    """
    plan: StepPlan = {"ref": ref, "description": description, "purpose": purpose, "inputs": inputs}
    if agent is not None:
        plan["agent"] = agent
    if script is not None:
        plan["script"] = script
    params: dict[str, JsonValue] = {} if work is None else {WORK: work}
    if document is not None:
        params[KEY_DOCUMENT] = document
    if documents:
        params[KEY_DOCUMENTS] = list(documents)
    return NewStep(plan, params)


def _repository_steps(run: StepRun, held: Repository, surfaces: Surfaces, *, dynamodb: bool) -> StepGroup:
    """Plan every step of one repository that follows its context step.

    A spec document whose session the Story does not need (:func:`story_surfaces`) is written by
    a script step instead, which states that the Story builds nothing it would specify; those
    steps come first. The data-model session runs together with the UI design-source session.
    One ``api-specification-author`` session then writes the contracts, when the Story needs them,
    and the acceptance criteria, which are derived from the contracts and the data model, so it
    starts once the data model is written; the data-model access-pattern review runs together
    with it.

    Args:
        run: The context step.
        held: The repository.
        surfaces: The spec sessions the Story needs.
        dynamodb: Whether a stack the Story builds in holds a DynamoDB store, which plans the
            data-model access-pattern review beside the contracts and criteria session when the
            Story builds a data store.

    Returns:
        The steps in the order they run, after the context step.

    """
    name: str = Path(held.path).name
    upstream: list[str] = list(run.step.get("inputs", []))
    sources: list[str] = ["sources"] if surfaces.ui else []
    absent: list[NewStep] = [
        _step(
            ref,
            f"Record that {name} builds no {NOT_APPLICABLE_SUBJECT[document]}",
            f"The repository's {DOCUMENT_TITLE[document].lower()} document says it specifies nothing",
            [],
            script=SPEC_NOT_APPLICABLE,
            document=document,
        )
        for ref, document, needed in (
            ("contracts", SPEC, surfaces.contracts),
            ("data-model", DATA_MODEL, surfaces.data_model),
        )
        if not needed
    ]
    steps: list[NewStep] = list(absent)
    if surfaces.ui:
        steps.extend((
            _step(
                "bundles",
                f"List the UI bundles supplied for {name}",
                "The author knows the bundles",
                [],
                script=UI_BUNDLES,
            ),
            _step(
                "ui",
                f"Choose the UI design source of each UI item of {name}",
                "Every UI item has a design source",
                ["bundles", *upstream],
                agent=UI_SELECTOR,
            ),
        ))
    if surfaces.data_model:
        steps.append(
            _step(
                "data-model",
                f"Write the data model of {name}",
                "The repository's data model is specified",
                upstream,
                agent=AUTHOR_DATA_MODEL,
                work=WORK_DOCUMENT,
                documents=(DATA_MODEL,),
            ),
        )
    if surfaces.ui:
        steps.append(
            _step(
                "sources",
                f"Check the UI design sources of {name} against the supplied bundles",
                "Every design source can be built from",
                ["ui", "bundles"],
                script=UI_NORMALIZE,
            ),
        )
    contracts: list[str] = [] if surfaces.contracts else ["contracts"]
    steps.append(
        _step(
            "criteria",
            (
                f"Write the API, event and error contracts and the acceptance criteria of {name}"
                if surfaces.contracts
                else f"Write the acceptance criteria of {name}"
            ),
            "The repository's contracts are specified, and its work has criteria a test can be derived from",
            [*contracts, "data-model", *upstream, *sources],
            agent=AUTHOR_CONTRACTS,
            work=WORK_DOCUMENT,
            documents=(SPEC, CRITERIA) if surfaces.contracts else (CRITERIA,),
        ),
    )
    reviewed: list[str] = ["data-model-review"] if dynamodb and surfaces.data_model else []
    if reviewed:
        steps.append(
            _step(
                "data-model-review",
                f"Review the DynamoDB access patterns of the data model of {name}",
                "Every DynamoDB access pattern the data model states can be served as stated",
                ["data-model", *upstream],
                agent=DATA_MODEL_REVIEWER,
            ),
        )
    if surfaces.ui and surfaces.contracts:
        steps.append(
            _step(
                "ui-section",
                f"Add the UI design sources to the contracts of {name}",
                "The contracts name the design source of each UI item",
                ["criteria", "sources"],
                script=UI_APPEND,
            ),
        )
    documents: list[str] = [*contracts, "data-model", "criteria"]
    steps.extend((
        _step(
            "review",
            f"Review the specification documents of {name}",
            "Every finding against the implementation criteria is settled",
            [*documents, *reviewed, *upstream],
            agent=REVIEWER,
        ),
        _step(
            "story",
            f"Write the Story document of {name}",
            "The Story names the repository, its items and its specifications",
            documents,
            script=STORY_DOCUMENT_STEP,
        ),
        _step(
            "story-bead",
            f"Write the Story bead of {name}",
            "The Epic has one Story for this repository",
            ["story", *documents, *upstream, *sources],
            script=STORY_WRITE,
        ),
    ))
    return StepGroup(tuple(steps))


def _resource_type(entry: Entry) -> str:
    """Read an entry's resource type.

    Returns:
        The type; empty when the entry has none.

    """
    held: JsonValue = entry.attributes.get(KEY_RESOURCE_TYPE)
    return held if isinstance(held, str) else ""


def story_surfaces(matrix: Matrix, entries: Sequence[EntryId], *, frontend: bool) -> Surfaces:
    """Decide which spec sessions a repository's Story needs, from the kinds of entry it builds.

    Args:
        matrix: The matrix.
        entries: The entries the Story builds.
        frontend: Whether the repository is a frontend repository.

    Returns:
        Contracts when the Story builds an entry of an interface kind (:data:`INTERFACE_KINDS`)
        or infrastructure whose resource type carries an API or event contract; a data model
        when it builds infrastructure whose resource type is a data store; the UI design sources
        when the repository is a frontend repository and the Story builds a component that is
        no AWS resource (a page, a shell, a view or a component they show). An entry the matrix
        does not hold calls for every session.

    """
    found: list[Entry | None] = [matrix.find(entry_id) for entry_id in entries]
    unknown: bool = any(entry is None for entry in found)
    held: list[Entry] = [entry for entry in found if entry is not None]
    infrastructure: list[str] = [_resource_type(entry) for entry in held if entry.kind == KIND_INFRASTRUCTURE]
    interface: bool = any(entry.kind in INTERFACE_KINDS for entry in held) or any(
        kind.startswith(INTERFACE_RESOURCE_PREFIXES) for kind in infrastructure
    )
    store: bool = any(kind.startswith(DATA_STORE_RESOURCE_PREFIXES) for kind in infrastructure)
    ui: bool = any(entry.kind == KIND_COMPONENT and not _resource_type(entry) for entry in held)
    return Surfaces(contracts=unknown or interface, data_model=unknown or store, ui=frontend and (unknown or ui))


def _scope_documents(root: Path, scopes: Sequence[StoryScope]) -> list[JsonValue]:
    """List the architecture documents some story scopes name, each with the headings to read.

    Args:
        root: The architecture root the documents' paths are relative to.
        scopes: The story scopes of the stacks the Story builds in.

    Returns:
        One row per document, in id order: its entry id, its path relative to the architecture
        root, which is the path a citation names (``trd_authoring.cited``), its absolute file,
        which a session opens to read it, and the headings the scopes name in it (none when a
        scope names the document as a whole).

    """
    headings: dict[EntryId, dict[str, None]] = {}
    scope: StoryScope
    for scope in scopes:
        described: list[Described] = [
            *scope["documents"],
            *(found for built in scope["entries"] for found in built["documents"]),
            *(found for binding in scope["constraints"] for found in binding["statedIn"]),
        ]
        for found in described:
            named: dict[str, None] = headings.setdefault(found["document"], {})
            if found["heading"]:
                named[found["heading"]] = None
    rows: list[JsonValue] = []
    for identifier in sorted(headings):
        listed: list[JsonValue] = list(headings[identifier])
        relative: str = identifier.partition(":")[2]
        rows.append({
            "document": identifier,
            "path": relative,
            "file": str(root / relative),
            "headings": listed,
        })
    return rows


def entry_scope(matrix: Matrix, entry_id: EntryId, built_by: Sequence[JsonValue] = ()) -> dict[str, JsonValue]:
    """Decide what a spec covers for one entry the Story builds, from who builds it and its verified state.

    Args:
        matrix: The matrix.
        entry_id: The entry.
        built_by: The ``builtBy`` rows the span recorded for the entry: the Tasks of another Epic
            that build it; empty when this Epic builds it.

    Returns:
        The entry, whether it carries the verified mark, and its scope: ``addition`` with
        ``builtBy`` when another Epic's Task builds it, so the spec states only this Epic's
        addition and links the owner's spec for the rest; else ``delta`` when it is verified, so
        nothing it must be built as has changed since its last build and test and the spec covers
        this Epic's own work for it alone; else ``full`` (a change cleared the flag, or it was
        never built), so the spec covers all the work that brings the build up to the entry's
        approved architecture.

    """
    found: Entry | None = matrix.find(entry_id)
    verified: bool = found is not None and found.verified
    if built_by:
        return {"entry": entry_id, "verified": verified, "scope": SCOPE_ADDITION, "builtBy": list(built_by)}
    return {
        "entry": entry_id,
        "verified": verified,
        "scope": SCOPE_DELTA if verified else SCOPE_FULL,
    }


def build_scopes(matrix: Matrix, entries: Sequence[EntryId], items: Sequence[JsonValue]) -> list[JsonValue]:
    """Decide what the spec covers for each entry a Story builds (:func:`entry_scope`).

    Args:
        matrix: The matrix.
        entries: The entries the Story builds.
        items: The span's items placed in the Story's repository, with the ``builtBy`` of each.

    Returns:
        One ``buildScope`` row per entry, in order.

    """
    owners: dict[str, list[JsonValue]] = {
        str(json_object(item).get("matrixId")): list(check_type(json_object(item).get("builtBy", []), list[JsonValue]))
        for item in items
        if json_object(item).get("builtBy")
    }
    return [entry_scope(matrix, entry, owners.get(entry, [])) for entry in entries]


def component_documents(arch: Path, matrix: Matrix, ids: Sequence[EntryId]) -> list[JsonValue]:
    """List every architecture and design document of the component a Story builds.

    Args:
        arch: The architecture root.
        matrix: The matrix.
        ids: The stacks the Story builds in and the entries it builds there.

    Returns:
        Each document any of them, or anything that belongs to them, is joined to
        (``atw-matrix documents``), once, in id order, with its file under the architecture root.

    """
    found: dict[str, None] = {}
    entry_id: EntryId
    for entry_id in ids:
        view: dict[str, JsonValue] = json_object(documents_view(matrix, entry_id))
        found.update(
            dict.fromkeys(
                check_type(document["id"], str)
                for document in objects(view["documents"])
                if document["kind"] in DOCUMENT_ENTRY_KINDS
            ),
        )
    return [{"document": identifier, "path": str(arch / identifier.partition(":")[2])} for identifier in sorted(found)]


def link_documents(path: Path, documents: Sequence[Mapping[str, JsonValue]]) -> None:
    """End a spec document with the links to the architecture and design documents of its component.

    A section written earlier is replaced, so a rerun writes it once.

    Args:
        path: The spec document.
        documents: The component's documents, as the repository context lists them.

    """
    text: str = path.read_text(encoding="utf-8")
    kept: str = text.split(f"\n{LINKS_HEADING}\n", 1)[0].rstrip()
    links: list[str] = [f"- [{document['document']}]({document['path']})" for document in documents]
    body: list[str] = links or ["- The matrix records no architecture or design document for this component."]
    path.write_text("\n".join((kept, "", LINKS_HEADING, "", *body, "")), encoding="utf-8")


def items_by_story(every_build: Mapping[str, JsonValue]) -> dict[str, list[JsonValue]]:
    """Group what every Story of the Epic builds by the Story's key.

    The span plans one Story per repository, keyed ``S<n>`` in the order its placements name the
    repositories; the items of what the Stories build list the repositories in that order.

    Args:
        every_build: What every Story builds (``hierarchy.story_builds``), by item id.

    Returns:
        Each storyKey with the items of what its Story builds.

    """
    slugs: list[str] = list(dict.fromkeys(str(json_object(item)["slug"]) for item in every_build.values()))
    keys: dict[str, str] = {slug: f"{STORY_KEY_PREFIX}{index}" for index, slug in enumerate(slugs, 1)}
    grouped: dict[str, list[JsonValue]] = {key: [] for key in keys.values()}
    for item in every_build.values():
        grouped[keys[str(json_object(item)["slug"])]].append(item)
    return grouped


def holds_dynamodb(matrix: Matrix, stacks: Collection[EntryId]) -> bool:
    """Tell whether any of some stacks holds a DynamoDB store.

    Args:
        matrix: The matrix.
        stacks: The stacks a Story builds in.

    Returns:
        True when an infrastructure entry whose home is one of the stacks has a resource type
        of DynamoDB (``dynamodb-table``, for example).

    """
    held: frozenset[EntryId] = frozenset(stacks)
    return any(
        isinstance(kind := entry.attributes.get(KEY_RESOURCE_TYPE), str)
        and kind.startswith(DYNAMODB_RESOURCE_PREFIX)
        and matrix.home(entry.id) in held
        for entry in matrix.entries((KIND_INFRASTRUCTURE,))
    )


def story_context(matrix: Matrix, built: Sequence[JsonValue], every_build: Mapping[str, JsonValue]) -> BuildContext:
    """List what a Story depends on.

    Args:
        matrix: The matrix.
        built: The items of what this Story builds.
        every_build: What every Story of the Epic builds, by item id.

    Returns:
        ``repo_scoping.build_context`` for the Story.

    """
    return build_context(matrix, built, items_by_story(every_build))


@dataclass(frozen=True)
class StoryPlan:
    """A Story to write files for.

    Attributes:
        epic: Its Epic.
        path: Its repository's path.
        slug: Its slug.
        frontend: Whether its repository is a frontend repository.
        matrix: The matrix its files are written from.
        every_build: What every Story beside it builds (``hierarchy.story_builds``), by item id.

    """

    epic: str
    path: str
    slug: str
    frontend: bool
    matrix: Matrix
    every_build: Mapping[str, JsonValue]

    @property
    def items(self) -> list[JsonValue]:
        """The items of what this Story builds."""
        return [item for item in self.every_build.values() if json_object(item)["slug"] == self.slug]


class StoryFacts(NamedTuple):
    """What a Story builds, and its repository context."""

    stacks: dict[EntryId, list[EntryId]]
    scopes: list[StoryScope]
    entries: list[EntryId]
    context: dict[str, JsonValue]


def story_facts(story: StoryPlan, arch: Path, sources: Mapping[str, JsonValue]) -> StoryFacts:
    """Gather what a Story's specification is written from.

    Args:
        story: The Story.
        arch: The architecture root.
        sources: The context's ``prd``, ``architectureResult`` and ``designSystem``.

    Returns:
        The stacks it builds in, their story scopes, the entries it builds, and its repository
        context (``spec-context.schema.json``).

    """
    items: list[JsonValue] = story.items
    stacks: dict[EntryId, list[EntryId]] = item_stacks(story.matrix, items)
    scopes: list[StoryScope] = [story_scope(story.matrix, stack, built) for stack, built in stacks.items()]
    depended: BuildContext = story_context(story.matrix, items, story.every_build)
    entries: list[EntryId] = list(dict.fromkeys(entry for built in stacks.values() for entry in built))
    stacked: list[JsonValue] = [{"stack": stack, "entries": list(built)} for stack, built in stacks.items()]
    return StoryFacts(
        stacks,
        scopes,
        entries,
        {
            "epic": story.epic,
            "repoPath": story.path,
            "slug": story.slug,
            "frontend": story.frontend,
            "items": items,
            KEY_STACKS: stacked,
            "documents": _scope_documents(arch, scopes),
            KEY_BUILD_SCOPE: build_scopes(story.matrix, entries, items),
            KEY_COMPONENT_DOCUMENTS: component_documents(arch, story.matrix, [*stacks, *entries]),
            "dependsOn": [json_object(dependency) for dependency in depended["dependsOn"]],
            **sources,
        },
    )


def _write_pack(
    run: StepRun,
    held: Repository,
    matrix: Matrix,
    *,
    ids: Sequence[EntryId],
    scopes: Sequence[StoryScope],
) -> Path:
    """Write one repository's spec pack (``spec-pack.schema.json``) beside its context file.

    Args:
        run: The context step.
        held: The repository.
        matrix: The matrix.
        ids: The stacks the Story builds in and the entries it builds there.
        scopes: The story scopes of those stacks.

    Returns:
        The pack's file.

    """
    constraints: list[JsonValue]
    capabilities: list[JsonValue]
    constraints, capabilities = run.tools.portfolio(SPEC_CONTEXT, scope_bindings, scopes)
    trd: Path = run.inputs.file(ARTIFACT_TRD)
    requirements: list[JsonValue] = run.tools.portfolio(
        SPEC_CONTEXT,
        trd_requirements,
        matrix,
        str(run.bead),
        trd.read_text(encoding="utf-8"),
        constraints,
    )
    files: list[JsonValue] = list(run.tools.portfolio(SPEC_CONTEXT, contract_files, Path(held.path)))
    return write_contract(
        pack_path(spec_context_path(run.context.work, held.slug)),
        {
            "epic": str(run.bead),
            "repoPath": held.path,
            "slug": held.slug,
            "entries": run.tools.portfolio(SPEC_CONTEXT, entry_rows, matrix, ids),
            "constraints": constraints,
            "capabilities": capabilities,
            "trd": {"path": str(trd), "requirements": requirements},
            "contractFiles": files,
        },
        SPEC_PACK_SCHEMA,
    )


needs_params(SPEC_CONTEXT, SPEC_NOT_APPLICABLE)


@script_step(SPEC_CONTEXT)
def context(run: StepRun) -> Completion:
    """Gather what one repository builds, and plan the steps that specify it.

    The context file (``spec-context.schema.json``) holds pointers, never a copy of what the
    matrix or the architect's result holds: each stack the Story builds in with the entries it
    builds there, for the author's own ``atw-matrix story-scope`` and ``atw-matrix uses``; the
    documents and headings those story scopes name; what the spec covers for each entry
    (:func:`entry_scope`); every architecture and design document of the component
    (:func:`component_documents`); what the Story depends on outside what it
    builds (``repo_scoping.build_context``), as ids with their stack and repository; and the
    paths of the PRD and of the architect's result, whose ``facts`` name the documents that hold
    the design the authors carry.

    Beside it the step writes the spec pack (``spec-pack.schema.json``), what the spec sessions
    read instead of the vault and the matrix: the entries with their approved owners, the text
    of every heading the context's ``documents`` name as the vault's last commit holds it, the
    constraints and shared capabilities that bind the entries, the TRD requirements that bind
    them and the contract files the repository holds. It plans the spec sessions the Story's
    entries call for (:func:`story_surfaces`). When another Epic came to own an entry the span
    planned (or stopped owning one) since the span step ran, or the architect's result came to name
    other elements for the Stories, nothing is specified: the span runs
    again (``build_ownership.refuse_ownership_drift``, ``refuse_scope_drift``). When the repository's
    creation is unfinished, the step first makes an attempt, and goes
    on whatever that came to (``repository_creation.finish_if_unfinished``).

    Returns:
        The repository, its context file and its spec pack as artifacts, with the repository's
        other steps planned after this one.

    Raises:
        StepError: The span places no item in the repository, the matrix cannot answer for its
            entries, or the solutions architect's result cannot be read.

    """
    held: Repository = repository_of(dict(run.params()), SPEC_CONTEXT)
    enter_phase(run.context, run.agents.emit, SPEC_AUTHORING_PHASE, SPEC_CONTEXT, held.path)
    refuse_ownership_drift(run, SPEC_CONTEXT)
    refuse_scope_drift(run, SPEC_CONTEXT)
    finish_if_unfinished(run, Path(held.path).name)
    every_build: dict[str, JsonValue] = json_object(
        run.tools.portfolio(SPEC_CONTEXT, hierarchy.story_builds, span_files(run.inputs)),
    )
    if all(json_object(item)["slug"] != held.slug for item in every_build.values()):
        raise StepError(SPEC_CONTEXT, OTHER_CAUSE, (f"the span places no item in {held.path}",))
    matrix: Matrix = run.tools.portfolio_read(SPEC_CONTEXT, read_matrix, matrix_path(None, os.environ))
    found: StoryFacts = run.tools.portfolio(
        SPEC_CONTEXT,
        story_facts,
        StoryPlan(str(run.bead), held.path, held.slug, held.frontend, matrix, every_build),
        architecture_root(run),
        context_sources(run, Path(read_context(run)["resultPath"])),
    )
    path: Path = write_contract(spec_context_path(run.context.work, held.slug), found.context, SPEC_CONTEXT_SCHEMA)
    documents: list[JsonValue] = check_type(found.context["documents"], list[JsonValue])
    return Completion(
        artifacts=(
            value_artifact(REPOSITORY, held.facts()),
            file_artifact(CONTEXT, path),
            file_artifact(DESIGN_VALUES, design_values(documents, design_values_path(path))),
            file_artifact(
                SPEC_PACK,
                _write_pack(run, held, matrix, ids=[*found.stacks, *found.entries], scopes=found.scopes),
            ),
        ),
        add=(
            _repository_steps(
                run,
                held,
                run.tools.portfolio(SPEC_CONTEXT, story_surfaces, matrix, found.entries, frontend=held.frontend),
                dynamodb=run.tools.portfolio(SPEC_CONTEXT, holds_dynamodb, matrix, list(found.stacks)),
            ),
        ),
    )


@script_step(SPEC_NOT_APPLICABLE)
def not_applicable(run: StepRun) -> Completion:
    """Write the contracts or the data model of a repository whose Story builds nothing it specifies.

    The document has the front matter every spec document has, with no citation and with every
    ``addition`` entry of the context under ``usedAsBuilt``, since it specifies no addition to any,
    and lists what the Story builds, so the criteria, the review and the Story read it as they
    read an authored one.

    Returns:
        The document, recorded under its artifact name.

    Raises:
        StepError: The step names no document a script writes in place of a session.

    """
    held: Repository = repository(run.inputs)
    name: JsonValue = run.params().get(KEY_DOCUMENT)
    if not isinstance(name, str) or name not in NOT_APPLICABLE_SUBJECT:
        raise StepError(SPEC_NOT_APPLICABLE, OTHER_CAUSE, (f"no spec document a script writes: {name!r}",))
    built: list[dict[str, JsonValue]] = objects(strict_json(run.inputs.file(SPEC_PACK))["entries"])
    path: Path = document_file(run, held, name)
    used: set[str] = addition_entries(run.inputs.file(CONTEXT))
    path.write_text(not_applicable_text(name, Path(held.path).name, built, used), encoding="utf-8")
    return Completion(artifacts=(file_artifact(name, path),))


def not_applicable_text(
    name: str,
    repository_name: str,
    built: Sequence[Mapping[str, JsonValue]],
    used: Collection[str],
) -> str:
    """Write the contracts or the data model of a Story that builds nothing it specifies.

    Args:
        name: The document, one of :data:`NOT_APPLICABLE_SUBJECT`.
        repository_name: The name of the Story's repository.
        built: The entries the Story builds (``entry_rows``).
        used: The ``addition`` entries of its repository context.

    Returns:
        The document.

    """
    lines: list[str] = [
        "---",
        "decisionIds: []",
        f"usedAsBuilt: {json.dumps(sorted(used))}",
        "---",
        "",
        f"# {DOCUMENT_TITLE[name]} of {repository_name}",
        "",
        f"This repository's Story builds no {NOT_APPLICABLE_SUBJECT[name]}, so this document specifies none.",
        "What the Story builds:",
        "",
        *(
            f"- {entry['id']} ({', '.join(str(entry[key]) for key in ('kind', 'resourceType') if entry[key])})"
            for entry in built
        ),
        "",
    ]
    return "\n".join(lines)


@script_step(UI_BUNDLES)
def bundles(run: StepRun) -> Completion:
    """List the UI bundles the owner supplied, for the author that chooses design sources.

    Returns:
        The listing file.

    """
    held: Repository = repository(run.inputs)
    dispatch: DispatchArguments = dispatch_arguments()
    packages: str | None = check_type(design_system(run).get(dispatch.DS_PACKAGES_DIR), str | None)
    listed: dict[str, JsonValue] = json_object(run.tools.portfolio(UI_BUNDLES, cdsbundles.list_bundles, packages))
    path: Path = write_contract(run.context.work / f"spec-{held.slug}.bundles.json", listed, UI_BUNDLES_SCHEMA)
    return Completion(artifacts=(file_artifact(UI_BUNDLE_LIST, path),))


@agent_step(UI_SELECTOR)
def ui_sources(run: StepRun) -> AgentLaunch:
    """Build the session that chooses the design source of each UI item of a frontend repository.

    Returns:
        The launch: the choices as the selector wrote them, checked against the spec-ui schema.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, SPEC_AUTHORING_PHASE, UI_SELECTOR, held.path)

    def accept(_accepted: StepRun, output: Path) -> Completion:
        return Completion(artifacts=(file_artifact(UI_CANDIDATE, output),))

    return AgentLaunch(
        output=run.context.work / "candidates" / f"spec-{held.slug}.ui.json",
        validate=run.tools.plugin / UI_SCHEMA,
        outcome="UI design sources for what this repository's Story builds.",
        accept=accept,
        add_dirs=author_dirs(run, held),
        files=(
            *((label, run.inputs.file(label)) for label in (ARTIFACT_TRD, ARTIFACT_SPAN, ARTIFACT_ELEMENTS)),
            (UI_BUNDLE_LIST, run.inputs.file(UI_BUNDLE_LIST)),
            (CONTEXT, run.inputs.file(CONTEXT)),
        ),
        hand_inputs=False,
    )


@script_step(UI_NORMALIZE)
def normalize(run: StepRun) -> Completion:
    """Keep the UI choices of what the Story builds and replace a bundle that cannot be built from.

    Returns:
        The UI sources file, and the warnings the normalization raised.

    """
    held: Repository = repository(run.inputs)
    every_build: set[str] = {
        check_type(item[KEY_ID], str) for item in objects(strict_json(run.inputs.file(CONTEXT))["items"])
    }
    normalized: dict[str, JsonValue] = normalize_ui(
        strict_json(run.inputs.file(UI_CANDIDATE)),
        every_build,
        strict_json(run.inputs.file(UI_BUNDLE_LIST)),
        run.tools,
    )
    normalized[KEY_MOCKS_DIR] = design_system(run).get(dispatch_arguments().DS_MOCKS_DIR)
    path: Path = run.context.work / f"spec-{held.slug}.ui.json"
    write_json(path, normalized)
    return Completion(artifacts=(file_artifact(UI_SOURCES, path), value_artifact(WARNINGS, normalized["warnings"])))


def author_documents(run: StepRun) -> list[str]:
    """Name the spec documents an author step works on.

    Returns:
        The documents the planning step named, by artifact name, in the order they are written.

    Raises:
        StepError: The step names no spec document.

    """
    named: JsonValue = run.params().get(KEY_DOCUMENTS)
    if not isinstance(named, list) or not named or any(name not in SUFFIX for name in named):
        evidence: str = f"step {run.step['id']} names no spec document to work on: {named!r}"
        raise StepError(run.inputs.stage, OTHER_CAUSE, (evidence,))
    return [check_type(name, str) for name in named]


def documents_check(run: StepRun, held: Repository, names: Sequence[str]) -> OutputValidator:
    """Give the check every spec document a session works on must pass each time it has written them.

    Returns:
        A check that runs :func:`document_check` on every document's file, whichever path it is
        called with, and returns the citations and warnings of the documents that have them. A
        document that fails does not stop the others from being checked (``check_files``): the
        check raises one ``OutputFilesError`` stating every problem of every document that
        failed, each naming its document, so the session's one correction is handed all of them.

    """
    checks: list[tuple[Path, OutputValidator]] = [
        (document_file(run, held, name), document_check(run, name)) for name in names
    ]

    def check(_output: Path) -> tuple[list[str], list[str]] | None:
        results: list[ValidationResult] = check_files(checks)
        found: list[tuple[list[str], list[str]]] = [result for result in results if isinstance(result, tuple)]
        if not found:
            return None
        return [cite for result in found for cite in result[0]], [warning for result in found for warning in result[1]]

    return check


def spec_document(run: StepRun) -> AgentLaunch:
    """Build the session that writes the spec documents an author step names, in order.

    The data-model author writes the data model. The contracts author writes the contracts, when
    the Story needs them, and then the acceptance criteria, in one session, so the criteria are
    written by the session that knows the contracts; the session's output is the last document it
    writes, and the request names the path of each. The documents' citations stay in the documents
    and on the Story (``decisionIds``); nothing is recorded in the matrix, whose architecture side
    only arc42 and the architect write.

    Returns:
        The launch: the last document at its file in the work directory, with every document's check.

    """
    held: Repository = repository(run.inputs)
    names: list[str] = author_documents(run)
    enter_phase(run.context, run.agents.emit, SPEC_AUTHORING_PHASE, "-".join(names), held.path)

    def accept(_accepted: StepRun, _output: Path) -> Completion:
        return Completion(artifacts=tuple(file_artifact(name, document_file(run, held, name)) for name in names))

    written: str = "; then ".join(f"{WRITTEN_AS[name]} at {document_file(run, held, name)}" for name in names)
    return AgentLaunch(
        output=document_file(run, held, names[-1]),
        validate=documents_check(run, held, names),
        outcome=" ".join(OUTCOME[name] for name in names),
        accept=accept,
        add_dirs=author_dirs(run, held),
        files=author_files(run, names),
        request=f"{run.step['description']}. Write {written}.",
        hand_inputs=False,
    )


@script_step(UI_APPEND)
def ui_section(run: StepRun) -> Completion:
    """Write the UI design sources section at the end of a frontend repository's contracts.

    Returns:
        The contracts document, which now names the design source of each UI item.

    """
    spec: Path = run.inputs.file(SPEC)
    run.tools.portfolio(UI_APPEND, specui.spec_ui_append, spec, run.inputs.file(UI_SOURCES))
    return Completion(artifacts=(file_artifact(SPEC, spec),))


def built_line(item: Mapping[str, JsonValue], names: Mapping[str, str], matrix: Matrix) -> str:
    """Render one thing a Story builds, as its Story document lists it.

    An event that names no publisher or no trigger raises ``ValueError`` from
    ``hierarchy.event_text``.

    Args:
        item: The item, as the repository context lists it.
        names: The name of each item of the Story, by item id.
        matrix: The matrix, which gives the purpose of an item that is not an event.

    Returns:
        For an event (an item with a ``trigger``), ``<id>: <name>, published by <publishers>
        when <trigger>``; for any other item, ``<id>: <name>: <purpose>``, or ``<id>: <name>``
        when the matrix gives it no purpose.

    """
    item_id: str = check_type(item[KEY_ID], str)
    name: str = check_type(item[KEY_ELEMENT], str)
    trigger: JsonValue = item.get(KEY_TRIGGER)
    if isinstance(trigger, str):
        published_by: list[str] = strings(item.get(KEY_PUBLISHED_BY) or [])
        return hierarchy.event_text(item_id, name, hierarchy.publisher_names(published_by, names), trigger)
    matrix_id: JsonValue = item.get(KEY_MATRIX_ID)
    found: Entry | None = matrix.find(as_entry_id(matrix_id)) if isinstance(matrix_id, str) else None
    purpose: str = "" if found is None else found.purpose.strip()
    return f"{item_id}: {name}: {purpose}" if purpose else f"{item_id}: {name}"


def story_contents(
    documents: Sequence[Path],
    context_file: Path,
    title: str,
    matrix: Matrix,
    arch: Path,
) -> dict[str, JsonValue]:
    """End a Story's specification documents with their links, and state its Story document.

    Args:
        documents: Its contracts, data model and criteria.
        context_file: Its repository context.
        title: What its title says after its repository's name.
        matrix: The matrix.
        arch: The architecture root.

    Returns:
        The Story document (``story-document.schema.json``).

    """
    held: dict[str, JsonValue] = json_object(strict_json(context_file))
    items: list[dict[str, JsonValue]] = objects(held["items"])
    component: list[dict[str, JsonValue]] = objects(held[KEY_COMPONENT_DOCUMENTS])
    for written in documents:
        link_documents(written, component)
    citations: list[JsonValue] = list(
        dict.fromkeys(
            value.strip()
            for path in documents[:2]
            for value in document(path, matrix, SPEC_FRONT_MATTER, arch)[0]
            if value.strip()
        ),
    )
    contracts, data_model, criteria = documents
    used: list[JsonValue] = list(story_used_as_built(contracts, data_model, criteria))
    names: dict[str, str] = {check_type(item[KEY_ID], str): check_type(item[KEY_ELEMENT], str) for item in items}
    lines: list[str] = [
        f"Repository: {held['repoPath']}",
        "",
        "What the Story builds:",
        *(f"- {built_line(item, names, matrix)}" for item in items),
        "",
        *([USED_AS_BUILT_HEADING, *(f"- {entry}" for entry in used), ""] if used else []),
        "Specifications:",
        *(f"- {path}" for path in documents),
        "",
        "Architecture and design documents:",
        *(f"- {found['path']}" for found in component),
    ]
    return {
        "title": f"{Path(str(held['repoPath'])).name}: {title}",
        "description": "\n".join(lines),
        "decisionIds": citations,
        "usedAsBuilt": used,
    }


@script_step(STORY_DOCUMENT_STEP)
def story_document(run: StepRun) -> Completion:
    """Write the Story document of one repository from its reviewed spec documents.

    Each spec document first gets its last section, the links to the architecture and design
    documents of the component it covers (:func:`link_documents`), once every correction is made.

    Returns:
        The Story document and the architecture citations its Story carries.

    """
    held: Repository = repository(run.inputs)
    documents: list[Path] = [run.inputs.file(name) for name in (SPEC, DATA_MODEL, CRITERIA)]
    dispatch: DispatchArguments = dispatch_arguments()
    matrix: Matrix = run.tools.portfolio_read(STORY_DOCUMENT_STEP, read_matrix, matrix_path(None, os.environ))
    prd: dict[str, JsonValue] = json_object(run.context.args[dispatch.KEY_PRD])
    stated: dict[str, JsonValue] = story_contents(
        documents,
        run.inputs.file(CONTEXT),
        str(prd.get(dispatch.PRD_TITLE) or run.bead),
        matrix,
        architecture_root(run),
    )
    path: Path = write_contract(story_document_path(run.context.work, held.slug), stated, STORY_DOCUMENT_SCHEMA)
    decisions: JsonValue = stated["decisionIds"]
    return Completion(artifacts=(file_artifact(STORY_DOCUMENT, path), value_artifact(DECISION_IDS, decisions)))


def _task_steps(run: StepRun, held: Repository) -> StepGroup:
    """Plan the Tasks container of one repository with its first step.

    Returns:
        The container, under the Tasks container, named for the repository; its context step is
        handed everything the repository's spec steps recorded.

    """
    name: str = Path(held.path).name
    specified: Step | None = step_journal.parent_step(run.journal(), run.step["id"])
    handed: list[str] = [] if specified is None else [specified["id"]]
    first: StepPlan = {
        "description": f"Gather what the Tasks of {name} are decomposed from",
        "purpose": "The decomposer knows the items, the Tasks that exist and the steps that follow",
        "script": TASK_CONTEXT,
        "inputs": [*handed, *run.step.get("inputs", [])],
    }
    container: StepPlan = {"description": name, "purpose": TASKS_PURPOSE}
    return StepGroup(
        (NewStep(container, children=(NewStep(first, held.facts()),)),),
        UNDER_CONTAINER,
        run.step_named(TASKS_CONTAINER)["id"],
    )


@script_step(STORY_WRITE)
def story_bead(run: StepRun) -> Completion:
    """Refresh the Story bead of one repository when it exists, and plan its Tasks.

    The Story is found by its elaboration key under the Epic. A Story bead is created only with
    its Tasks, by the Task write (``beadwrite.write_story_tasks``), which also creates its
    journal, so here a Story that does not exist yet has an empty id and nothing is created.

    Returns:
        The Story as the dispatch reports it and the write's summary; the repository's Tasks
        container is planned under the Tasks container.

    """
    held: Repository = repository(run.inputs)
    enter_phase(run.context, run.agents.emit, SPEC_AUTHORING_PHASE, STORY_WRITE, held.path)
    files: hierarchy.StoryFiles = story_files(run.inputs)
    control: Path = control_repository()

    def attempt() -> dict[str, JsonValue]:
        records: list[dict[str, JsonValue]] = run.tools.portfolio_read_async(
            STORY_WRITE,
            beadgraph.children,
            beadgraph.bd_port(control),
            run.bead,
            "story",
        )
        stories: list[beadgraph.Bead] = [beadgraph.bead_of(record) for record in records]
        matching: beadgraph.Bead | None = next(
            (story for story in stories if story.metadata.get(KEY_ELAB_KEY) == f"story:{files.slug}"),
            None,
        )
        if matching is not None:
            records.extend(
                run.tools.portfolio_read_async(
                    STORY_WRITE,
                    beadgraph.children,
                    beadgraph.bd_port(control),
                    matching.id,
                    "task",
                ),
            )
        graph: beadgraph.Graph = beadgraph.Graph(
            beads={str(record["id"]): beadgraph.bead_of(record) for record in records},
            source="bd list --parent",
            records=records,
        )
        writer: beadgraph.Writer = beadgraph.Writer(beadgraph.bd_port(control))
        return json_object(
            run.tools.portfolio_async(
                STORY_WRITE,
                beadwrite.write_story,
                graph,
                writer,
                run.bead,
                files,
                root=project_root(),
            ),
        )

    written: dict[str, JsonValue] = run.tools.operation(STORY_WRITE, attempt)
    bead: dict[str, JsonValue] = json_object(written["story"])
    identifier: str = check_type(bead["id"], str)
    story: dict[str, JsonValue] = {
        "key": held.story_key,
        "type": "story",
        "id": identifier,
        "elabKey": bead["elabKey"],
        "title": bead["title"],
        "descriptionPath": f"{files.story}#/description",
        "repoPath": held.path,
        "parentEpicKey": run.bead,
    }
    if identifier:
        handed: list[Artifact] = handed_on(run.inputs)
        create_child_journal(run.journal_path.parent, BeadId(identifier), BEAD_TYPE_STORY, [creating(run)], handed)
    carried: list[JsonValue] = list(strings(bead["decisionIds"]))
    return Completion(
        artifacts=(
            value_artifact(STORY, story),
            value_artifact(STORY_SUMMARY, written["summary"]),
            value_artifact(DECISION_IDS, carried),
        ),
        add=(_task_steps(run, held),),
    )
