"""Record what the elaboration lane must correct, one file per problem.

The build lane never writes a Task, a specification or a dependency. What it finds missing or wrong
is a correction record, ``corrections/<id>.json`` beside the step journals' folder, and only the
elaboration lane acts on it. The id comes from the record's kind and key, so finding the same
problem again adds to its record and never makes a second one. Nothing deletes a record.

The build records one kind today: ``edge``, a Task whose finished work another Task needs and no
``blocks`` dependency names.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Literal, TypedDict

from typeguard import check_type

from .io import json_object, write_json

if TYPE_CHECKING:
    from pathlib import Path

FOLDER: Final = "corrections"
LOCK_FILE: Final = ".lock"
FORMAT_VERSION: Final = 1
ID_LENGTH: Final = 16
EDGE: Final = "edge"


class EdgeKey(TypedDict):
    """The dependency an ``edge`` record asks for."""

    consumer: str
    producer: str


class Need(TypedDict):
    """What is needed, and how it was found."""

    output: str
    requiredStage: Literal["built", "published"]
    matrixIds: list[str]
    repository: str
    statement: str
    evidence: list[str]


class Waiting(TypedDict):
    """A Task the problem concerns, and whether it waits for the correction."""

    task: str
    story: str
    blocking: bool
    evidence: str
    recordedAt: str


class Correction(TypedDict):
    """One correction record."""

    formatVersion: int
    id: str
    createdAt: str
    updatedAt: str
    kind: Literal["edge"]
    key: EdgeKey
    need: Need
    waiting: list[Waiting]
    status: Literal["open", "done", "failed"]
    attempts: list[dict[str, object]]
    result: dict[str, object] | None


def _read(path: Path) -> Correction:
    return check_type(json.loads(path.read_text(encoding="utf-8")), Correction)


def record_edge(runs: Path, key: EdgeKey, need: Need, story: str) -> Path:
    """Record that a Task needs another Task's work and no dependency says so.

    Args:
        runs: The folder that holds the step journals' folder.
        key: The consumer and the producer.
        need: What the consumer needs; its first evidence path is the consumer's.
        story: The consumer's Story.

    Returns:
        The record's file. An existing record keeps its status and gains the new evidence.

    """
    folder: Path = runs / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    identity: str = hashlib.sha256(json.dumps([EDGE, key], sort_keys=True).encode()).hexdigest()[:ID_LENGTH]
    path: Path = folder / f"{identity}.json"
    moment: str = datetime.now(tz=UTC).isoformat()
    row: Waiting = {
        "task": key["consumer"],
        "story": story,
        "blocking": True,
        "evidence": need["evidence"][0],
        "recordedAt": moment,
    }
    with (folder / LOCK_FILE).open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        new: Correction = {
            "formatVersion": FORMAT_VERSION,
            "id": identity,
            "createdAt": moment,
            "updatedAt": moment,
            "kind": "edge",
            "key": key,
            "need": need,
            "waiting": [row],
            "status": "open",
            "attempts": [],
            "result": None,
        }
        held: Correction = _read(path) if path.is_file() else new
        held["updatedAt"] = moment
        held["need"]["evidence"] = list(dict.fromkeys((*held["need"]["evidence"], *need["evidence"])))
        write_json(path, json_object(held))
    return path


def needed(runs: Path, consumer: str) -> list[str]:
    """List the Tasks whose work a Task needs, from its ``edge`` records that are not settled.

    Args:
        runs: The folder that holds the step journals' folder.
        consumer: The Task.

    Returns:
        The producer Tasks, sorted. A settled record's dependency is in the tracker.

    """
    records: list[Correction] = [_read(path) for path in sorted((runs / FOLDER).glob("*.json"))]
    return sorted(
        record["key"]["producer"]
        for record in records
        if record["key"]["consumer"] == consumer and record["status"] != "done"
    )
