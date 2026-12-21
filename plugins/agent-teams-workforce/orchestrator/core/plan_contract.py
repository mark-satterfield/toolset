"""The step plan contract: the plan of one bead's attempt, its vocabularies, and the step plans flows add.

The plan an attempt runs is held in the attempt's plan file (``progress_run.plan_path``) and in
memory as a :class:`Journal`; ``step_journal`` reads and changes it, and lead agents change it
through ``atw-step-journal``. This module is the one definition of its shape: the types every
reader and writer imports, the values of its vocabularies, and the checks a document must pass
(:func:`journal_problems`, :func:`validate_journal`, :func:`validate_artifact`,
:func:`validate_step_plan`, :func:`validate_step_plans`). The shape is checked against the types
with typeguard; the rules a type cannot state (identifier and time patterns, non-empty text, an
agent or a script but not both, a failure only on a failed step, a session only on an agent
step, no child plans under a plan that performs) are checked here.
"""

import re
from typing import TYPE_CHECKING, Final, Literal, NewType, NotRequired, TypedDict, TypeIs

from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None
type BeadType = Literal["epic", "story", "task"]
type Pipeline = Literal["elaboration", "build", "deploy"]
type StepStatus = Literal["planned", "running", "done", "failed"]
type PathKind = Literal["file", "directory"]
type ValueKind = Literal["value"]
type ArtifactKind = PathKind | ValueKind

BeadId = NewType("BeadId", str)
StepId = NewType("StepId", str)

BEAD_TYPE_EPIC: Final[Literal["epic"]] = "epic"
BEAD_TYPE_STORY: Final[Literal["story"]] = "story"
BEAD_TYPE_TASK: Final[Literal["task"]] = "task"
PIPELINE_ELABORATION: Final[Literal["elaboration"]] = "elaboration"
PIPELINE_BUILD: Final[Literal["build"]] = "build"
PIPELINE_DEPLOY: Final[Literal["deploy"]] = "deploy"
STATUS_PLANNED: Final[Literal["planned"]] = "planned"
STATUS_RUNNING: Final[Literal["running"]] = "running"
STATUS_DONE: Final[Literal["done"]] = "done"
STATUS_FAILED: Final[Literal["failed"]] = "failed"
KIND_FILE: Final[Literal["file"]] = "file"
KIND_DIRECTORY: Final[Literal["directory"]] = "directory"
KIND_VALUE: Final[Literal["value"]] = "value"

BEAD_TYPES: Final[tuple[BeadType, ...]] = (BEAD_TYPE_EPIC, BEAD_TYPE_STORY, BEAD_TYPE_TASK)
PIPELINES: Final[tuple[Pipeline, ...]] = (PIPELINE_ELABORATION, PIPELINE_BUILD, PIPELINE_DEPLOY)
STEP_STATUSES: Final[tuple[StepStatus, ...]] = (STATUS_PLANNED, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED)
PATH_KINDS: Final[tuple[PathKind, ...]] = (KIND_FILE, KIND_DIRECTORY)
VALUE_KINDS: Final[tuple[ValueKind, ...]] = (KIND_VALUE,)
ARTIFACT_KINDS: Final[tuple[ArtifactKind, ...]] = (*PATH_KINDS, *VALUE_KINDS)

