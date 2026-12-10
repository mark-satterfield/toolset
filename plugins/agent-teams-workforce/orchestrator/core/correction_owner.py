"""Choose the Epic that owns a correction record.

The elaboration lane runs a record's correction under its owner Epic, and the correction adds its
work to that Epic. Nothing here writes anything.
"""

from __future__ import annotations

import functools
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

# isort: split
import buildowner
from bead_metadata import ELABORATION_STATES, KEY_ELABORATION_STATE, KEY_WSJF
from matrix_contract import KIND_EPIC, REL_DESCRIBED_BY, REL_DRIVES, EntryId
from matrixquery import ATTR_PRD, ATTR_PRD_PATH
from matrixshared import BASIS_OWNS
from matrixstore import ATTR_BASIS, ID_SEPARATOR
from matrixsync import vault_root
from matrixtraverse import RuleReach, rule_reach
from step_journal_contract import JOURNAL_SUFFIX, BeadId
from typeguard import check_type

from . import step_journal
from .corrections import ArchitectureNeed, EdgeKey, ReleaseNeed, RepositoryNeed, WrongSpecNeed, specification_files

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    import beadgraph

    from .corrections import Correction, Facts
    from .io import JsonValue

ARTIFACTS_FOLDER: Final = "artifacts"
SPECIFICATIONS_FOLDER: Final = "specs"
TRDS_FOLDER: Final = "trds"
TRD_SUFFIX: Final = "-trd"
TRD_FILE: Final = "trd.md"
SPECIFICATION_PATTERN: Final = "spec-*.md"
HEADING_SEPARATOR: Final = "#"
JOURNALS_FOLDER: Final = "correction-journals"
WORK_FOLDER: Final = "work"


def journal_folder(runs: Path, record: str) -> Path:
    """Name the folder of one record's correction.

    Args:
        runs: The folder that holds the step journals' folder.
        record: The record's id.

    Returns:
        The folder of its journal and of what its steps write.

    """
    return runs / JOURNALS_FOLDER / record


def started_epic(runs: Path, record: str) -> str | None:
    """Name the Epic a record's correction already started under, which finishes it.

    Args:
        runs: The folder that holds the step journals' folder.
        record: The record's id.

    Returns:
        The Epic its journal is named for; None when it has no journal.

    """
    held: list[Path] = sorted(journal_folder(runs, record).glob(f"*{JOURNAL_SUFFIX}"))
    return held[0].name.removesuffix(JOURNAL_SUFFIX) if held else None


def journal_file(runs: Path, record: str, epic: str) -> Path:
    """Name a record's journal.

    Args:
        runs: The folder that holds the step journals' folder.
        record: The record's id.
        epic: The Epic that names the journal when the record has none.

    Returns:
        Its path.

    """
    return step_journal.journal_path(journal_folder(runs, record), BeadId(started_epic(runs, record) or epic))


def _under(file: Path, folder: str) -> str | None:
    """Name what a file's path holds directly inside a folder of a given name.

    Returns:
        That name, or None when the file is in no such folder.

    """
    return next((name for parent, name in zip(file.parts, file.parts[1:], strict=False) if parent == folder), None)


def specification_name(file: Path) -> str | None:
    """Name a specification document or a TRD as its Epic's working folder names it.

    Args:
        file: The document, there or filed in the vault.

    Returns:
        Its name; None for any other document.

    """
    if file.match(SPECIFICATION_PATTERN):
        return file.name
    filed: bool = file.parent.name == TRDS_FOLDER and file.stem.endswith(TRD_SUFFIX)
    return TRD_FILE if filed or file.name == TRD_FILE else None


