"""Step keys and completion records: what lets an item process resume a flow from ``run_progress``.

A step key is the path of plan positions from the root of the flow's plan: the flow name, then one
position per level, joined by ``/`` (for example ``task-to-deploy/build:final-suite``). A position is
the step's script key or agent name, or its description when it is a container with neither. When
siblings share that name, each one's position adds its description in brackets; when siblings still
share it, each adds ``#<n>`` by order among them.

The completion record of a step is written when the step completes, to
``$ATW_WORK_ROOT/<epic>/steps/<bead>/<key digest>.json``; a step set back and run again replaces it.
It holds what the step produced (its artifacts, with a parameter record named
``for <key of the step it planned>``), the keys of the steps whose artifacts it read, and the
steps it planned: ``steps`` under itself and ``following`` after itself among its siblings. The
item process rebuilds a plan by taking the flow's root plan and applying the completion of each
step in ``run_progress.done``, in order; a planned step whose key is already among the siblings is
not added again.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from atw.contracts import JsonValue

KEY_SEPARATOR: Final = "/"
PLANNED_FOR_PREFIX: Final = "for "
STEPS_DIR: Final = "steps"
DIGEST_LENGTH: Final = 32
FORMAT_VERSION: Final = 1


class CompletionFormatError(ValueError):
    """A completion record file does not hold a completion record."""


def sibling_positions(siblings: Sequence[tuple[str, str]]) -> list[str]:
    """Return the position of each sibling step, unique among them.

    Args:
        siblings: Each sibling's name (script key, agent name, or description of a container) and its
            description, in plan order.

    Returns:
        One position per sibling, in the same order.

    """
    name_counts: Counter[str] = Counter(name for name, _ in siblings)
    named: list[str] = [name if name_counts[name] == 1 else f"{name}[{description}]" for name, description in siblings]
    position_counts: Counter[str] = Counter(named)
    seen: Counter[str] = Counter()
    positions: list[str] = []
    for position in named:
        seen[position] += 1
        positions.append(position if position_counts[position] == 1 else f"{position}#{seen[position]}")
    return positions


def step_key(parent_key: str, position: str) -> str:
    """Return the key of a step from its parent's key (the flow name for an outermost step).

    Args:
        parent_key: The parent step's key, or the flow name.
        position: The step's position among its siblings.

    Returns:
        The step key.

    Raises:
        ValueError: Either part is empty.

    """
    if not parent_key or not position:
        message: str = f"a step key needs a parent key and a position, got {parent_key!r} and {position!r}"
        raise ValueError(message)
    return f"{parent_key}{KEY_SEPARATOR}{position}"


@dataclass(frozen=True)
class PlannedStep:
    """A step a completed step planned, with what it is handed and the steps it holds."""

    key: str
    description: str
    purpose: str
    agent: str = ""
    script: str = ""
    inputs: tuple[str, ...] = ()
    steps: tuple[PlannedStep, ...] = ()

    def document(self) -> dict[str, JsonValue]:
        """Return the JSON form.

        Returns:
            The step as a JSON object.

        """
        return {
            "key": self.key,
            "description": self.description,
            "purpose": self.purpose,
            "agent": self.agent,
            "script": self.script,
            "inputs": list(self.inputs),
            "steps": [step.document() for step in self.steps],
        }


@dataclass(frozen=True)
class Completion:
    """What one completed step produced and planned."""

    key: str
    artifacts: tuple[dict[str, JsonValue], ...] = ()
    inputs: tuple[str, ...] = ()
    steps: tuple[PlannedStep, ...] = ()
    following: tuple[PlannedStep, ...] = ()

    def document(self) -> dict[str, JsonValue]:
        """Return the JSON form.

        Returns:
            The record as a JSON object.

        """
        return {
            "formatVersion": FORMAT_VERSION,
            "key": self.key,
            "artifacts": list(self.artifacts),
            "inputs": list(self.inputs),
            "steps": [step.document() for step in self.steps],
            "following": [step.document() for step in self.following],
        }


def completion_path(work_root: Path, epic: str, bead: str, key: str) -> Path:
    """Return the file a step's completion record is written to.

    Args:
        work_root: ``$ATW_WORK_ROOT``.
        epic: The id of the bead's Epic (the bead itself for an Epic).
        bead: The bead whose flow the step belongs to.
        key: The step key.

    Returns:
        ``<work root>/<epic>/steps/<bead>/<first 32 hex of the key's SHA-256>.json``.

    Raises:
        ValueError: An id or the key is empty.

    """
    if not epic or not bead or not key:
        message: str = f"a completion path needs an Epic, a bead and a key, got {epic!r}, {bead!r}, {key!r}"
        raise ValueError(message)
    digest: str = hashlib.sha256(key.encode()).hexdigest()[:DIGEST_LENGTH]
    return work_root / epic / STEPS_DIR / bead / f"{digest}.json"


def write_completion(path: Path, completion: Completion) -> bool:
    """Write a completion record, replacing the record of an earlier run of the same step.

    A step set back and run again completes anew, so its new record takes the old one's place.

    Args:
        path: The record's file (:func:`completion_path`).
        completion: The record.

    Returns:
        True when written; False when the file already held this record.

    """
    text: str = json.dumps(completion.document(), indent=2, sort_keys=True) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch: Path = path.with_name(f"{path.name}.tmp")
    scratch.write_text(text, encoding="utf-8")
    scratch.replace(path)
    return True


def _texts(value: object, field: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        message: str = f"completion field {field!r} is not a list of text"
        raise CompletionFormatError(message)
    return tuple(str(item) for item in value)


def _text(document: dict[str, object], field: str) -> str:
    value: object = document.get(field, "")
    if not isinstance(value, str):
        message: str = f"completion field {field!r} is not text"
        raise CompletionFormatError(message)
    return value


def _object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        message: str = f"completion field {field!r} is not an object"
        raise CompletionFormatError(message)
    return {str(name): item for name, item in value.items()}


def _planned(value: object) -> tuple[PlannedStep, ...]:
    if not isinstance(value, list):
        message: str = "completion steps are not a list"
        raise CompletionFormatError(message)
    documents: list[dict[str, object]] = [_object(item, "steps") for item in value]
    return tuple(
        PlannedStep(
            key=_text(document, "key"),
            description=_text(document, "description"),
            purpose=_text(document, "purpose"),
            agent=_text(document, "agent"),
            script=_text(document, "script"),
            inputs=_texts(document.get("inputs", []), "inputs"),
            steps=_planned(document.get("steps", [])),
        )
        for document in documents
    )


def _artifacts(value: object) -> tuple[dict[str, JsonValue], ...]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        message: str = "completion artifacts are not a list of objects"
        raise CompletionFormatError(message)
    return tuple(item for item in value if isinstance(item, dict))


def read_completion(path: Path) -> Completion:
    """Read a completion record.

    Args:
        path: The record's file.

    Returns:
        The record.

    Raises:
        CompletionFormatError: The file does not hold a completion record.

    """
    with path.open(encoding="utf-8") as record:
        try:
            parsed: object = json.load(record)
        except json.JSONDecodeError as error:
            message: str = f"{path} is not JSON"
            raise CompletionFormatError(message) from error
    document: dict[str, object] = _object(parsed, "record")
    key: str = _text(document, "key")
    if not key:
        message = f"{path} names no step key"
        raise CompletionFormatError(message)
    return Completion(
        key=key,
        artifacts=_artifacts(document.get("artifacts", [])),
        inputs=_texts(document.get("inputs", []), "inputs"),
        steps=_planned(document.get("steps", [])),
        following=_planned(document.get("following", [])),
    )