BEAD_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^ssbd-[a-z0-9.]+$")
STEP_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MOMENT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}([.][0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$",
)
LOCK_SUFFIX: Final = ".lock"
"""The suffix of the lock file beside a plan file."""
PLANNED_FOR_PREFIX: Final = "for "
"""The name of the value artifact a step records the parameters of a step it planned under: ``for <id>``."""
FORMAT_VERSION: Final = 1
"""The format a plan file is written in (``formatVersion``)."""

_TEXT_FIELDS: Final = ("description", "purpose", "agent", "script", "session", "failure", "ref")
_MOMENT_FIELDS: Final = ("started", "finished")


class PathArtifact(TypedDict):
    """A file or directory a step produced."""

    name: str
    kind: PathKind
    path: str


class ValueArtifact(TypedDict):
    """A value a step produced."""

    name: str
    kind: ValueKind
    value: JsonValue


type Artifact = PathArtifact | ValueArtifact


class Step(TypedDict):
    """One step of a plan: what runs it, its state, its inputs, its artifacts and its child steps."""

    id: StepId
    description: str
    purpose: str
    agent: NotRequired[str]
    script: NotRequired[str]
    session: NotRequired[str]
    status: StepStatus
    started: NotRequired[str]
    finished: NotRequired[str]
    inputs: NotRequired[list[StepId]]
    artifacts: list[Artifact]
    steps: list[Step]
    failure: NotRequired[str]


class StepPlan(TypedDict):
    """A step to add, before it has an id: its ``ref`` names it to later plans of the same addition."""

    ref: NotRequired[str]
    description: str
    purpose: str
    agent: NotRequired[str]
    script: NotRequired[str]
    inputs: NotRequired[list[str]]
    steps: NotRequired[list[StepPlan]]


class Journal(TypedDict):
    """The plan of one bead's attempt."""

    formatVersion: int
    bead: BeadId
    beadType: BeadType
    pipeline: Pipeline
    started: NotRequired[str]
    finished: NotRequired[str]
    steps: list[Step]


class StepJournalError(ValueError):
    """A plan, step plan or artifact does not satisfy the contract."""


def json_value(value: object) -> JsonValue:
    """Narrow a decoded JSON value to the JSON value type.

    Returns:
        The same value, typed.

    Raises:
        TypeError: The value holds something JSON does not.

    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [json_value(item) for item in value]
    if not isinstance(value, dict):
        message: str = f"a value of type {type(value).__name__} is not JSON"
        raise TypeError(message)
    if not all(isinstance(key, str) for key in value):
        message = "a JSON object holds a non-string key"
        raise TypeError(message)
    return {str(key): json_value(item) for key, item in value.items()}


def _shape_problems(value: object, expected: object) -> list[str]:
    """Check a value against a type, every item of every collection included.

    Returns:
        The one problem typeguard reports, or none.

    """
    try:
        check_type(value, expected, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    except TypeCheckError as error:
        return [str(error)]
    return []


def _is_journal_shaped(value: object) -> TypeIs[Journal]:
    return not _shape_problems(value, Journal)


def _is_artifact_shaped(value: object) -> TypeIs[Artifact]:
    return not _shape_problems(value, Artifact)


def _is_plan_shaped(value: object) -> TypeIs[StepPlan]:
    return not _shape_problems(value, StepPlan)


def _is_plans_shaped(value: object) -> TypeIs[list[StepPlan]]:
    return not _shape_problems(value, list[StepPlan])


def _field_problems(where: str, record: Mapping[str, object]) -> Iterator[str]:
    """Check the text and time fields of one step, step plan or plan, and that it names one performer.

    Yields:
        One line per broken rule.

    """
    yield from (
        f"{where}: {name} is empty" for name in _TEXT_FIELDS if name in record and not str(record[name]).strip()
    )
    yield from (
        f"{where}: {name} {record[name]!r} is not a date-time"
        for name in _MOMENT_FIELDS
        if name in record and MOMENT_PATTERN.search(str(record[name])) is None
    )
    if "agent" in record and "script" in record:
        yield f"{where}: names both an agent and a script"


def _step_problems(step: Step, where: str) -> Iterator[str]:
    """Check one step and the steps below it against the rules a type cannot state.

    Yields:
        One line per broken rule.

    """
    here: str = f"{where}/{step['id']}"
    yield from _field_problems(here, step)
    named: list[str] = [step["id"], *step.get("inputs", [])]
    yield from (f"{here}: {held!r} is not a step id (a UUID)" for held in named if not STEP_ID_PATTERN.search(held))
    if "failure" in step and step["status"] != STATUS_FAILED:
        yield f"{here}: holds a failure but is {step['status']}"
    if "session" in step and "agent" not in step:
        yield f"{here}: holds a session but no agent"
    yield from (f"{here}: an artifact has an empty name" for held in step["artifacts"] if not held["name"].strip())
    for child in step["steps"]:
        yield from _step_problems(child, here)


def _plan_problems(plan: StepPlan, where: str) -> Iterator[str]:
    """Check one step plan and the plans below it against the rules a type cannot state.

    Yields:
        One line per broken rule.

    """
    yield from _field_problems(where, plan)
    if ("agent" in plan or "script" in plan) and plan.get("steps"):
        yield f"{where}: has an agent or a script and also child step plans"
    for place, child in enumerate(plan.get("steps", [])):
        yield from _plan_problems(child, f"{where}/{place}")


def journal_problems(value: object) -> list[str]:
    """Describe every way a value fails the plan contract.

    Returns:
        The shape problem, or one line per rule the plan breaks; empty when it conforms.

    """
    if not _is_journal_shaped(value):
        return _shape_problems(value, Journal)
    rules: list[str] = list(_field_problems("plan", value))
    if value["formatVersion"] < 1:
        rules.append(f"plan: formatVersion {value['formatVersion']} is below 1")
    if BEAD_ID_PATTERN.search(value["bead"]) is None:
        rules.append(f"plan: the bead id {value['bead']!r} does not match {BEAD_ID_PATTERN.pattern}")
    rules.extend(problem for step in value["steps"] for problem in _step_problems(step, "plan"))
    return rules


def _refusal(where: str, problems: list[str]) -> str:
    """State why a value was refused, each problem on its own line.

    Returns:
        The message of the ``StepJournalError``.

    """
    heading: str = f"{where} does not satisfy the plan contract: {len(problems)} problem(s), one per line below\n"
    return heading + "\n".join(problems)


def is_journal(value: object) -> TypeIs[Journal]:
    """Tell whether a value satisfies the plan contract.

    Returns:
        True when :func:`journal_problems` finds nothing.

    """
    return not journal_problems(value)


def validate_journal(value: object, where: str = "step plan file") -> Journal:
    """Validate a plan document.

    Returns:
        The value, typed.

    Raises:
        StepJournalError: The value does not satisfy the contract.

    """
    if is_journal(value):
        return value
    raise StepJournalError(_refusal(where, journal_problems(value)))


def validate_artifact(value: object, where: str = "artifact") -> Artifact:
    """Validate an artifact: a file, a directory or a value, with a name.

    Returns:
        The value, typed.

    Raises:
        StepJournalError: The value does not satisfy the contract.

    """
    if not _is_artifact_shaped(value):
        raise StepJournalError(_refusal(where, _shape_problems(value, Artifact)))
    texts: dict[str, str] = {"name": value["name"]}
    if value["kind"] != KIND_VALUE:
        texts["path"] = value["path"]
    empty: list[str] = [f"artifact: {name} is empty" for name, text in texts.items() if not text.strip()]
    if empty:
        raise StepJournalError(_refusal(where, empty))
    return value


def validate_step_plan(value: object, where: str = "step plan") -> StepPlan:
    """Validate one step plan.

    Returns:
        The value, typed.

    Raises:
        StepJournalError: The value does not satisfy the contract.

    """
    if not _is_plan_shaped(value):
        raise StepJournalError(_refusal(where, _shape_problems(value, StepPlan)))
    problems: list[str] = list(_plan_problems(value, "plan"))
    if problems:
        raise StepJournalError(_refusal(where, problems))
    return value


def validate_step_plans(value: object, where: str = "step plans") -> list[StepPlan]:
    """Validate the outermost step plans of a new plan: at least one.

    Returns:
        The value, typed.

    Raises:
        StepJournalError: The value does not satisfy the contract.

    """
    if not _is_plans_shaped(value):
        raise StepJournalError(_refusal(where, _shape_problems(value, list[StepPlan])))
    problems: list[str] = [
        *(["step plans: none given"] if not value else []),
        *(problem for place, plan in enumerate(value) for problem in _plan_problems(plan, f"plan {place}")),
    ]
    if problems:
        raise StepJournalError(_refusal(where, problems))
    return value
