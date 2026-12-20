"""Constants and small helpers every part of the beadwrite package shares: text comparison, keyed lookups."""

from __future__ import annotations

import json
from typing import Final

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
from atw.beads.model import BeadChange
from beadgraph import (
    Bead,
    Graph,
    Writer,
    same_value,
)
from contracts import JsonInput, JsonValue
from typeguard import CollectionCheckStrategy, check_type, typechecked

# isort: split
from bead_metadata import (
    BUILD_LIFECYCLE_KEYS,
    CDS_AUDIT_KEYS,
    KEY_ELAB_KEY,
)
from matrix_contract import REL_IMPORTS, REL_READS, REL_RUNS_IN
from task_deps_contract import KIND_CONTRACT, KIND_DATA, KIND_INFRASTRUCTURE

# isort: split

#: The metadata keys the build lane writes on a Task; any of them set means the Task was started.
INFRASTRUCTURE_LABEL: Final = "infrastructure"
"""The label of the infrastructure vocabulary (`infra-vocabulary.schema.json`) that marks an infrastructure Task,
so its build adds the Infra Intent phase."""
_BUILD_LANE_KEYS: Final[frozenset[str]] = frozenset((*BUILD_LIFECYCLE_KEYS, *CDS_AUDIT_KEYS))

ARGUMENT_ERROR: str = "Arguments violate the beadwrite input contract"


#: The one status a matched Task is rewritten in; a Story is rewritten in any status but closed.
OPEN = "open"

#: The Task edge kind each architecture-side relationship between two built items makes, first match wins.
EDGE_KIND: Final[dict[str, str]] = {
    REL_IMPORTS: KIND_CONTRACT,
    REL_READS: KIND_DATA,
    REL_RUNS_IN: KIND_INFRASTRUCTURE,
}

#: The priority `bd create` gives a bead when none is passed.
DEFAULT_PRIORITY = 2


def normalized(text: JsonValue) -> str:
    """Return the text with its whitespace collapsed, as matching compares it.

    Args:
        text: The text.

    Returns:
        The collapsed text.

    """
    return " ".join(str(text or "").split())


def json_text(value: JsonInput) -> str:
    """Return compact JSON, as metadata stores it.

    Args:
        value: The value.

    Returns:
        The JSON text.

    """
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _same(stored: JsonValue, wanted: str) -> bool:
    """Return whether a metadata value read back equals the value to be written.

    Args:
        stored: The value on the bead.
        wanted: The value to write.

    Returns:
        True when writing it would change nothing.

    """
    if stored is None:
        return False
    return same_value(stored, wanted) or str(stored).lower() == wanted.lower()


async def refresh_bead(
    writer: Writer,
    bead: Bead,
    title: str,
    text: str,
    metadata: dict[str, str],
) -> bool:
    """Update an open bead's prose and metadata where they differ, in one `bd update`.

    Args:
        writer: The tracker writer.
        bead: The bead as it stands.
        title: Its title.
        text: Its description.
        metadata: Its metadata; each key is merged onto the bead's.

    Returns:
        True when anything was written.

    """
    reworded: bool = normalized(title) != normalized(bead.title) or normalized(text) != normalized(bead.description)
    changed: dict[str, str] = {
        key: value for key, value in metadata.items() if not _same(bead.metadata.get(key), value)
    }
    if not reworded and not changed:
        return False
    await writer.update(
        bead.id,
        BeadChange(
            title=title if reworded else None,
            description=text if reworded else None,
            set_metadata=changed,
        ),
    )
    return True


def children_of(graph: Graph, parent: str, kind: str) -> list[Bead]:
    """Return the beads of one kind directly beneath a parent, in id order.

    Args:
        graph: The tracker graph.
        parent: The parent id.
        kind: The issue type.

    Returns:
        The beads.

    """
    return sorted(
        (b for b in graph.beads.values() if b.parent == parent and b.kind == kind),
        key=lambda b: b.id,
    )


def by_elab_key(beads: list[Bead]) -> dict[str, Bead]:
    """Return beads by their elaboration key, the first one winning.

    Args:
        beads: The beads.

    Returns:
        elaboration key -> bead.

    """
    b: Bead
    out: dict[str, Bead] = {}
    for b in beads:
        key: str | None = b.metadata.get(KEY_ELAB_KEY)
        if key and key not in out:
            out[key] = b
    return out


def story_of(graph: Graph, epic_id: str, slug: str) -> Bead | None:
    """Return the Story under the Epic whose elaboration key is `story:<slug>`.

    Args:
        graph: The tracker graph.
        epic_id: The Epic.
        slug: The Story's repository slug.

    Returns:
        The Story, or None.

    """
    return by_elab_key(children_of(graph, epic_id, "story")).get(f"story:{slug}")


def cited_ids(value: JsonValue) -> list[str]:
    """Return the ids a bead's `requirement_ids` metadata holds.

    Args:
        value: The metadata value: a JSON list, as written, or a list.

    Returns:
        The ids; empty when the value holds none.

    """
    if isinstance(value, str):
        try:
            decoded: object = json.loads(value)
            value = check_type(decoded, JsonValue, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, str)]


#: The statuses of a Task no one has started building.
UNSTARTED = frozenset({"open", "blocked", "deferred"})


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def task_started(bead: Bead) -> bool:
    """Deferred is an owner ruling; any build-lane fact protects existing work.

    Returns:
        The computed task started result.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(bead, Bead)):
        raise TypeError(ARGUMENT_ERROR)
    return bead.status not in {"open", "blocked"} or any(
        key in _BUILD_LANE_KEYS and bool(value) for key, value in bead.metadata.items()
    )
