"""The contracts between the SDLC process and the item process: the handback and the events.

Both are defined once, as JSON schemas in ``skills/pipeline-contracts/schemas/``
(``item-handback.schema.json``, ``item-event.schema.json``). The item process writes them and the
SDLC process reads them through this module, from the same plugin source, so the two always run
the same contract code.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TextIO, get_args

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping

SCHEMA_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "schemas"
HANDBACK_SCHEMA: Final = "item-handback.schema.json"
EVENT_SCHEMA: Final = "item-event.schema.json"
HANDBACK_VERSION: Final = 1

type Outcome = Literal["advanced", "again", "failed", "paused"]
type WaitReason = Literal["pull-request", "quota", "backoff"]
type StepState = Literal["started", "done"]
type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
OUTCOMES: Final[frozenset[str]] = frozenset(get_args(Outcome.__value__))
WAIT_REASONS: Final[frozenset[str]] = frozenset(get_args(WaitReason.__value__))


class ContractError(ValueError):
    """A handback or event does not validate against its schema."""


@cache
def _validator(name: str) -> Draft202012Validator:
    with (SCHEMA_DIR / name).open(encoding="utf-8") as handle:
        schema: dict[str, JsonValue] = json.load(handle)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate(name: str, document: object) -> None:
    """Validate a document against one of the contract schemas.

    Args:
        name: The schema file name, HANDBACK_SCHEMA or EVENT_SCHEMA.
        document: The parsed document.

    Raises:
        ContractError: The document does not validate; the message names the first error.

    """
    try:
        _validator(name).validate(document)
    except ValidationError as error:
        message: str = f"{name}: {error.message} at {list(error.absolute_path)}"
        raise ContractError(message) from error


@dataclass(frozen=True)
class Handback:
    """The item process's result: one outcome and the facts settling needs."""

    outcome: Outcome
    stage: str | None = None
    cause: str | None = None
    message: str | None = None
    reason: WaitReason | None = None
    retryAfter: float | None = None  # ruff: ignore[mixed-case-variable-in-class-scope] - the contract's own field name
    resetsAt: str | None = None  # ruff: ignore[mixed-case-variable-in-class-scope] - the contract's own field name
    prUrl: str | None = None  # ruff: ignore[mixed-case-variable-in-class-scope] - the contract's own field name

    def document(self) -> dict[str, JsonValue]:
        """Return the handback as its JSON document.

        Returns:
            The document, with its version.

        """
        return {"version": HANDBACK_VERSION, **asdict(self)}


def write_handback(path: Path, handback: Handback) -> None:
    """Validate a handback and write it to its file.

    Args:
        path: The --handback path the SDLC process gave the item process.
        handback: The result.

    """
    document: dict[str, JsonValue] = handback.document()
    validate(HANDBACK_SCHEMA, document)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(document, handle)


def parse_handback(text: str) -> Handback:
    """Parse and validate a handback file's text.

    Args:
        text: The file's content.

    Returns:
        The handback.

    Raises:
        ContractError: The text is not JSON or does not validate.

    """
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError as error:
        message: str = f"{HANDBACK_SCHEMA}: not JSON: {error}"
        raise ContractError(message) from error
    validate(HANDBACK_SCHEMA, document)
    if not isinstance(document, dict):
        message = f"{HANDBACK_SCHEMA}: not an object"
        raise ContractError(message)
    fields: dict[str, JsonValue] = {key: value for key, value in document.items() if key != "version"}
    return Handback(**fields)  # type: ignore[arg-type] # the schema has just proved every field's type


@dataclass(frozen=True)
class LogEvent:
    """A ``log`` event."""

    time: str
    level: str
    phase: str
    step: str
    message: str
    detail: str | None


@dataclass(frozen=True)
class StepEvent:
    """A ``step`` event."""

    phase: str
    step: str
    state: StepState


@dataclass(frozen=True)
class CostEvent:
    """A ``cost`` event."""

    usd: float


@dataclass(frozen=True)
class RateLimitEvent:
    """A ``rate-limit`` event."""

    resetsAt: str | None  # ruff: ignore[mixed-case-variable-in-class-scope] - the contract's own field name


type Event = LogEvent | StepEvent | CostEvent | RateLimitEvent
EVENT_TYPES: Final[Mapping[str, type[LogEvent | StepEvent | CostEvent | RateLimitEvent]]] = {
    "log": LogEvent,
    "step": StepEvent,
    "cost": CostEvent,
    "rate-limit": RateLimitEvent,
}
EVENT_NAMES: Final[Mapping[type[LogEvent | StepEvent | CostEvent | RateLimitEvent], str]] = {
    kind: name for name, kind in EVENT_TYPES.items()
}


def event_document(event: Event) -> dict[str, JsonValue]:
    """Return an event as its JSON document.

    Args:
        event: The event.

    Returns:
        The document with its ``event`` name.

    """
    return {"event": EVENT_NAMES[type(event)], **asdict(event)}


def parse_event(line: str) -> Event:
    """Parse and validate one stdout line of the item process.

    Args:
        line: The line, without its line ending.

    Returns:
        The event.

    Raises:
        ContractError: The line is not JSON or not a valid event.

    """
    try:
        document: object = json.loads(line)
    except json.JSONDecodeError as error:
        message: str = f"{EVENT_SCHEMA}: not JSON: {error}"
        raise ContractError(message) from error
    validate(EVENT_SCHEMA, document)
    if not isinstance(document, dict):
        message = f"{EVENT_SCHEMA}: not an object"
        raise ContractError(message)
    name: object = document.pop("event")
    if not isinstance(name, str):
        message = f"{EVENT_SCHEMA}: event name is not text"
        raise ContractError(message)
    return EVENT_TYPES[name](**document)


def emit_event(event: StepEvent | CostEvent | RateLimitEvent, stream: TextIO | None = None) -> None:
    """Validate an event and write it as one line on the item process's stdout.

    Log events are written by atw.log; this writes the others.

    Args:
        event: The event.
        stream: The event stream; sys.stdout when None.

    """
    document: dict[str, JsonValue] = event_document(event)
    validate(EVENT_SCHEMA, document)
    target: TextIO = stream if stream is not None else sys.stdout
    target.write(json.dumps(document, ensure_ascii=False) + "\n")
    target.flush()