@dataclass(frozen=True)
class Owners:
    """Chooses the owner Epic of each record from facts read once.

    Attributes:
        facts: The tracker, the Tasks that build each matrix entry, the matrix and its roots.

    """

    facts: Facts

    @functools.cached_property
    def _prd_paths(self) -> dict[str, str]:
        """The path of each Epic's PRD, relative to the vault, by the Epic's id."""
        stated: dict[str, object] = {
            entry.id.partition(ID_SEPARATOR)[2]: entry.attributes.get(ATTR_PRD)
            for entry in self.facts.matrix.entries((KIND_EPIC,))
        }
        paths: dict[str, object] = {
            epic: prd.get(ATTR_PRD_PATH) for epic, prd in stated.items() if isinstance(prd, dict)
        }
        return {epic: path for epic, path in paths.items() if isinstance(path, str)}

    @functools.cached_property
    def _vault(self) -> Path:
        return vault_root(self.facts.architecture)

    @functools.cached_property
    def _prds(self) -> dict[str, str]:
        """Each Epic's id by the file stem of its PRD."""
        return {Path(path).stem: epic for epic, path in self._prd_paths.items()}

    @functools.cached_property
    def _reached(self) -> dict[str, frozenset[str]]:
        """The features and other matrix entries each Epic reaches by the rule of reach."""
        reaches: list[RuleReach] = [
            rule_reach(self.facts.matrix, entry.id) for entry in self.facts.matrix.entries((KIND_EPIC,))
        ]
        return {
            reach.epic.partition(ID_SEPARATOR)[2]: frozenset({
                *reach.features,
                *reach.entries,
                *reach.stacks,
                *reach.dependencies,
            })
            for reach in reaches
        }

    def _epic_of(self, task: str) -> str | None:
        found: beadgraph.Bead | None = self.facts.graph.epic_of(task)
        return None if found is None else found.id

    def _usable(self, epic: str | None) -> bool:
        """Tell whether an Epic can own a record: it is open, and it is or will be elaborated.

        Returns:
            True when it can.

        """
        found: beadgraph.Bead | None = self.facts.graph.beads.get(epic or "")
        if found is None or found.closed:
            return False
        return found.metadata.get(KEY_ELABORATION_STATE) in ELABORATION_STATES

    def _wsjf(self, epic: str) -> float:
        found: beadgraph.Bead | None = self.facts.graph.beads.get(epic)
        return float((found.metadata.get(KEY_WSJF) if found else "") or 0)

    def _holding(self, file: Path) -> str | None:
        """Name the Epic whose working files or filed documents hold a file.

        Returns:
            The Epic, or None when the file is in no Epic's folder and is no Epic's TRD.

        """
        working: str | None = _under(file, ARTIFACTS_FOLDER)
        if working in self.facts.graph.beads:
            return working
        filed: str = _under(file, SPECIFICATIONS_FOLDER) or file.stem.removesuffix(TRD_SUFFIX)
        return self._prds.get(filed)

    def specification_epic(self, file: Path) -> str | None:
        """Name the Epic that holds a specification document or a TRD.

        Args:
            file: The document.

        Returns:
            The Epic; None when it holds no such document, so a PRD, a BRD and a design document
            never have one.

        """
        return self._holding(file) if specification_name(file) else None

    def copies(self, file: Path, runs: Path) -> list[Path]:
        """Find every live copy of a specification document or a TRD.

        Args:
            file: The document.
            runs: The folder that holds the step journals' folder.

        Returns:
            The existing files: its Epic's working file, its filed copy in the vault, and each file
            of the same name that an open Task of the Epic names as its specification (a revision,
            for example). Empty when no Epic holds the document.

        """
        epic: str | None = self.specification_epic(file)
        name: str | None = specification_name(file)
        if epic is None or name is None:
            return []
        prd: Path = self._vault / self._prd_paths.get(epic, "")
        home: Path = prd.parent.parent
        filed: Path = (
            home / TRDS_FOLDER / f"{prd.stem}{TRD_SUFFIX}.md"
            if name == TRD_FILE
            else home / SPECIFICATIONS_FOLDER / prd.stem / name
        )
        named: list[Path] = [found for found in self.open_specifications({epic}) if found.name == name]
        known: list[Path] = [runs / ARTIFACTS_FOLDER / epic / name, filed, *sorted(named), file]
        return list(dict.fromkeys(path.resolve() for path in known if path.is_file()))

    def open_tasks(self, epics: Collection[str]) -> list[str]:
        """List the open Tasks of some Epics.

        Args:
            epics: The Epics' ids.

        Returns:
            The Tasks' ids, sorted.

        """
        beads: dict[str, beadgraph.Bead] = self.facts.graph.beads
        return sorted(
            task
            for task, held in beads.items()
            if held.kind == "task" and not held.closed and self._epic_of(task) in epics
        )

    def open_specifications(self, epics: Collection[str]) -> set[Path]:
        """Name every file that an open Task of some Epics names as its specification.

        Args:
            epics: The Epics' ids.

        Returns:
            The files.

        """
        records: dict[str, dict[str, JsonValue]] = self.facts.records
        return set().union(
            *(specification_files(records.get(task, {}), self.facts.project) for task in self.open_tasks(epics)),
        )

    def _described(self, file: Path) -> list[str]:
        """Name the matrix entries a design document describes.

        Returns:
            Their ids; none for a file outside the architecture.

        """
        if not file.is_relative_to(self.facts.architecture):
            return []
        relative: str = str(file.relative_to(self.facts.architecture))
        return sorted({
            link.start
            for link in self.facts.matrix.relationships((REL_DESCRIBED_BY,))
            if link.end.partition(ID_SEPARATOR)[2].partition(HEADING_SEPARATOR)[0] == relative
        })

    def _building(self, entries: Iterable[str]) -> str | None:
        """Choose among the Epics of the entries' owner Tasks.

        Returns:
            The Epic that owns the most entries, else the one with the earliest owner Task, else
            the lowest id; None when no Task builds any of them.

        """
        owners: list[buildowner.Builder] = [
            found for entry in entries if (found := buildowner.owner(self.facts.builders.get(entry, []))) is not None
        ]
        owned: Counter[str] = Counter(found.epic for found in owners)
        chosen: buildowner.Builder | None = min(
            owners,
            key=lambda found: (-owned[found.epic], found.created, found.epic),
            default=None,
        )
        return None if chosen is None else chosen.epic

    def _reaching(self, entries: Sequence[str]) -> str | None:
        """Choose among the Epics that reach the entries.

        Returns:
            The Epic that a ``drives`` relationship records as the owner of one of the entries,
            else the reaching Epic with the highest WSJF, else the lowest id; None when no Epic
            reaches any of them.

        """
        wanted: set[str] = set(entries)
        reaching: set[str] = {epic for epic, reached in self._reached.items() if wanted & reached}
        driving: set[str] = {
            link.start.partition(ID_SEPARATOR)[2]
            for entry in entries
            for link in self.facts.matrix.incoming(EntryId(entry), (REL_DRIVES,))
            if link.attributes.get(ATTR_BASIS) == BASIS_OWNS
        }
        candidates: set[str] = (reaching & driving) or reaching
        return min(candidates, key=lambda epic: (-self._wsjf(epic), epic), default=None)

    def _preferred(self, record: Correction) -> str | None:
        """Choose the owner by what the record is about, whatever that Epic's state.

        Returns:
            The Epic, or None when nothing in the record leads to one.

        """
        if record["kind"] == "edge":
            return self._epic_of(check_type(record["key"], EdgeKey)["consumer"])
        if record["kind"] == "release":
            return self._epic_of(check_type(record["need"], ReleaseNeed)["tasks"][0])
        if record["kind"] == "repository":
            return check_type(record["need"], RepositoryNeed)["epic"]
        if record["kind"] == "architecture":
            return check_type(record["need"], ArchitectureNeed)["epic"]
        entries: list[str] = record["need"]["matrixIds"]
        if record["kind"] == "wrong-spec":
            file: Path = Path(check_type(record["need"], WrongSpecNeed)["file"])
            holding: str | None = self._holding(file)
            if holding is not None:
                return holding
            entries = entries or self._described(file)
        return self._building(entries) or self._reaching(entries)

    def owner(self, record: Correction) -> str | None:
        """Choose the Epic that owns a record.

        The design of a waiting Task's own Epic is what needs the correction, so that Epic owns the
        record when nothing else leads to an open Epic that is or will be elaborated.

        Args:
            record: The record.

        Returns:
            The Epic, whether its elaboration is done or not; None when no waiting Task is under
            an Epic that can own the record either.

        """
        waiting: list[str | None] = [self._epic_of(row["task"]) for row in record["waiting"]]
        return next((epic for epic in (self._preferred(record), *waiting) if self._usable(epic)), None)
