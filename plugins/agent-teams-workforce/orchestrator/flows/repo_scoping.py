"""Read what the Epic's Stories build from the architect's result, and create a repository it needs and lacks.

What a Story builds is what the architect's result names, and nothing more: every
architecture-side element it lists under ``addedOrChangedElements``, which the Epic's
architecture adds or changes, and every existing element it names under
``unchangedWorkElements``, where the Epic has work that leaves the element's architecture as it
is, such as the wording of a page. Either list may be empty, and an Epic can have both. An
element is built in the stack the architecture side places it in
(``matrixtraverse.authority_holder``). An event has no home: it is built in each stack that
holds one of its producers, as one item per stack, and that item carries the event's
description and the producers in that stack as information, never as further work. The matrix
is used only to find those stacks, each stack's repository, the documents that describe each
element and the architecture-side dependencies between them. Everything else the Epic reaches
is context, never work. No session is started. A repository that a stack the Stories build in
lacks is named by the project's naming command, recorded on the stack, and created by the
``polyrepo`` tool, which takes its template from the name; a stack no Story builds in is never
touched.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, TypedDict

import yaml

# The driver surface and the placement contract are defined once, in their skills.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "resource-naming" / "scripts"))
import beadgraph
import buildowner
import hierarchy
from driver_surface_types import CONTROL_REPO_ENV
from matrix_contract import (
    AUTHORITY_SIDE,
    FAMILY_DEPENDENCY,
    KIND_EVENT,
    KIND_STACK,
    LOCK_DIRECTORY,
    LOCK_SUFFIX,
    NO_BUILD_ORDER_KINDS,
    REL_DESCRIBED_BY,
    RUNTIME_ONLY_KINDS,
    SIDE_REPOSITORY,
    Entry,
    EntryId,
    MatrixError,
    Relationship,
    RelationshipKind,
    family_kinds,
)
from matrixstore import Matrix, as_entry_id, matrix_path, read_matrix, update_matrix
from matrixtasks import TaskBead, tasks_of
from matrixtraverse import (
    ATTR_APP,
    ATTR_REPOSITORY,
    authority_holder,
    build_home,
    holder,
    stack_type,
)
from matrixwrite import put
from naming_command import (
    NamingAnswer,
    NamingCommandError,
    check_repository,
    produced,
    require_naming_command,
    run_naming,
    violations_text,
)
from placement_contract import (
    KEY_ITEM_IDS,
    KEY_MISSING_REPOS,
    KEY_NAME,
    KEY_PLACEMENTS,
    KEY_PURPOSE,
    KEY_REPO_PATH,
    MissingRepo,
    Placement,
    PlacementRuling,
)
from target_contract import (
    KEY_MATRIX_ID,
    KIND_IMPLEMENTATION_GAP,
    DeltaItem,
    DeltaResult,
)
from typeguard import CollectionCheckStrategy, check_type, typechecked

from orchestrator.core import step_journal
from orchestrator.core.agent_context import SessionSetupError
from orchestrator.core.driver_contracts import dispatch_arguments
from orchestrator.core.handback import failure_for
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.journal_registry import script_step
from orchestrator.core.journal_steps import Completion, NewStep, StepGroup, StepRun, file_artifact, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import file_lock, seconds
from orchestrator.core.tools import Tools, env_path
from orchestrator.flows.architecture_files import read_context, read_result
from orchestrator.flows.elaboration_files import (
    ARTIFACT_CREATION,
    ARTIFACT_ELEMENTS,
    ARTIFACT_REPOSITORIES,
    ARTIFACT_SPAN,
    SPEC_CONTEXT,
    control_repository,
)
from orchestrator.flows.elaboration_support import REPO_SCOPING_PHASE, enter_phase
from orchestrator.flows.repo_placement import forbidden

# isort: split
from step_journal_contract import KIND_VALUE, PLANNED_FOR_PREFIX, StepId

if TYPE_CHECKING:
    from architecture_work_contract import ArchitectureResult
    from step_journal_contract import Artifact, Journal, Step, StepPlan

SPAN: Final = "atw-matrix epic --closure"
"""The script key of the span step."""
SPAN_DESCRIPTION: Final = "Read the repositories this Epic involves from the matrix"
SPAN_PURPOSE: Final = "The repository span and the entries each repository builds come from the matrix"
SPECS_PURPOSE: Final = "The repository has one reviewed spec set and one Story"
SPAN_FILE: Final = "repo-scoping.json"
EPIC_NAMED: Final = re.compile(r"\b(?:requirement|epic):([^/\s:]+)")
"""An Epic a span problem names, through one of its requirements or its own entry."""
ELEMENTS_FILE: Final = "span-elements.json"
"""The files the span step writes in the Epic's work directory: the placements and the items."""
CONTEXT_PURPOSE: Final = "The items this repository builds and the steps that specify them are known"
CREATION_STAGE: Final = "repo-creation"
CREATE_TIMEOUT_ENV: Final = "ATW_REPO_CREATE_TIMEOUT"
CREATE_TIMEOUT: Final = 3600.0
"""Seconds ``polyrepo create`` may take: its own environment setup alone may take 1800 and a synth 900."""
CREATE_LOCK_PREFIX: Final = "repo-create-"
"""The lock file of a repository's creation, beside the matrix's lock, is this prefix and the name."""
PRESENT_WHERE: Final[tuple[str, ...]] = ("disk", "github", "manifest")
"""Where a repository that exists is present: its clone, GitHub and the manifest."""
CREATE_PROBLEMS: Final[tuple[str, ...]] = (
    "format_error",
    "matrix_error",
    "beads_error",
    "gitnexus_error",
)
"""The steps of ``polyrepo create`` after the push to GitHub whose failure leaves the repository made."""
WEB_TYPE: Final = "web"
"""The stack type of a web front-end build, as the project's naming standard lists it."""
POLYREPO_CONFIG_ENV: Final = "POLYREPO_CONFIG"
POLYREPO_CONFIG: Final = Path(".polyrepo") / "config.yaml"
GITHUB_OWNER: Final = "github_owner"
"""The ``polyrepo`` tool's configuration file, the variable that names it, and its key of the GitHub organisation."""
EVIDENCE_RESULT: Final = "architecture result"
"""The evidence of every item: the architect's result lists it under addedOrChangedElements or unchangedWorkElements."""
FIELD_ADDED_OR_CHANGED: Final = "addedOrChangedElements"
FIELD_UNCHANGED_WORK: Final = "unchangedWorkElements"
"""The fields of the architect's result that name what the Epic's Stories build."""
CONTEXT_DEPENDENCY_KINDS: Final[frozenset[RelationshipKind]] = frozenset(
    kind for kind in family_kinds(FAMILY_DEPENDENCY) if kind not in NO_BUILD_ORDER_KINDS - RUNTIME_ONLY_KINDS
)
"""The dependency relationships a Story's Tasks are handed as what they depend on (``build_context``):
every build need and every call."""
BUILD_DEPENDENCY_KINDS: Final[frozenset[RelationshipKind]] = frozenset(
    kind for kind in family_kinds(FAMILY_DEPENDENCY) if kind not in NO_BUILD_ORDER_KINDS
)
"""The dependency relationships that make one build need another (``NO_BUILD_ORDER_KINDS`` states the rule)."""
NAMING_REPOSITORY: Final = "repository"
NAMING_STACK: Final = "cdk-stack"
"""The naming command's kinds of a repository name and of the stack name it is converted from."""


