"""``create_bead``: the one function that creates an Epic, Story or Task.

A Story or Task is created under its parent with ``--parent``, so it gets the hierarchical id
``<parent>.<n>``, and with ``--no-inherit-labels``, so it never carries its parent's ``mvp:*``,
``prd:*`` or ``hold`` label. The ``elab_key`` makes the call idempotent: a second call with the same
key under the same parent returns the bead the first created.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from atw.beads.model import KEY_ELAB_KEY, Bead, BeadKind, BeadSpec

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from atw.ports import Beads

EPIC: Final = "epic"
NO_METADATA: Final[Mapping[str, str]] = MappingProxyType({})


async def create_bead(  # ruff: ignore[too-many-parameters] - every keyword is one field of the bead
    beads: Beads,
    *,
    kind: BeadKind,
    parent: str | None,
    key: str,
    title: str,
    description: str,
    labels: Sequence[str] = (),
    metadata: Mapping[str, str] = NO_METADATA,
    acceptance: str = "",
    notes: str = "",
) -> Bead:
    """Create a bead, or return the one an earlier call created with the same key.

    Args:
        beads: The beads port.
        kind: epic, story or task.
        parent: The parent's id; None only for an Epic.
        key: The idempotency key (``elab_key``), unique under the parent.
        title: The title.
        description: The description.
        labels: The bead's own labels; nothing is inherited.
        metadata: Metadata to set; ``elab_key`` is added.
        acceptance: The acceptance criteria, empty for none.
        notes: The notes, empty for none.

    Returns:
        The created bead, or the existing one with that key.

    Raises:
        ValueError: An Epic was given a parent, a Story or Task was given none, or the key is empty.

    """
    if (kind == EPIC) != (parent is None):
        message: str = f"a {kind} {'takes no parent' if kind == EPIC else 'needs a parent'}, got parent {parent!r}"
        raise ValueError(message)
    if not key:
        message = "create_bead needs a non-empty key"
        raise ValueError(message)
    existing: list[Bead] = await beads.list(
        type=kind if parent is None else None,
        parent=parent,
        metadata_fields={KEY_ELAB_KEY: key},
        include_closed=True,
    )
    if existing:
        return existing[0]
    spec: BeadSpec = BeadSpec(
        kind=kind,
        title=title,
        description=description,
        parent=parent,
        labels=tuple(labels),
        metadata=MappingProxyType({**metadata, KEY_ELAB_KEY: key}),
        acceptance=acceptance,
        notes=notes,
    )
    return await beads.create(spec)
