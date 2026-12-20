"""Merge a corrective pass's Tasks into a Story's saved Tasks file."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import contracts
from beadcontracts import (
    CorrectionRejection,
    TaskCorrection,
    TaskEdge,
)
from contracts import JsonObject, JsonValue, json_object
from hierarchy import (
    ARG_REMEDIATES_REPOSITORY,
    HierarchyError,
    StoryFiles,
    size_metadata,
    str_list,
    work_items,
)
from typeguard import CollectionCheckStrategy, check_type, typechecked

# isort: split
from bead_metadata import (
    ARG_REQUIREMENT_IDS,
)

# isort: split
from beadwrite.common import ARGUMENT_ERROR

#: Who records a work item as `done` when the corrective pass states no work is needed.
NO_WORK_RULED_BY = "task-decomposition corrective pass"


def _write_json(path: Path, value: JsonObject) -> None:
    """Write a JSON file whole, through a temporary file beside it.

    Args:
        path: The file.
        value: Its content.

    """
    temp: Path = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", "utf-8")
    temp.replace(path)


def _local_keys(start: list[JsonObject]) -> Iterator[str]:
    """Yield fresh local Task keys `T<n>` past every key already in the file.

    Args:
        start: The Tasks already saved.

    Yields:
        The next unused key.

    """
    taken: set[str] = {str(t.get("key") or "") for t in start}
    n: int = 1 + max(
        (int(k[1:]) for k in taken if re.fullmatch(r"T\d+", k)),
        default=0,
    )
    while True:
        if f"T{n}" not in taken:
            yield f"T{n}"
        n += 1


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
class _TaskCorrection:
    """Merge a single correction while retaining its original Task document."""

    path: Path
    saved: JsonObject
    fix: JsonObject
    existing: list[JsonObject]
    work: set[str]
    cited: set[str]
    gap: set[str]
    original_scores: dict[str, JsonObject]
    unsized: set[str]
    fresh: Iterator[str]
    keymap: dict[str, str]
    taken: set[str]
    added: list[JsonObject]
    rejected: list[CorrectionRejection]
    dropped: list[str | None]
    trimmed: list[str | None]
    keys: set[str]
    resized: list[str]

    def __init__(self, files: StoryFiles, correction: Path) -> None:
        if not (isinstance(files, StoryFiles)) or not (isinstance(correction, Path)):
            raise TypeError(ARGUMENT_ERROR)
        self.files: StoryFiles = files
        self.correction: Path = correction

    def execute(self) -> TaskCorrection:
        """Merge new tasks, edges, and justified score corrections.

        Returns:
            The exact accepted and rejected correction results.

        Raises:
            HierarchyError: The correction incorrectly declares no work.

        """
        task: JsonObject
        self.path = self.files.tasks_file
        self.saved = json_object(json.loads(self.path.read_text("utf-8")))
        self.fix = json_object(json.loads(self.correction.read_text("utf-8")))
        if "noWork" in self.fix:
            message: str = "noWork is not a Task correction"
            raise HierarchyError(message)
        self.existing = check_type(
            self.saved["tasks"],
            list[JsonObject],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        )
        self.work = set(work_items(self.files))
        self.cited = {i for t in self.existing for i in str_list(t.get(ARG_REQUIREMENT_IDS))}
        self.gap = self.work - self.cited
        self.original_scores = {
            str(s["key"]): s
            for s in check_type(
                self.saved.get("scores", []),
                list[JsonObject],
                collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
            )
        }
        self.unsized = {
            str(t["key"]) for t in self.existing if not size_metadata(self.original_scores.get(str(t["key"])))
        }
        self.fresh = _local_keys(self.existing)
        self.remediated: bool = any(t.get(ARG_REMEDIATES_REPOSITORY) for t in self.existing)
        self.keymap: dict[str, str] = {}
        self.taken: set[str] = set()
        self.added: list[JsonObject] = []
        self.rejected: list[CorrectionRejection] = []
        self.dropped: list[str | None] = []
        self.trimmed: list[str | None] = []
        for task in check_type(
            self.fix["tasks"],
            list[JsonObject],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        ):
            if self._remediation(task):
                continue
            ids: set[str] = set(str_list(task.get(ARG_REQUIREMENT_IDS)))
            if not ids or not ids <= self.gap:
                self.rejected.append({
                    "task": check_type(task.get("key"), str | None),
                    "reason": "cites items outside the gap",
                })
                continue
            remaining: set[str] = ids - self.taken
            if not remaining:
                self.dropped.append(check_type(task.get("key"), str | None))
                continue
            if remaining != ids:
                self.trimmed.append(check_type(task.get("key"), str | None))
            key: str = next(self.fresh)
            self.keymap[str(check_type(task.get("key"), str | None))] = key
            self.added.append(json_object({**task, "key": key, ARG_REQUIREMENT_IDS: sorted(remaining)}))
            self.taken.update(remaining)
        self._edges()
        self._scores()
        self.saved["tasks"] = [json_object(row) for row in [*self.existing, *self.added]]
        self.saved["scores"] = [json_object(row) for row in self.original_scores.values()]
        _write_json(self.path, self.saved)
        return {
            "ok": True,
            "added": [check_type(t["key"], str) for t in self.added],
            "resized": self.resized,
            "rejected": self.rejected,
            "dropped": self.dropped,
            "trimmed": self.trimmed,
            "uncited": sorted(self.gap - self.taken),
        }

    def _remediation(self, task: JsonObject) -> bool:
        """Add the one Task that remediates the repository when the saved Tasks hold none.

        Returns:
            True when the Task remediates the repository and was added: it cites no item.

        """
        if not task.get(ARG_REMEDIATES_REPOSITORY) or self.remediated:
            return False
        key: str = next(self.fresh)
        self.keymap[str(check_type(task.get("key"), str | None))] = key
        self.added.append(json_object({**task, "key": key, ARG_REQUIREMENT_IDS: []}))
        self.remediated = True
        return True

    def _edges(self) -> None:
        """Merge validated correction edges into the saved document."""
        edge: TaskEdge
        self.keys = {str(t["key"]) for t in self.existing} | set(self.keymap.values())
        for edge in check_type(
            self.fix["edges"],
            list[TaskEdge],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        ):
            frm: str = self.keymap.get(edge["from"], edge["from"])
            to: str | None = self.keymap.get(edge["to"])
            if to and frm in self.keys:
                saved_edges: list[contracts.JsonValue] = check_type(
                    self.saved.setdefault("edges", []),
                    list[JsonValue],
                    collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
                )
                saved_edges.append({"from": frm, "to": to})
            else:
                self.rejected.append({"edge": edge, "reason": "edge is not into a new Task"})

    def _scores(self) -> None:
        """Merge validated correction scores into the saved document."""
        score: JsonObject
        self.resized = []
        for score in check_type(
            self.fix["scores"],
            list[JsonObject],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        ):
            original: str = str(score["key"])
            key: str = self.keymap.get(original, original)
            if not size_metadata(score) or (original not in self.keymap and key not in self.unsized):
                self.rejected.append({"score": original, "reason": "invalid or outside unsized keys"})
                continue
            self.original_scores[key] = {**score, "key": key}
            if key in self.unsized:
                self.resized.append(key)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def add_corrective_tasks(files: StoryFiles, *, correction: Path) -> TaskCorrection:
    """Merge one gap repair into the Story's Tasks file while retaining its Tasks.

    A correction merged a second time adds nothing: its Tasks cite items the first merge covered.

    Returns:
        The accepted and rejected correction details.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(files, StoryFiles)) or not (isinstance(correction, Path)):
        raise TypeError(ARGUMENT_ERROR)
    return _TaskCorrection(files, correction).execute()