DependsOn = TypedDict(
    "DependsOn",
    {
        "from": str,
        "kind": str,
        "to": str,
        "toKind": str,
        "side": str,
        "stack": str | None,
        "repository": str | None,
        "builtBy": str | None,
    },
)
"""One dependency of something a Story builds on something it does not build: context, never work.

``side`` is the side that states the relationship (a repository-side one is a hint read from
code); ``builtBy`` is the storyKey of another Story of the Epic whose items include ``to``, or,
when ``to`` is a stack or a layer or package homed in one, that builds in that stack.
"""


class BuildContext(TypedDict):
    """What a Story's Tasks depend on outside what the Story builds."""

    dependsOn: list[DependsOn]


@dataclass(frozen=True, slots=True)
class RepositoryStacks:
    """The stacks of the span that name one repository, with what the stacks say about it."""

    name: str
    stacks: tuple[EntryId, ...]
    apps: tuple[str, ...]
    """The ``app`` of each stack, without repeats."""
    types: tuple[str, ...]
    """The type of each stack, the last token of its name, without repeats: it marks a web front end."""
    purpose: str
    """The stacks' purposes, joined."""


def _objects(value: object) -> list[dict[str, JsonValue]]:
    return check_type(value, list[dict[str, JsonValue]], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def inventory(tools: Tools, name: str | None = None) -> dict[str, JsonValue]:
    """Read the repository inventory and validate its row collection, without fetching any repository.

    Args:
        tools: The step's tools.
        name: The one repository to read (``polyrepo inventory --all --name``), wherever it is
            present; None reads every one on disk.

    Returns:
        The inventory object the ``polyrepo`` tool printed.

    """
    named: list[str] = ["--all", "--name", name] if name else []
    result = tools.polyrepo(["inventory", "--no-fetch", *named], stage=REPO_SCOPING_PHASE)
    value = json_object(json.loads(result.stdout))
    _objects(value["repos"])
    return value


def _naming_preflight(missing: Sequence[MissingRepo]) -> str | None:
    """Check, before any repository is created, that the naming command accepts every name to create.

    Returns:
        Each refused name with the naming command's violations; None when every name is accepted.

    """
    refused: list[str] = []
    for repo in missing:
        check = check_repository(repo[KEY_NAME])
        if not check.valid:
            refused.append(f"{check.name} ({check.problem})")
    if not refused:
        return None
    return (
        "The naming command refuses the repository names the matrix's stacks state: "
        + "; ".join(refused)
        + ". Correct each stack's repository attribute to a name the naming command gives."
    )


def _polyrepo_config() -> Path:
    """Find the ``polyrepo`` tool's configuration file the way the tool finds it.

    ``$POLYREPO_CONFIG`` first, then ``.polyrepo/config.yaml`` in the working directory or a
    folder above it, then in the control repository.

    Returns:
        The configuration file.

    Raises:
        SessionSetupError: No configuration file is found.

    """
    named: str = os.environ.get(POLYREPO_CONFIG_ENV, "").strip()
    here: Path = Path.cwd().resolve()
    candidates: list[Path] = [Path(named)] if named else []
    candidates.extend(folder / POLYREPO_CONFIG for folder in (here, *here.parents))
    candidates.append(env_path(CONTROL_REPO_ENV) / POLYREPO_CONFIG)
    found: Path | None = next((candidate for candidate in candidates if candidate.is_file()), None)
    if found is None:
        message: str = (
            f"no {POLYREPO_CONFIG} found (${POLYREPO_CONFIG_ENV}, the working directory or the control repository)"
        )
        raise SessionSetupError(message)
    return found


def github_organisation() -> str:
    """Read the GitHub organisation repositories are created in, as the ``polyrepo`` tool's configuration states it.

    Returns:
        The configuration's ``github_owner``.

    Raises:
        SessionSetupError: The configuration states no ``github_owner``.

    """
    config: Path = _polyrepo_config()
    settings: object = yaml.safe_load(config.read_text(encoding="utf-8"))
    owner: object = settings.get(GITHUB_OWNER) if isinstance(settings, dict) else None
    if not isinstance(owner, str) or not owner.strip():
        message: str = f"{config} states no {GITHUB_OWNER}: the GitHub organisation repositories are created in"
        raise SessionSetupError(message)
    return owner.strip()


def _preflight(tools: Tools, owner: str) -> None:
    """Check that the GitHub CLI is signed in as an active member of the organisation.

    Raises:
        SessionSetupError: It is not: this machine is not set up to create a repository.

    """
    signed_in = tools.command(["gh", "auth", "status"], stage=CREATION_STAGE, check=False)
    if signed_in.exit:
        message: str = f"the GitHub CLI is not signed in on this machine: {signed_in.stderr.strip()}"
        raise SessionSetupError(message)
    membership = tools.command(
        ["gh", "api", f"user/memberships/orgs/{owner}", "--jq", ".state"],
        stage=CREATION_STAGE,
        check=False,
    )
    if membership.exit or membership.stdout.strip() != "active":
        state: str = membership.stdout.strip() or membership.stderr.strip()
        message = f"the signed-in GitHub account is not an active member of {owner}: {state}"
        raise SessionSetupError(message)


def _record_repository(stacks: Sequence[EntryId], created: str) -> None:
    """Record the repository that was created on each stack that named another.

    The fact is read from the repository that now exists, so it is stated from the repository
    side, which leaves each stack's own side, name and purpose as they are.
    """

    def change(matrix: Matrix) -> None:
        stack: EntryId
        for stack in stacks:
            put(matrix, KIND_STACK, SIDE_REPOSITORY, entry_id=stack, attributes={ATTR_REPOSITORY: created})

    update_matrix(matrix_path(None, os.environ), change)


def _create(missing: MissingRepo, tools: Tools, home: RepositoryStacks) -> dict[str, JsonValue]:
    """Create one repository with the ``polyrepo`` tool, in the app space its stacks name.

    The tool runs once, with no retry: a second attempt finds the repository it half made. Its
    success is judged from the JSON object it prints, not its exit status: the repository is made
    when the object names its absolute path, no ``error`` (the error of a step that stops before
    or at the push to GitHub) and no unfinished creation (``create_unfinished``). Another later
    step's failure (:data:`CREATE_PROBLEMS`) leaves the repository made and is kept in the outcome.

    Any other output fails the step, and the next dispatch runs ``create`` again, which finishes
    what is left.

    Returns:
        The path of the new clone, and the problems of the steps after the push.

    """
    name: str = missing[KEY_NAME]
    result = tools.polyrepo(
        ["create", name, "--space", min(home.apps)],
        stage=CREATION_STAGE,
        timeout=seconds(CREATE_TIMEOUT_ENV, CREATE_TIMEOUT),
        retry=False,
        check=False,
    )
    try:
        value = json_object(json.loads(result.stdout))
    except ValueError:
        raise tools.failure(CREATION_STAGE, OTHER_CAUSE, result.to_json()) from None
    path = check_type(value.get("path"), str | None)
    if value.get("error") or value.get("create_unfinished") or not path or not Path(path).is_absolute():
        raise tools.failure(CREATION_STAGE, OTHER_CAUSE, {**result.to_json(), "result": value})
    created = check_type(value.get("repo"), str | None)
    if created and created != name:
        tools.portfolio(CREATION_STAGE, _record_repository, home.stacks, created)
    problems: list[JsonValue] = [f"{key}: {value[key]}" for key in CREATE_PROBLEMS if value.get(key)]
    return {KEY_REPO_PATH: path, "existed": False, "problems": problems}


def _creation_lock(name: str) -> Path:
    """Name the lock file that one repository's creation holds, beside the matrix's lock.

    Returns:
        The lock file, named for the repository without case.

    """
    return matrix_path(None, os.environ).parent / LOCK_DIRECTORY / f"{CREATE_LOCK_PREFIX}{name.casefold()}{LOCK_SUFFIX}"


def _existing_path(row: Mapping[str, JsonValue]) -> str | None:
    """Read the path of a repository that exists in full, from its inventory row.

    Returns:
        Its path when it is cloned, on GitHub and in the manifest (:data:`PRESENT_WHERE`), its
        creation is finished and it has a commit; None otherwise.

    """
    present: dict[str, JsonValue] = json_object(row.get("present") or {})
    path: JsonValue = row.get("path")
    if not isinstance(path, str) or not path or row.get("create_unfinished") or not row.get("last_commit"):
        return None
    return path if all(present.get(place) for place in PRESENT_WHERE) else None


def _present(tools: Tools, name: str) -> str | None:
    """Read whether a repository exists in full now, from a fresh inventory of that one name.

    Returns:
        Its path (:func:`_existing_path`), or None.

    """
    folded: str = name.casefold()
    rows: list[dict[str, JsonValue]] = _objects(inventory(tools, name)["repos"])
    return next((_existing_path(row) for row in rows if check_type(row["name"], str).casefold() == folded), None)


def _ensure_repository(
    missing: MissingRepo,
    tools: Tools,
    home: RepositoryStacks,
    owner: str,
    *,
    preflight_done: bool,
) -> tuple[dict[str, JsonValue], bool]:
    """Use the repository when it exists in full, or create it, under the lock of its creation.

    The inventory is read again under the lock, so a repository another Epic created while this
    one waited is used, not created twice. A repository is used only when it exists in full
    (:func:`_existing_path`); any other is created, since ``polyrepo create`` completes a
    repository an earlier run made in part.

    Returns:
        The outcome (the path) and whether GitHub access was verified.

    """
    name: str = missing[KEY_NAME]
    with file_lock(_creation_lock(name), seconds(CREATE_TIMEOUT_ENV, CREATE_TIMEOUT) * 2):
        existing: str | None = _present(tools, name)
        if existing is not None:
            return {KEY_REPO_PATH: existing, "existed": True}, preflight_done
        if not preflight_done:
            _preflight(tools, owner)
        return _create(missing, tools, home), True


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def create_repositories(
    ruling: PlacementRuling,
    tools: Tools,
    homes: Mapping[str, RepositoryStacks],
    owner: str,
    work: Path,
) -> dict[str, JsonValue]:
    """Create the repositories the span names and the inventory lacks, after verifying GitHub access.

    Every failure is recorded in the creation record and fails the step, so the next dispatch runs
    the step again and creates what is still missing.

    Args:
        ruling: The span, whose missing repositories are created.
        tools: The step's tools.
        homes: The stacks of the span by the repository each names (:func:`repository_stacks`).
        owner: The GitHub organisation the repositories are created in.
        work: The Epic's work directory, where the creation record is written.

    Returns:
        Measured creation results.

    Raises:
        StepError: The naming command refuses a repository name (checked for every name before any
            is created), or a deterministic repository operation fails.
        SessionSetupError: The GitHub CLI is not signed in as an active member of the organisation.
        ValueError: Repository output is invalid.
        OSError: A repository operation cannot access a required resource.
        KeyError: A required repository field is absent.

    """
    created: list[dict[str, JsonValue]] = []
    failures: list[dict[str, JsonValue]] = []
    refused: str | None = _naming_preflight(ruling[KEY_MISSING_REPOS])
    if refused:
        write_json(work / "repo-creation.json", {"created": created, "failures": [{"error": refused}]})
        raise StepError(CREATION_STAGE, OTHER_CAUSE, (refused,))
    preflight_done = False
    for missing in ruling[KEY_MISSING_REPOS]:
        facts: dict[str, JsonValue] = {
            KEY_NAME: missing[KEY_NAME],
            KEY_ITEM_IDS: list(missing[KEY_ITEM_IDS]),
        }
        try:
            outcome, preflight_done = _ensure_repository(
                missing,
                tools,
                homes[missing[KEY_NAME]],
                owner,
                preflight_done=preflight_done,
            )
        except (StepError, SessionSetupError, ValueError, OSError, KeyError) as exc:
            failures.append(
                json_object({
                    **facts,
                    "error": list(exc.evidence) if isinstance(exc, StepError) else str(exc),
                    "failure": failure_for(CREATION_STAGE, exc, agent_started=False),
                }),
            )
            write_json(work / "repo-creation.json", {"created": created, "failures": failures})
            raise
        created.append({**facts, **outcome})
    result = json_object({"created": created, "failures": failures})
    write_json(work / "repo-creation.json", result)
    return result


def _stated_id(stated: str) -> EntryId | None:
    """Read one id the architect's result states.

    Returns:
        The id, or None when the text does not have the form of an entry id.

    """
    try:
        return as_entry_id(stated.strip())
    except MatrixError:
        return None


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def story_build_entries(added_or_changed: Sequence[str]) -> list[EntryId]:
    """List what the Epic's Stories build: what the architecture adds or changes, and where unchanged work lands.

    Only what the architect's result states is built. An event's producers are not added: the
    event is built in each stack that holds one of them (:func:`placements`), and its item names
    the producers in that stack as information (:func:`story_builds`).

    Args:
        added_or_changed: The ids the architect's result lists under ``addedOrChangedElements``
            and ``unchangedWorkElements``.

    Returns:
        The stated ids, each once, in id order. A text that is not an entry id is left out
        (:func:`story_build_problems` reports it).

    """
    return sorted({found for text in added_or_changed if (found := _stated_id(text)) is not None})


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def placements(matrix: Matrix, entry_id: EntryId) -> list[EntryId]:
    """Name the stacks an entry is built in.

    Args:
        matrix: The matrix.
        entry_id: The entry's id.

    Returns:
        For an event, each stack that holds one of its architecture-side producers
        (``Matrix.publisher_stacks``), in id order; for any other entry, the stack the
        architecture side places it in (:func:`matrixtraverse.authority_holder`). Empty when
        there is none or the matrix does not hold the entry.

    """
    entry: Entry | None = matrix.find(entry_id)
    if entry is None:
        return []
    if entry.kind == KIND_EVENT:
        return sorted(matrix.publisher_stacks(entry_id))
    stack: EntryId | None = authority_holder(matrix, entry_id)
    return [] if stack is None else [stack]


def _entry_problem(entry: Entry) -> str | None:
    """Check that an entry is something a Story builds.

    Returns:
        One sentence naming the first rule the entry breaks; None when it is an
        architecture-side element and, when an event, one with a description.

    """
    if entry.side != AUTHORITY_SIDE:
        return f"{entry.id} is on the {entry.side} side; what a Story builds is what the {AUTHORITY_SIDE} side states"
    if entry.kind == KIND_EVENT and not entry.purpose.strip():
        return f"{entry.id} is an event with no description; an event's purpose is its description"
    return None


def _stack_problem(matrix: Matrix, entry: Entry) -> str | None:
    """Check the stacks an entry is built in.

    Returns:
        One sentence when it is built in no stack; None otherwise.

    """
    stacks: list[EntryId] = placements(matrix, entry.id)
    if not stacks and entry.kind == KIND_EVENT:
        return f"the {AUTHORITY_SIDE} side states no producer of {entry.id} that is homed in a stack"
    if not stacks:
        return f"the {AUTHORITY_SIDE} side states no home for {entry.id}"
    return None


def _build_problem(matrix: Matrix, entry_id: EntryId) -> str | None:
    """Check one thing a Story is to build against what the architecture side states.

    Returns:
        One sentence naming the first rule the entry breaks; None when a Story can build it.

    """
    entry: Entry | None = matrix.find(entry_id)
    if entry is None:
        return f"{entry_id}: the matrix holds no such entry; record it with atw-matrix put"
    return _entry_problem(entry) or _stack_problem(matrix, entry)


def can_build(matrix: Matrix, entry_id: EntryId) -> bool:
    """Tell whether a Story can build an entry the architect's result names.

    Returns:
        True when the entry breaks none of the rules :func:`story_build_problems` checks.

    """
    return _build_problem(matrix, entry_id) is None


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def story_build_problems(
    matrix: Matrix,
    bead: str,
    added_or_changed: Sequence[str],
    field: str = FIELD_ADDED_OR_CHANGED,
) -> list[str]:
    """Check what the architecture says the Epic's Stories build.

    Args:
        matrix: The matrix.
        bead: The Epic, named in the sentences.
        added_or_changed: The ids the architect's result lists under ``field``.
        field: The field of the architect's result the ids come from, named in the sentences.

    Returns:
        One sentence per text that is not an entry id, and per entry of
        :func:`story_build_entries` that the matrix lacks, that is not on the architecture
        side, that is an event with no description, or that is built in no stack. Empty when the
        Stories can build every one.

    """
    unread: list[str] = [
        f"{bead}: {field} names {text!r}, which is not a matrix id"
        for text in added_or_changed
        if _stated_id(text) is None
    ]
    entries: list[EntryId] = story_build_entries(added_or_changed)
    found: list[str | None] = [_build_problem(matrix, entry_id) for entry_id in entries]
    return [*unread, *(problem for problem in found if problem is not None)]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def repository_name(matrix: Matrix, stack: EntryId) -> str:
    """Name the repository that holds a stack.

    A stack in the matrix is named after the repository that holds it, so a stack that states no
    ``repository`` attribute is held by the repository its own name names.

    Args:
        matrix: The matrix.
        stack: The stack's id.

    Returns:
        The stack's ``repository`` attribute; when it states none, the stack's name when the
        project's naming command validates it as a repository name (``name check <stack> --kind
        repository``), else the repository name the command converts it to when it is a CDK stack
        name (``name convert <stack> --from cdk-stack --to repository``).

    Raises:
        ValueError: The stack states no repository and its name is neither a repository name nor
            a CDK stack name the naming command converts to one.

    """
    entry: Entry = matrix.entry(stack)
    stated: JsonValue = entry.attributes.get(ATTR_REPOSITORY)
    if isinstance(stated, str) and stated:
        return stated
    message: str
    try:
        check: NamingAnswer = run_naming(["name", "check", entry.name, "--kind", NAMING_REPOSITORY])
        if check.ok:
            return entry.name
        answer: NamingAnswer = run_naming([
            "name",
            "convert",
            entry.name,
            "--from",
            NAMING_STACK,
            "--to",
            NAMING_REPOSITORY,
        ])
    except NamingCommandError as error:
        message = f"{stack} names no repository and the naming command cannot name one: {error}"
        raise ValueError(message) from error
    name: str | None = produced(answer)
    if name is None:
        message = (
            f"{stack} names no repository and the naming command cannot name one: as a repository name, "
            f"{violations_text(check.document)}; as a CDK stack name, {violations_text(answer.document)}"
        )
        raise ValueError(message)
    return name


def _text_or_none(value: JsonValue) -> str | None:
    """Read an attribute that is a non-empty string.

    Returns:
        The string, or None.

    """
    return value if isinstance(value, str) and value else None


class Placed(NamedTuple):
    """One item of what a Story builds: an entry and the stack it is built in."""

    entry_id: EntryId
    stack: EntryId


class BuildItems(NamedTuple):
    """The ids of the items of what the Epic's Stories build, by the entry and by the stack each is built in."""

    by_entry: Mapping[EntryId, Sequence[str]]
    by_stack: Mapping[EntryId, Sequence[str]]


def _needed_items(matrix: Matrix, end: EntryId, placed: Placed, items: BuildItems) -> Sequence[str]:
    """Name the items that build what one build need of an item ends at.

    A need that ends at an entry a Story builds is that entry's items. A need that ends at a stack,
    or at a layer or package homed in one (:func:`matrixtraverse.build_home`), such as an
    ``imports`` of a library's stack through its package, is satisfied by what the Stories build in
    that stack, so it is the items built there; none when that is the item's own stack.

    Returns:
        The ids of those items; empty when no Story of the Epic builds what the need ends at.

    """
    exact: Sequence[str] = items.by_entry.get(end, ())
    if exact:
        return exact
    home: EntryId | None = build_home(matrix, end)
    if home is None or home == placed.stack:
        return ()
    return items.by_stack.get(home, ())


def _requires(matrix: Matrix, placed: Placed, own: str, items: BuildItems) -> list[str]:
    """List the build items one item needs built first.

    Only the dependency relationships the architecture side states count; a repository-side
    relationship never makes a ``requires``, and a dependency on something no Story of the Epic
    builds is context, not an item. Publishing an event, a rule matching an event and a call make
    no need (:data:`BUILD_DEPENDENCY_KINDS`). A need that ends at a stack, or at a layer or package
    homed in one, reaches the items built in that stack (:func:`_needed_items`).

    Returns:
        The ids of the items that build what its architecture-side dependency relationships
        reach directly, in the order found and without repeats; never the item itself.

    """
    reached: list[str] = [
        needed
        for relationship in matrix.outgoing(placed.entry_id, BUILD_DEPENDENCY_KINDS)
        if relationship.side == AUTHORITY_SIDE
        for needed in _needed_items(matrix, relationship.end, placed, items)
        if needed != own
    ]
    return list(dict.fromkeys(reached))


def _build_item(matrix: Matrix, placed: Placed, item_id: str, items: BuildItems) -> DeltaItem:
    """Render one thing a Story builds in one stack as its item.

    Returns:
        The item: its id, the entry's name and matrix id, the documents that describe it, the
        stack's repository, the items it requires, ``state`` ``built`` when the entry is
        built and tested as the matrix records it (``hierarchy.STATE_VERIFIED``), and, for
        an event, its description and its producers in the stack.

    """
    item: DeltaItem = {
        "id": item_id,
        "element": matrix.entry(placed.entry_id).name,
        "matrixId": placed.entry_id,
        "views": list(dict.fromkeys(stated.end for stated in matrix.outgoing(placed.entry_id, (REL_DESCRIBED_BY,)))),
        "kind": KIND_IMPLEMENTATION_GAP,
        "repository": repository_name(matrix, placed.stack),
        "requires": _requires(matrix, placed, item_id, items),
        "requiredBy": [],
        "evidence": [placed.entry_id, EVIDENCE_RESULT],
    }
    if matrix.entry(placed.entry_id).verified:
        item["state"] = hierarchy.STATE_VERIFIED
    if matrix.entry(placed.entry_id).kind != KIND_EVENT:
        return item
    return {**item, **_event_facts(matrix, placed, items.by_entry)}


class EventFacts(TypedDict):
    """What an event's item states about the event, as information, never as work."""

    trigger: str
    """The event's description: the event entry's purpose."""
    publishedBy: list[str]
    """Each producer in the item's stack: the id of the item that builds it, else its matrix id."""


def _event_facts(matrix: Matrix, placed: Placed, ids: Mapping[EntryId, Sequence[str]]) -> EventFacts:
    """Read an event's description and its producers in one stack.

    Returns:
        The event entry's purpose, and each architecture-side producer homed in the stack, as
        the id of the item in the same item set that builds it, or as its matrix id when no
        item builds it.

    """
    return {
        "trigger": matrix.entry(placed.entry_id).purpose,
        "publishedBy": [
            next(iter(ids.get(producer, ())), producer)
            for producer in matrix.publishers(placed.entry_id)
            if matrix.home(producer) == placed.stack
        ],
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def story_builds(
    matrix: Matrix,
    bead: str,
    added_or_changed: Sequence[str],
    unchanged_work: Sequence[str],
) -> tuple[list[DeltaItem], list[str]]:
    """List what the Epic's Stories build, in the shape the spec and Task steps read.

    Args:
        matrix: The matrix.
        bead: The Epic.
        added_or_changed: The ids the architect's result lists under ``addedOrChangedElements``.
        unchanged_work: The ids the architect's result lists under ``unchangedWorkElements``.

    Returns:
        One item per entry of :func:`story_build_entries` of both lists and stack it is built in
        (:func:`placements`): its id, the entry's name and matrix id, the documents that
        describe it, the stack's repository (:func:`repository_name`), and the items it
        requires and is required by through the architecture-side dependency relationships
        between them, or from it to the stack the other is built in (:func:`_needed_items`).
        An event's item also carries ``trigger``, the event's description, and ``publishedBy``,
        its producers in that stack (:func:`_event_facts`).

        Only entries a Story can build are listed; each problem :func:`story_build_problems`
        reports in either list is returned beside the items.

    """
    problems: list[str] = [
        *story_build_problems(matrix, bead, added_or_changed, FIELD_ADDED_OR_CHANGED),
        *story_build_problems(matrix, bead, unchanged_work, FIELD_UNCHANGED_WORK),
    ]
    placed: list[Placed] = [
        Placed(entry_id, stack)
        for entry_id in story_build_entries([*added_or_changed, *unchanged_work])
        if can_build(matrix, entry_id)
        for stack in placements(matrix, entry_id)
    ]
    item_ids_of: dict[Placed, str] = {built: f"E{index}" for index, built in enumerate(placed, 1)}
    ids: dict[EntryId, list[str]] = {}
    stacks: dict[EntryId, list[str]] = {}
    for built, item_id in item_ids_of.items():
        ids.setdefault(built.entry_id, []).append(item_id)
        stacks.setdefault(built.stack, []).append(item_id)
    items: list[DeltaItem] = [
        _build_item(matrix, built, item_id, BuildItems(ids, stacks)) for built, item_id in item_ids_of.items()
    ]
    by_id: dict[str, DeltaItem] = {item["id"]: item for item in items}
    for item in items:
        for needed in item.get("requires", []):
            by_id[needed].setdefault("requiredBy", []).append(item["id"])
    return items, problems


def _item_stacks(matrix: Matrix, entry_id: EntryId, repository: str | None) -> list[EntryId]:
    """Name the stacks one item builds its entry in.

    Returns:
        The entry's stacks (:func:`placements`); for an event whose item names a repository,
        only the stacks that repository holds.

    Raises:
        ValueError: The entry is built in no stack, or in none the item's repository holds.

    """
    stacks: list[EntryId] = placements(matrix, entry_id)
    if repository is not None and matrix.entry(entry_id).kind == KIND_EVENT:
        stacks = [stack for stack in stacks if repository_name(matrix, stack).casefold() == repository.casefold()]
    if not stacks:
        message: str = f"the {AUTHORITY_SIDE} side places {entry_id} in no stack of {repository or 'any repository'}"
        raise ValueError(message)
    return stacks


def _record_repository_names(items: Sequence[DeltaItem]) -> list[EntryId]:
    """Record on each stack that names no repository the name its Story's repository is given.

    The name comes from the naming command (:func:`repository_name`), so the stack and the
    repository created for it carry one name. It is written on the architecture side, in one
    matrix change.

    Returns:
        The stacks that took a name.

    """

    def change(matrix: Matrix) -> list[EntryId]:
        stacks: set[EntryId] = {
            stack for item in items for stack in _item_stacks(matrix, as_entry_id(item.get("matrixId", "")), None)
        }
        unnamed: list[EntryId] = sorted(
            stack for stack in stacks if _text_or_none(matrix.entry(stack).attributes.get(ATTR_REPOSITORY)) is None
        )
        named: dict[EntryId, str] = {stack: repository_name(matrix, stack) for stack in unnamed}
        for stack, name in named.items():
            put(matrix, KIND_STACK, AUTHORITY_SIDE, entry_id=stack, attributes={ATTR_REPOSITORY: name})
        return unnamed

    return update_matrix(matrix_path(None, os.environ), change)


def _stack_of(matrix: Matrix, entry_id: EntryId) -> tuple[EntryId | None, str | None]:
    """Name the stack of an entry a Story depends on, and that stack's repository.

    Returns:
        The stack the architecture side places an architecture-side entry in, or the stack the
        repositories hold a repository-side entry in (a hint read from code); and the stack's
        ``repository``; None for either the matrix does not state.

    """
    entry: Entry | None = matrix.find(entry_id)
    if entry is None:
        return None, None
    stack: EntryId | None = (
        authority_holder(matrix, entry_id) if entry.side == AUTHORITY_SIDE else holder(matrix, entry_id)
    )
    found: Entry | None = None if stack is None else matrix.find(stack)
    return stack, None if found is None else _text_or_none(found.attributes.get(ATTR_REPOSITORY))


def _depends_on(matrix: Matrix, relationship: Relationship, built_by: Mapping[EntryId, str]) -> DependsOn:
    """Render one dependency of something a Story builds on something it does not build.

    Returns:
        The relationship's ends, kind and side, the far end's kind, stack and repository, and
        the other Story of the Epic that builds the far end, or builds in the stack the far end is
        or is homed in, if one does.

    """
    stack: EntryId | None
    repository: str | None
    stack, repository = _stack_of(matrix, relationship.end)
    far: Entry | None = matrix.find(relationship.end)
    far_home: EntryId | None = build_home(matrix, relationship.end)
    return {
        "from": relationship.start,
        "kind": relationship.kind,
        "to": relationship.end,
        "toKind": "" if far is None else far.kind,
        "side": relationship.side,
        "stack": stack,
        "repository": repository,
        "builtBy": built_by.get(relationship.end) or (None if far_home is None else built_by.get(far_home)),
    }


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def build_context(
    matrix: Matrix,
    built: Sequence[JsonValue],
    all_items: Mapping[str, Sequence[JsonValue]],
) -> BuildContext:
    """List what a Story's Tasks depend on outside what the Story builds: context, never work.

    Args:
        matrix: The matrix.
        built: The items of what this Story builds.
        all_items: The items of every Story of the Epic, by the Story's storyKey.

    Returns:
        ``dependsOn``: each dependency relationship of :data:`CONTEXT_DEPENDENCY_KINDS`, on either
        side, that starts at an entry this Story builds or a stack holding that work and ends
        outside those entries and stacks, with
        the side that states it, the far end's stack and repository, and the other Story that
        builds the far end, or that builds in the stack the far end is or is homed in
        (:func:`matrixtraverse.build_home`).

    """
    own: set[EntryId] = set(item_ids(built))
    sources: set[EntryId] = own | set(item_stacks(matrix, built))
    built_by: dict[EntryId, str] = {
        **{
            stack: story
            for story, items in all_items.items()
            for stack in item_stacks(matrix, items)
            if stack not in sources
        },
        **{
            entry_id: story for story, items in all_items.items() for entry_id in item_ids(items) if entry_id not in own
        },
    }
    dependencies: list[DependsOn] = [
        _depends_on(matrix, relationship, built_by)
        for entry_id in sorted(sources)
        for relationship in matrix.outgoing(entry_id, CONTEXT_DEPENDENCY_KINDS)
        if relationship.end not in sources
    ]
    return {"dependsOn": dependencies}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def item_ids(items: Sequence[JsonValue]) -> list[EntryId]:
    """Read the matrix ids of some items.

    An id that does not have the form of an entry id raises ``MatrixError`` from ``as_entry_id``.

    Args:
        items: Items as the span step wrote them.

    Returns:
        The id of the entry each item builds, in order and without repeats.

    """
    return list(
        dict.fromkeys(
            as_entry_id(check_type(json_object(item)[KEY_MATRIX_ID], str))
            for item in items
            if KEY_MATRIX_ID in json_object(item)
        ),
    )


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def item_stacks(matrix: Matrix, items: Sequence[JsonValue]) -> dict[EntryId, list[EntryId]]:
    """Group the entries some items build by the stack that holds each.

    An id the matrix does not hold raises ``MatrixError`` from ``Matrix.entry``, and an entry
    built in no stack of its item's repository raises ``ValueError``.

    Args:
        matrix: The matrix.
        items: Items as the span step wrote them.

    Returns:
        Each stack the items build in (for an event, each stack of its item's repository that
        holds one of its producers), in id order, with the entries of the items it holds.

    """
    grouped: dict[EntryId, list[EntryId]] = {}
    placed: list[tuple[EntryId, EntryId]] = [
        (stack, entry_id)
        for item in items
        if KEY_MATRIX_ID in (fields := json_object(item))
        for entry_id in (as_entry_id(check_type(fields[KEY_MATRIX_ID], str)),)
        for stack in _item_stacks(matrix, entry_id, _text_or_none(fields.get("repository")))
    ]
    for stack, entry_id in placed:
        grouped.setdefault(stack, [])
        if entry_id not in grouped[stack]:
            grouped[stack].append(entry_id)
    return {stack: grouped[stack] for stack in sorted(grouped)}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def repository_stacks(matrix: Matrix, items: Sequence[DeltaItem]) -> dict[str, RepositoryStacks]:
    """Group the stacks of some items by the repository each names.

    An entry built in no stack of its item's repository raises ``ValueError``.

    Args:
        matrix: The matrix.
        items: What the Epic's Stories build (:func:`story_builds`).

    Returns:
        Each repository name with the stacks the Stories build in that it holds, their apps,
        their types and their purposes.

    """
    stacks: dict[str, dict[EntryId, Entry]] = {}
    item: DeltaItem
    for item in items:
        repository: str | None = item.get("repository")
        homes: list[EntryId] = _item_stacks(matrix, as_entry_id(item.get("matrixId", "")), repository)
        found: dict[str, EntryId] = {repository or repository_name(matrix, home): home for home in homes}
        for name, home in found.items():
            stacks.setdefault(name, {})[home] = matrix.entry(home)
    grouped: dict[str, RepositoryStacks] = {}
    for name, held in stacks.items():
        ordered: list[Entry] = [held[stack] for stack in sorted(held)]
        apps: list[str] = [app for stack in ordered if isinstance(app := stack.attributes.get(ATTR_APP), str)]
        grouped[name] = RepositoryStacks(
            name=name,
            stacks=tuple(stack.id for stack in ordered),
            apps=tuple(dict.fromkeys(apps)),
            types=tuple(dict.fromkeys(stack_type(stack.name) for stack in ordered)),
            purpose=" ".join(dict.fromkeys(stack.purpose for stack in ordered if stack.purpose)),
        )
    return grouped


def _missing(run: StepRun, home: RepositoryStacks, built: list[str]) -> MissingRepo | None:
    """Describe a repository to create, from the stacks that name it.

    Stacks that name more than one app are created in the first app in name order, and stacks that
    name none cannot be created; each case is recorded as a ``span-problem`` finding for the Epic.

    Returns:
        The repository's name, the stacks' purpose and the items of what its Story builds; None
        when its stacks name no app.

    """
    if len(home.apps) != 1:
        evidence: str = (
            f"{home.name} does not exist, and its stacks {', '.join(home.stacks)} have the apps "
            f"{', '.join(home.apps) or 'none'}: "
            + (
                f"it is created in {min(home.apps)}"
                if home.apps
                else "it cannot be created and nothing is placed in it"
            )
        )
        record_for_run(run, str(run.bead), kind="span-problem", detail=evidence, evidence=home.stacks)
    if not home.apps:
        return None
    return {
        KEY_NAME: home.name,
        KEY_PURPOSE: home.purpose,
        KEY_ITEM_IDS: built,
    }


def _ruling(
    run: StepRun,
    items: list[DeltaItem],
    homes: Mapping[str, RepositoryStacks],
    repositories: Sequence[dict[str, JsonValue]],
) -> PlacementRuling:
    """Group what the Stories build by the repository of the stack each item is built in.

    A repository counts as existing only when the inventory row of its name shows that it exists
    in full (:func:`_existing_path`). Every other name, one an earlier ``polyrepo create`` left
    unfinished included, is a missing repository, so the step runs ``polyrepo create`` on it again.

    Returns:
        The span in the placement contract's shape: one placement per repository, with its path
        when the repository exists, and one missing repository per name that does not.

    A repository that may hold no product entry, and a missing one its stacks name no app for, get
    no placement; each is recorded as a ``span-problem`` finding (:func:`_missing`).

    """
    live: dict[str, dict[str, JsonValue]] = {check_type(repo["name"], str).casefold(): repo for repo in repositories}
    control: Path = env_path(CONTROL_REPO_ENV)
    arch: Path = Path(check_type(run.context.args[dispatch_arguments().KEY_ARCH_PATH], str)).resolve()
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(check_type(item.get("repository"), str), []).append(item["id"])
    ruling: PlacementRuling = {
        KEY_PLACEMENTS: [],
        KEY_MISSING_REPOS: [],
        "noCode": [],
        "spanRationale": "The repository of each entry's stack, as the matrix records it.",
    }
    for name, built in grouped.items():
        row: dict[str, JsonValue] = live.get(name.casefold(), {})
        known: str | None = _existing_path(row)
        path: str | None = str(Path(known).resolve()) if known else None
        if path is not None and forbidden(Path(path), control, arch):
            record_for_run(
                run,
                str(run.bead),
                kind="span-problem",
                detail=f"{name} at {path} may hold no product entry; nothing is placed in it",
                evidence=(path,),
            )
            continue
        missing: MissingRepo | None = None if path is not None else _missing(run, homes[name], built)
        if path is None and missing is None:
            continue
        placement: Placement = {
            KEY_REPO_PATH: path,
            "repoName": name,
            KEY_ITEM_IDS: built,
            "frontend": WEB_TYPE in homes[name].types,
            "rationale": "The matrix records this repository on the stacks that hold these entries.",
        }
        ruling[KEY_PLACEMENTS].append(placement)
        if missing is not None:
            ruling[KEY_MISSING_REPOS].append(missing)
    return ruling


def _story_keys(repos: Sequence[str]) -> dict[str, str]:
    """Key each repository's Story by its place in the span, as ``spec_authoring.items_by_story`` keys it.

    Returns:
        ``S<n>`` for the n-th repository of the span, by repository path.

    """
    return {repo: f"S{index}" for index, repo in enumerate(repos, 1)}


def _spec_steps(
    run: StepRun,
    ruling: PlacementRuling,
    repos: list[str],
    keys: Mapping[str, str],
) -> tuple[StepGroup, ...]:
    """Plan one container per repository of the span, each with its first step, after the span step.

    Args:
        run: The span step.
        ruling: The placements.
        repos: The repository paths to plan a container for.
        keys: The Story key of every repository of the span (:func:`_story_keys`).

    Returns:
        The group, or nothing when no repository is given. A container is named for its
        repository; its first step gathers what the repository builds and plans the repository's
        other steps.

    """
    slugs: dict[str, str] = check_type(
        run.tools.portfolio(SPAN, hierarchy.repo_slugs, repos),
        dict[str, str],
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    frontend: set[str] = {
        check_type(placement[KEY_REPO_PATH], str) for placement in ruling[KEY_PLACEMENTS] if placement["frontend"]
    }
    steps: list[NewStep] = []
    for repo, slug in slugs.items():
        name: str = Path(repo).name
        first: StepPlan = {
            "description": f"Gather what {name} builds",
            "purpose": CONTEXT_PURPOSE,
            "script": SPEC_CONTEXT,
            "inputs": [run.step["id"], *run.step.get("inputs", [])],
        }
        params: dict[str, JsonValue] = {
            "repoPath": repo,
            "slug": slug,
            "storyKey": keys[repo],
            "frontend": repo in frontend,
        }
        container: StepPlan = {"description": name, "purpose": SPECS_PURPOSE}
        steps.append(NewStep(container, children=(NewStep(first, params),)))
    return (StepGroup(tuple(steps)),) if steps else ()


@dataclass(frozen=True, slots=True)
class HeldContainers:
    """The repository containers an earlier run of the span step planned, kept when only the span was set back."""

    records: tuple[Artifact, ...]
    """The span step's records of the steps it planned (``step_journal.planned_for_name``), recorded again."""
    firsts: dict[str, StepId]
    """The first step of each kept container, by the repository path it was handed."""
    containers: dict[str, StepId]
    """Each kept container, by the repository path its first step was handed."""


def _held_containers(run: StepRun) -> HeldContainers:
    """Read the containers the span step planned in an earlier run that are still in the journal.

    Only a span step set back alone keeps its records (``step_journal.reset_step``); a span step
    reset any other way planned nothing that is kept, and every container is planned anew.

    Returns:
        The records of the steps still in the journal, and the first step of each container by
        its repository path.

    """
    journal: Journal = run.journal()
    present: set[StepId] = {step["id"] for step in step_journal.steps_in_order(journal)}
    records: list[Artifact] = [
        artifact
        for source in run.saved.sources
        for artifact in source
        if artifact["kind"] == KIND_VALUE
        and artifact["name"].startswith(PLANNED_FOR_PREFIX)
        and artifact["name"].removeprefix(PLANNED_FOR_PREFIX) in present
    ]
    firsts: dict[str, StepId] = {}
    containers: dict[str, StepId] = {}
    for artifact in records:
        value: object = artifact.get("value")
        repo: JsonValue = value.get("repoPath") if isinstance(value, dict) else None
        if isinstance(repo, str):
            first: StepId = StepId(artifact["name"].removeprefix(PLANNED_FOR_PREFIX))
            firsts[repo] = first
            above: Step | None = step_journal.parent_step(journal, first)
            containers[repo] = first if above is None else above["id"]
    return HeldContainers(tuple(records), firsts, containers)


def _kept_records(held: HeldContainers, keys: Mapping[str, str]) -> tuple[list[Artifact], set[str]]:
    """Keep the records of the held containers the span still places, each with its Story key now.

    Args:
        held: The containers an earlier run planned.
        keys: The Story key of every repository of the span (:func:`_story_keys`).

    Returns:
        The records of the containers kept, and the repositories whose Story key changed.

    """
    gone: set[str] = {
        step_journal.planned_for_name(step)
        for repo in held.firsts
        if repo not in keys
        for step in (held.firsts[repo], held.containers[repo])
    }
    kept: list[Artifact] = []
    rekeyed: set[str] = set()
    artifact: Artifact
    for artifact in held.records:
        if artifact["name"] in gone:
            continue
        value: object = artifact.get("value")
        repo: JsonValue = value.get("repoPath") if isinstance(value, dict) else None
        if isinstance(value, dict) and isinstance(repo, str) and value.get("storyKey") != keys[repo]:
            kept.append(value_artifact(artifact["name"], {**value, "storyKey": keys[repo]}))
            rekeyed.add(repo)
            continue
        kept.append(artifact)
    return kept, rekeyed


def _placed(items: Sequence[Mapping[str, object]]) -> dict[str, list[str]]:
    """Group the span's items by repository name, each as its canonical JSON text.

    Returns:
        The sorted items of each repository.

    """
    placed: dict[str, list[str]] = {}
    item: Mapping[str, object]
    for item in items:
        placed.setdefault(str(item.get("repository")), []).append(json.dumps(dict(item), sort_keys=True))
    return {name: sorted(texts) for name, texts in placed.items()}


def _earlier_items(path: Path) -> list[dict[str, JsonValue]]:
    """Read the items an earlier run of the span step wrote.

    Returns:
        Its items, or none when the file does not exist yet.

    """
    if not path.is_file():
        return []
    held: list[JsonValue] = check_type(
        json_object(json.loads(path.read_text(encoding="utf-8"))).get("items", []),
        list[JsonValue],
    )
    return [json_object(item) for item in held]


def _containers(
    run: StepRun,
    ruling: PlacementRuling,
    repos: list[str],
    items: tuple[Sequence[Mapping[str, object]], Sequence[Mapping[str, object]]],
    written: tuple[Artifact, ...],
) -> Completion:
    """Plan the repository containers the span needs, keeping those an earlier run planned.

    A container an earlier run planned and the journal still holds (:func:`_held_containers`)
    stays, with its record, when the span still places its repository; one whose repository the
    span no longer places is dropped with its steps and its records. Every Story key is the
    repository's place in the span (:func:`_story_keys`). A kept container's first step is set
    back when the items placed in its repository differ from those the earlier run placed there,
    or its Story key changed, so it runs again with the files on disk. A container is planned
    only for a repository that has none.

    Args:
        run: The span step.
        ruling: The placements.
        repos: The repository paths of the span, in order.
        items: The items the earlier run wrote (none on a first run), and the items now.
        written: The files and values the span step wrote in this run.

    Returns:
        The span step's completion: what it wrote with the records of the kept containers, the
        containers to add, the first steps to set back and the containers to drop.

    """
    held: HeldContainers = _held_containers(run)
    earlier: dict[str, list[str]] = _placed(items[0])
    now: dict[str, list[str]] = _placed(items[1])
    names: dict[str, str] = {check_type(p[KEY_REPO_PATH], str): p["repoName"] for p in ruling[KEY_PLACEMENTS]}
    keys: dict[str, str] = _story_keys(repos)
    records: list[Artifact]
    rekeyed: set[str]
    records, rekeyed = _kept_records(held, keys)
    return Completion(
        artifacts=(*written, *records),
        add=_spec_steps(run, ruling, [repo for repo in repos if repo not in held.firsts], keys),
        again=tuple(
            held.firsts[repo]
            for repo in repos
            if repo in held.firsts and (repo in rekeyed or now.get(names[repo]) != earlier.get(names[repo]))
        ),
        drop=tuple(held.containers[repo] for repo in held.containers if repo not in keys),
    )


def _read_story_builds(run: StepRun) -> tuple[Matrix, list[DeltaItem], list[str]]:
    """Read what the Epic's Stories build, and name the repository of each stack that names none.

    What the Stories build is what the architect's result adds or changes
    (``addedOrChangedElements``) and the existing elements it names as where the Epic's work
    that leaves them unchanged lands (``unchangedWorkElements``). Each item records, under
    ``builtBy``, the Tasks of the Epic that owns its entry when that is another Epic
    (``buildowner.mark_built_by``, from one read of beads): this Epic never builds such an item
    again and only adds to it.

    Each entry a Story cannot build (:func:`story_build_problems`), and a result that names
    nothing a Story builds, is recorded as a ``span-problem`` finding for the Epic the entry names,
    else this Epic, and the span continues with what can be placed.

    Returns:
        The matrix as it is after the names are recorded, the items (:func:`story_builds`), and
        one warning per started build of an item's entry by a third Epic and per problem recorded.

    """
    result: ArchitectureResult = read_result(run, read_context(run))
    matrix: Matrix = run.tools.portfolio(SPAN, read_matrix, matrix_path(None, os.environ))
    items: list[DeltaItem]
    problems: list[str]
    items, problems = run.tools.portfolio(
        SPAN,
        story_builds,
        matrix,
        run.bead,
        result[FIELD_ADDED_OR_CHANGED],
        result[FIELD_UNCHANGED_WORK],
    )
    if not items:
        problems.append(
            f"the architect's result for {run.bead} names nothing a Story builds in: "
            f"{FIELD_ADDED_OR_CHANGED} and {FIELD_UNCHANGED_WORK} hold nothing a Story can build",
        )
    problem: str
    for problem in problems:
        named: re.Match[str] | None = EPIC_NAMED.search(problem)
        owner: str = str(run.bead) if named is None else named.group(1)
        record_for_run(
            run,
            owner,
            kind="span-problem",
            detail=problem,
            evidence=(str(read_context(run)["resultPath"]),),
        )
    graph: beadgraph.Graph = run.tools.portfolio_read(SPAN, beadgraph.load, control_repository())
    tasks: list[TaskBead] = run.tools.portfolio_read(SPAN, tasks_of, graph)
    duplicates: list[str] = buildowner.mark_built_by(items, buildowner.builders(tasks), str(run.bead))
    run.tools.portfolio(SPAN, _record_repository_names, items)
    return run.tools.portfolio(SPAN, read_matrix, matrix_path(None, os.environ)), items, [*duplicates, *problems]


@script_step(SPAN)
def span(run: StepRun) -> Completion:
    """Read what the Epic's Stories build from the architect's result and plan one spec step per repository.

    What the Stories build is the architect's ``addedOrChangedElements`` and the existing elements
    the result names as where the Epic's work that leaves them unchanged lands
    (``unchangedWorkElements``), and nothing more (:func:`story_builds`). Nothing is recorded in the
    matrix but the name of the repository of a stack the Stories build in that names none (from the
    naming command), and the name of a repository that was created under another name than the one
    its stacks stated. The locked local matrix write is visible to subsequent readers.

    What it lists that cannot be built (:func:`story_build_problems`) and a repository it cannot
    place in are recorded as ``span-problem`` findings and the span continues with what can be
    placed. The step fails as an item failure only when a repository cannot be created (a name the
    naming command refuses, or a failed ``polyrepo create``); the next dispatch runs it again.

    Returns:
        The span file, the elements file, the repository paths, the creation record when a
        repository had to be created, with the spec steps planned after this step.

    Raises:
        SessionSetupError: The naming command is not configured or cannot run (checked before any
            other work); a setup failure.

    """
    enter_phase(run.context, run.agents.emit, REPO_SCOPING_PHASE, SPAN)
    try:
        require_naming_command()
    except NamingCommandError as error:
        raise SessionSetupError(str(error)) from error
    matrix: Matrix
    items: list[DeltaItem]
    duplicates: list[str]
    matrix, items, duplicates = _read_story_builds(run)
    work: Path = run.context.work
    earlier: list[dict[str, JsonValue]] = _earlier_items(work / ELEMENTS_FILE)
    homes: dict[str, RepositoryStacks] = run.tools.portfolio(SPAN, repository_stacks, matrix, items)
    repositories: list[dict[str, JsonValue]] = _objects(inventory(run.tools)["repos"])
    ruling: PlacementRuling = _ruling(run, items, homes, repositories)
    elements: DeltaResult = {
        "ok": True,
        "refusals": [],
        "summary": {"ok": True, "refusals": [], "items": len(items), "warnings": len(duplicates)},
        "items": items,
        "warnings": duplicates,
    }
    write_json(work / ELEMENTS_FILE, elements)
    artifacts: list[Artifact] = [file_artifact(ARTIFACT_ELEMENTS, work / ELEMENTS_FILE)]
    if ruling[KEY_MISSING_REPOS]:
        creation: dict[str, JsonValue] = create_repositories(ruling, run.tools, homes, github_organisation(), work)
        artifacts.append(file_artifact(ARTIFACT_CREATION, work / "repo-creation.json"))
        made: dict[str, str] = {
            check_type(repo[KEY_NAME], str).casefold(): check_type(repo[KEY_REPO_PATH], str)
            for repo in _objects(creation["created"])
        }
        for placement in ruling[KEY_PLACEMENTS]:
            placement[KEY_REPO_PATH] = placement[KEY_REPO_PATH] or made[placement["repoName"].casefold()]
    span_path: Path = work / SPAN_FILE
    write_json(span_path, ruling)
    repos: list[str] = list(dict.fromkeys(check_type(p[KEY_REPO_PATH], str) for p in ruling[KEY_PLACEMENTS]))
    kept: list[JsonValue] = list(repos)
    return _containers(
        run,
        ruling,
        repos,
        (earlier, items),
        (file_artifact(ARTIFACT_SPAN, span_path), *artifacts, value_artifact(ARTIFACT_REPOSITORIES, kept)),
    )
