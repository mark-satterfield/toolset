"""Write a correction's texts to every copy, or to none, so that a stopped write can go on.

Every copy is backed up, and its text before and after is hashed, before the first is written. A
write that goes on compares each copy with both hashes. One that has a third text was changed by
someone else: it is left alone, and each copy already written is put back. Once every copy has been
read back, the write is over: a later edit belongs to whoever made it, and nothing is put back.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

import beadgraph
from matrixstore import write_text
from typeguard import check_type

from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.models import StepError
from orchestrator.flows.correction_copies import FIELD_SEPARATOR
from orchestrator.flows.correction_state import APPLY

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from orchestrator.core.tools import Tools
    from orchestrator.flows.correction_text import Place

WRITES: Final = "texts.json"
WRITTEN: Final = "texts-written.json"
EDGES: Final = "edges.json"
"""The dependencies that one folder of writes adds, saved before they are written."""
METADATA_PREFIX: Final = "metadata."
FIELD_FLAGS: Final[dict[str, str]] = {"description": "--description", "acceptance_criteria": "--acceptance"}
WRITE_ERRORS: Final = (StepError, OSError)


class Write(TypedDict):
    """One copy to write: a file's path or ``<bead id>#<field>``, its hashes, and both its texts' files.

    ``before`` and ``backup`` are null for a file that does not exist yet.
    """

    target: str
    before: str | None
    after: str
    backup: str | None
    content: str


def digest(text: str | None) -> str | None:
    """Hash a text.

    Returns:
        Its SHA-256; None for no text.

    """
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def bead_field(target: str) -> tuple[str, str]:
    """Split a bead's place into the bead and its field.

    Args:
        target: The place.

    Returns:
        The bead's id, empty for a file; and the field.

    """
    if Path(target).is_absolute():
        return "", ""
    bead, _, field = target.partition(FIELD_SEPARATOR)
    return bead, field


@dataclass(frozen=True)
class Copies:
    """Reads and writes the copies of a correction's texts.

    Attributes:
        tools: The command boundary.
        repo: The repository of the tracker.

    """

    tools: Tools
    repo: Path

    def read(self, targets: Sequence[str]) -> dict[str, str | None]:
        """Read every copy now.

        Args:
            targets: The copies.

        Returns:
            The text of each; None for a file, a bead or a field that does not exist.

        """
        records: dict[str, dict[str, JsonValue]] = {}
        if any(bead_field(target)[0] for target in targets):
            graph: beadgraph.Graph = self.tools.portfolio_read(
                APPLY,
                beadgraph.load,
                self.repo,
                with_description=True,
            )
            records = {str(record.get("id")): record for record in graph.records}
        return {target: self._text(target, records) for target in targets}

    @staticmethod
    def _text(target: str, records: Mapping[str, dict[str, JsonValue]]) -> str | None:
        bead, field = bead_field(target)
        if not bead:
            path: Path = Path(target)
            return path.read_bytes().decode("utf-8") if path.is_file() else None
        held: dict[str, JsonValue] = records.get(bead, {})
        stated: JsonValue = held.get("metadata")
        metadata: dict[str, JsonValue] = stated if isinstance(stated, dict) else {}
        inside: bool = field.startswith(METADATA_PREFIX)
        value: JsonValue = metadata.get(field.removeprefix(METADATA_PREFIX)) if inside else held.get(field)
        return value if isinstance(value, str) else None

    def write(self, target: str, text: str | None) -> None:
        """Write one copy whole.

        Args:
            target: The copy.
            text: Its text; None removes a file this correction created.

        """
        bead, field = bead_field(target)
        if text is None:
            Path(target).unlink()
        elif not bead:
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            self.tools.portfolio(APPLY, write_text, Path(target), text)
        elif field.startswith(METADATA_PREFIX):
            writer: beadgraph.Writer = beadgraph.Writer(self.repo)
            self.tools.portfolio(APPLY, writer.metadata, bead, {field.removeprefix(METADATA_PREFIX): text})
        else:
            changer: beadgraph.Writer = beadgraph.Writer(self.repo)
            self.tools.portfolio(APPLY, changer.bd, ["update", bead, FIELD_FLAGS[field], text])


def prepare(
    folder: Path,
    contents: Mapping[str, str],
    places: Mapping[str, Place],
    copies: Copies,
) -> list[Write]:
    """Back up every copy that a correction changes, and save what each becomes.

    Args:
        folder: The attempt's own folder.
        contents: What each place says after the correction.
        places: The places.
        copies: The copies.

    Returns:
        The writes. A copy that already says it needs none.

    Raises:
        StepError: A copy says neither what it said when its correction was written, nor what it
            becomes. Nothing is written, and its text is a new input.

    """
    wanted: dict[str, tuple[str | None, str]] = {
        target: (place["before"], contents[name])
        for name, place in places.items()
        if digest(contents[name]) != place["before"]
        for target in (place["paths"] or [name])
    }
    now: dict[str, str | None] = copies.read(list(wanted))
    changed: dict[str, tuple[str | None, str]] = {
        target: stated for target, stated in wanted.items() if now[target] != stated[1]
    }
    stale: list[str] = [target for target, (before, _) in changed.items() if digest(now[target]) != before]
    if stale:
        raise StepError(
            APPLY,
            OTHER_CAUSE,
            tuple(f"{target} changed since its correction was written" for target in stale),
        )
    folder.mkdir(parents=True, exist_ok=True)
    writes: list[Write] = []
    for number, (target, (before, content)) in enumerate(changed.items()):
        backup: Path = folder / f"{number}-before"
        after: Path = folder / f"{number}-after"
        after.write_bytes(content.encode("utf-8"))
        backup.write_bytes((now[target] or "").encode("utf-8"))
        writes.append({
            "target": target,
            "before": before,
            "after": str(digest(content)),
            "backup": None if before is None else str(backup),
            "content": str(after),
        })
    write_json(folder / WRITES, json_object({"writes": writes}))
    return writes


def read_writes(folder: Path) -> list[Write] | None:
    """Read the writes an attempt prepared.

    Args:
        folder: The attempt's own folder.

    Returns:
        The writes; None when it prepared none yet.

    """
    path: Path = folder / WRITES
    return check_type(strict_json(path)["writes"], list[Write]) if path.is_file() else None


def _saved(path: str | None) -> str | None:
    return None if path is None else Path(path).read_bytes().decode("utf-8")


def _put_back(writes: Sequence[Write], copies: Copies) -> None:
    """Put back each copy that has its new text, and leave every other copy alone."""
    now: dict[str, str | None] = copies.read([row["target"] for row in writes])
    for row in writes:
        if digest(now[row["target"]]) == row["after"]:
            copies.write(row["target"], _saved(row["backup"]))


def write_all(folder: Path, writes: Sequence[Write], copies: Copies) -> None:
    """Write every copy, or put back those that were written; do nothing once all were written.

    Args:
        folder: The attempt's own folder.
        writes: The writes it prepared.
        copies: The copies.

    Raises:
        StepError: A copy has a third text, or a copy does not keep its new text. No copy is left
            with its new text.

    """
    if (folder / WRITTEN).is_file():
        return
    targets: list[str] = [row["target"] for row in writes]
    now: dict[str, str | None] = copies.read(targets)
    found: dict[str, str | None] = {target: digest(text) for target, text in now.items()}
    third: list[str] = [row["target"] for row in writes if found[row["target"]] not in {row["before"], row["after"]}]
    if third:
        _put_back(writes, copies)
        raise StepError(APPLY, OTHER_CAUSE, tuple(f"someone else changed {target}" for target in third))
    pending: list[Write] = [row for row in writes if found[row["target"]] != row["after"]]
    try:
        for row in pending:
            copies.write(row["target"], _saved(row["content"]))
        _refuse_unwritten(writes, copies)
    except WRITE_ERRORS:
        _put_back(writes, copies)
        raise
    write_json(folder / WRITTEN, {"written": True})


def _refuse_unwritten(writes: Sequence[Write], copies: Copies) -> None:
    """Read every copy back.

    Raises:
        StepError: A copy does not have its new text.

    """
    now: dict[str, str | None] = copies.read([row["target"] for row in writes])
    lost: list[str] = [row["target"] for row in writes if digest(now[row["target"]]) != row["after"]]
    if lost:
        raise StepError(APPLY, OTHER_CAUSE, tuple(f"{target} does not have its corrected text" for target in lost))
