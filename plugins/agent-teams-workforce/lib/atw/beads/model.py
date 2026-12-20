"""Beads as typed values: a bead read from ``bd --json``, a change to one, a new one, an edge.

``bd`` JSON is validated here, at entry, and nothing else handles raw ``bd`` output. Status names
and their categories, and the pipeline's ``run_*`` metadata key names (declared in the
``beads-contract`` skill and generated into ``bead_metadata.py``), are re-exported from here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from atw.plugin_paths import add_script_folders

add_script_folders()

from bead_metadata import (  # ruff: ignore[module-import-not-at-top-of-file] - the folder is put on sys.path just above
    KEY_ELAB_KEY,
    KEY_PRD_PATH,
    KEY_REPO_PATH,
    KEY_RUN_ATTEMPTS,
    KEY_RUN_COST_USD,
    KEY_RUN_FAILURE_FINGERPRINT,
    KEY_RUN_FAILURE_LOG,
    KEY_RUN_FAILURE_MESSAGE,
    KEY_RUN_FAILURE_REPEATS,
    KEY_RUN_FAILURES,
    KEY_RUN_NOT_BEFORE,
    KEY_RUN_PR_URL,
    KEY_RUN_PROGRESS,
    KEY_RUN_SECONDS,
    KEY_RUN_STARTED_AT,
    KEY_RUN_WAITING,
    KEY_WSJF,
    RUN_KEYS,
)
from infra_vocabulary import INFRA_TYPES  # ruff: ignore[module-import-not-at-top-of-file] - the folder is put on sys.path just above

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = [
    "KEY_ELAB_KEY",
    "KEY_PRD_PATH",
    "KEY_REPO_PATH",
    "KEY_RUN_ATTEMPTS",
    "KEY_RUN_COST_USD",
    "KEY_RUN_FAILURES",
    "KEY_RUN_FAILURE_FINGERPRINT",
    "KEY_RUN_FAILURE_LOG",
    "KEY_RUN_FAILURE_MESSAGE",
    "KEY_RUN_FAILURE_REPEATS",
    "KEY_RUN_NOT_BEFORE",
    "KEY_RUN_PROGRESS",
    "KEY_RUN_PR_URL",
    "KEY_RUN_SECONDS",
    "KEY_RUN_STARTED_AT",
    "KEY_RUN_WAITING",
    "KEY_WSJF",
    "RUN_KEYS",
    "Bead",
    "BeadChange",
    "BeadFormatError",
    "BeadSpec",
    "Edge",
]

OPEN: Final = "open"
IN_PROGRESS: Final = "in_progress"
CLOSED: Final = "closed"
READY: Final = "ready"
DONE: Final = "done"
BUILT: Final = "built"
DEPLOYED: Final = "deployed"
CUSTOM_STATUSES: Final[Mapping[str, str]] = MappingProxyType({
    BUILT: "done",
    DEPLOYED: "done",
    READY: "active",
    DONE: "done",
})
"""Each custom status with its beads category (``status.custom``): ``done`` satisfies what it blocks."""
FINISHED_STATUSES: Final[frozenset[str]] = frozenset({CLOSED, BUILT, DEPLOYED, DONE})
HOLD_LABEL: Final = "hold"
BUILD_TYPES: Final[frozenset[str]] = frozenset({"task", *INFRA_TYPES})
"""The bead types the build works on: a Task, and each infrastructure type of ``infra_vocabulary``."""
MVP_LABEL_PREFIX: Final = "mvp:"

type BeadKind = Literal["epic", "story", "task"]


class BeadFormatError(ValueError):
    """``bd`` printed JSON that is not a bead."""


def _text(raw: Mapping[str, object], key: str, *, required: bool) -> str:
    value: object = raw.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        message: str = f"bead field {key!r} is {type(value).__name__}, not text"
        raise BeadFormatError(message)
    return value


def _labels(raw: Mapping[str, object]) -> tuple[str, ...]:
    value: object = raw.get("labels")
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(label, str) for label in value):
        message: str = "bead field 'labels' is not a list of text"
        raise BeadFormatError(message)
    return tuple(str(label) for label in value)


def _metadata(raw: Mapping[str, object]) -> Mapping[str, str]:
    value: object = raw.get("metadata")
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, dict):
        message: str = "bead field 'metadata' is not an object"
        raise BeadFormatError(message)
    return MappingProxyType({str(key): item if isinstance(item, str) else str(item) for key, item in value.items()})


@dataclass(frozen=True)
class Bead:
    """One bead as ``bd`` reports it."""

    id: str
    title: str
    type: str
    status: str
    assignee: str = ""
    parent: str = ""
    labels: tuple[str, ...] = ()
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    created_at: str = ""
    description: str = ""
    record: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}), compare=False, repr=False)
    """The whole object ``bd`` printed, for a reader that needs a field this class does not name (a fingerprint)."""

    @classmethod
    def from_json(cls, raw: object) -> Bead:
        """Validate one object of ``bd ... --json`` output.

        Args:
            raw: The parsed object.

        Returns:
            The bead.

        Raises:
            BeadFormatError: The object is not a bead.

        """
        if not isinstance(raw, dict):
            message: str = f"bead is {type(raw).__name__}, not an object"
            raise BeadFormatError(message)
        fields: dict[str, object] = {str(key): value for key, value in raw.items()}
        return cls(
            id=_text(fields, "id", required=True),
            title=_text(fields, "title", required=False),
            type=_text(fields, "issue_type", required=True),
            status=_text(fields, "status", required=True),
            assignee=_text(fields, "assignee", required=False),
            parent=_text(fields, "parent", required=False),
            labels=_labels(fields),
            metadata=_metadata(fields),
            created_at=_text(fields, "created_at", required=False),
            description=_text(fields, "description", required=False),
            record=MappingProxyType(fields),
        )

    def meta(self, key: str) -> str:
        """Return a metadata value, empty when unset.

        Args:
            key: The metadata key.

        Returns:
            The value.

        """
        return self.metadata.get(key, "")


@dataclass(frozen=True)
class BeadChange:
    """One ``bd update``: every field None or empty is left as it is."""

    status: str | None = None
    assignee: str | None = None
    parent: str | None = None
    title: str | None = None
    description: str | None = None
    force: bool = False
    """Let a status of the done category stand while the bead has open children (``bd update --force``)."""
    set_metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    unset_metadata: tuple[str, ...] = ()
    add_labels: tuple[str, ...] = ()
    remove_labels: tuple[str, ...] = ()

    def arguments(self) -> list[str]:
        """Return the ``bd update`` flags of this change.

        Returns:
            The flags, in a stable order.

        """
        flags: list[str] = []
        if self.status is not None:
            flags += ["--status", self.status]
        if self.assignee is not None:
            flags += ["--assignee", self.assignee]
        if self.parent is not None:
            flags += ["--parent", self.parent]
        if self.title is not None:
            flags += ["--title", self.title]
        if self.description is not None:
            flags += ["--description", self.description]
        if self.force:
            flags.append("--force")
        flags += [
            part for key, value in sorted(self.set_metadata.items()) for part in ("--set-metadata", f"{key}={value}")
        ]
        flags += [part for key in self.unset_metadata for part in ("--unset-metadata", key)]
        flags += [part for label in self.add_labels for part in ("--add-label", label)]
        flags += [part for label in self.remove_labels for part in ("--remove-label", label)]
        return flags


@dataclass(frozen=True)
class BeadSpec:
    """A bead to create."""

    kind: BeadKind
    title: str
    description: str
    parent: str | None
    labels: Sequence[str] = ()
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    acceptance: str = ""
    notes: str = ""


@dataclass(frozen=True)
class Edge:
    """A dependency: ``from_id`` depends on ``to_id`` (``to_id`` blocks ``from_id`` for type blocks)."""

    from_id: str
    to_id: str
    type: str = "blocks"
