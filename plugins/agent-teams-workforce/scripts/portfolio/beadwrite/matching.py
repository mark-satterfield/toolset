"""Match a Story's planned Tasks to the Task beads it already has."""

from __future__ import annotations

from collections import Counter
from operator import itemgetter
from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split

# isort: split
from bead_metadata import (
    KEY_ELAB_KEY,
    KEY_REQUIREMENT_IDS,
)

# isort: split
from beadwrite.common import by_elab_key, cited_ids, normalized
from beadwrite.plan import title_key

if TYPE_CHECKING:
    import beadgraph
    import hierarchy
    from beadcontracts import (
        StoryBuild,
    )
    from beadgraph import (
        Bead,
    )
    from hierarchy import (
        Task,
    )


def _candidate_pairs(
    rest: list[Task],
    free: list[Bead],
    items: dict[str, StoryBuild],
) -> list[tuple[int, int, str, Task, Bead]]:
    """Rank unmatched Tasks by shared cited architecture items.

    Each bead's cited items are read once and indexed by item, so a Task meets only the beads
    that cite one of its items.

    Returns:
        Pairs ordered later by overlap, task order, and bead identifier.

    """
    cited_by: dict[str, set[str]] = {}
    beads: dict[str, Bead] = {}
    for bead in free:
        beads[bead.id] = bead
        for item in cited_ids(bead.metadata.get(KEY_REQUIREMENT_IDS)):
            cited_by.setdefault(item, set()).add(bead.id)
    pairs: list[tuple[int, int, str, Task, Bead]] = []
    for order, task in enumerate(rest):
        overlap: Counter[str] = Counter(
            bead_id for item in {i for i in task.requirement_ids if i in items} for bead_id in cited_by.get(item, ())
        )
        pairs.extend((-count, order, bead_id, task, beads[bead_id]) for bead_id, count in overlap.items())
    return pairs


def match_tasks(
    tasks: list[Task],
    beads: list[Bead],
    slug: str,
    items: dict[str, StoryBuild],
) -> tuple[dict[str, Bead], list[Bead]]:
    """Match each of a Story's Tasks to the Task bead it is, and return the beads left over.

    A Task is the bead that carries its elaboration key. Every other Task is matched against the
    Story's Task beads that elaboration wrote (elaboration key `task:<slug>:...`), that are not
    closed and that no Task holds by key, whatever key they were written under: first by
    the delta items both cite, the pair citing the most in common first (then build order,
    then bead id), then by title. A bead is matched to one Task at most, so a Task whose
    cited items changed keeps its bead instead of getting a second one.

    Args:
        tasks: The Story's Tasks, in build order, each with its elaboration key.
        beads: The Story's Task beads, closed ones included, in id order.
        slug: The Story's repository slug.
        items: Every detailed delta item of the Epic, as `detailed_items` returns them.

    Returns:
        Task local key -> its bead, and the candidate beads no Task matched, in id order.

    """
    t: Task
    keyed: dict[str, beadgraph.Bead] = by_elab_key(beads)
    matched: dict[str, Bead] = {}
    used: set[str] = set()
    for t in tasks:
        b: beadgraph.Bead | None = keyed.get(t.elab_key or "")
        if b is not None and b.id not in used:
            matched[t.key] = b
            used.add(b.id)
    prefix: str = f"task:{slug}:"
    free: list[beadgraph.Bead] = [
        b
        for b in beads
        if b.id not in used and not b.closed and str(b.metadata.get(KEY_ELAB_KEY) or "").startswith(prefix)
    ]
    rest: list[hierarchy.Task] = [t for t in tasks if t.key not in matched]
    pairs: list[tuple[int, int, str, hierarchy.Task, beadgraph.Bead]] = _candidate_pairs(rest, free, items)
    for _, _, _, t, b in sorted(pairs, key=itemgetter(slice(3))):
        if t.key not in matched and b.id not in used:
            matched[t.key] = b
            used.add(b.id)
    for t in rest:
        if t.key in matched:
            continue
        titled: str = title_key(t, slug)
        for b in free:
            if b.id not in used and (
                normalized(b.title) == normalized(t.title) or b.metadata.get(KEY_ELAB_KEY) == titled
            ):
                matched[t.key] = b
                used.add(b.id)
                break
    return matched, [b for b in free if b.id not in used]
