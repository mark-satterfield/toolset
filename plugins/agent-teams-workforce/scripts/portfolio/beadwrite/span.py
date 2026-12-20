"""Read the span's Stories and Tasks: their names and keys, and which items have no code."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
from hierarchy import (
    HierarchyError,
    SpanStories,
    StoryFiles,
    Task,
)
from typeguard import CollectionCheckStrategy, typechecked

# isort: split
from placement_contract import KEY_ITEM_ID, PlacementError, PlacementRuling, parse_placement_ruling

# isort: split
from beadwrite.common import ARGUMENT_ERROR
from beadwrite.plan import plan_tasks

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from beadcontracts import (
        TaskEdge,
    )


@dataclass(frozen=True)
class SpanStory:
    """One Story of a span with its saved Tasks, read once for everything that reasons over the span."""

    name: str
    files: StoryFiles
    tasks: list[Task]


def read_span(span: SpanStories, progress: Callable[[str], None]) -> list[SpanStory]:
    """Read the saved Tasks of every Story of the span.

    Args:
        span: The Stories of the span, in span order, with their saved files.
        progress: Told as each Story is read.

    Returns:
        Each Story, named `S<i>`.

    """
    stories: list[SpanStory] = []
    for index, files in enumerate(span.stories, 1):
        stories.append(SpanStory(f"S{index}", files, plan_tasks(files, None)))
        progress(f"read the Tasks of {files.slug}, Story {index} of {len(span.stories)}")
    return stories


def span_names(stories: list[SpanStory]) -> tuple[dict[str, str], list[tuple[str, str]], dict[str, str]]:
    """Name every Task of the span `S<i>-<local key>`.

    Args:
        stories: The span's Stories, read.

    Returns:
        Name -> the Story's slug, the `(from, to)` edges within each Story by name, and
        name -> the Task's elaboration key.

    """
    slug_of: dict[str, str] = {}
    intra: list[tuple[str, str]] = []
    elab: dict[str, str] = {}
    for story in stories:
        for task in story.tasks:
            name: str = f"{story.name}-{task.key}"
            slug_of[name] = story.files.slug
            elab[name] = task.elab_key or ""
            intra += [(f"{story.name}-{dep}", name) for dep in task.depends_on]
    return slug_of, intra, elab


def no_progress(_detail: str) -> None:
    """Take no notice of progress."""


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def span_tasks(span: SpanStories) -> tuple[dict[str, str], list[tuple[str, str]], dict[str, str]]:
    """Return every saved Task of the span by its `S<i>-<local key>` name.

    The Story at index i of the span is `S<i+1>`. Reads the saved documents only; runs no
    `bd` command.

    Args:
        span: The Stories of the span, in span order, with their saved files.

    Returns:
        Name -> the Story's slug, the `(from, to)` edges within each Story by name, and
        name -> the Task's elaboration key.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(span, SpanStories)):
        raise TypeError(ARGUMENT_ERROR)
    return span_names(read_span(span, no_progress))


def accept_edges(
    saved: list[TaskEdge],
    slug_of: dict[str, str],
) -> tuple[list[TaskEdge], list[TaskEdge], set[tuple[str, str]]]:
    """Split the saved edges into accepted and rejected ones.

    Args:
        saved: The saved edges.
        slug_of: Task name -> its Story's slug.

    Returns:
        The accepted edges, the rejected ones with the reason, and `(from, to)` by name
        for each accepted edge.

    """
    e: TaskEdge
    frm: str
    to: str
    a: str | None
    b: str | None
    accepted: list[TaskEdge] = []
    rejected: list[TaskEdge] = []
    pairs: set[tuple[str, str]] = set()
    for e in saved:
        frm, to = str(e.get("from") or ""), str(e.get("to") or "")
        a, b = slug_of.get(frm), slug_of.get(to)
        if a is None or b is None:
            why: str = "an end is not a Task of this run"
        elif a == b:
            why = "both ends are in the same Story"
        elif (frm, to) in pairs:
            why = "a duplicate"
        else:
            pairs.add((frm, to))
            accepted.append(
                {
                    "from": frm,
                    "to": to,
                    "kind": e.get("kind"),
                    "reason": e.get("reason"),
                },
            )
            continue
        rejected.append({"from": frm, "to": to, "reason": why})
    return accepted, rejected, pairs


def codeless_items(span_file: Path) -> set[str]:
    """Return the items the span file records as having no code here.

    Args:
        span_file: The span file.

    Returns:
        Their ids.

    Raises:
        HierarchyError: The span file cannot be read or does not conform to the placement contract.

    """
    try:
        ruling: PlacementRuling = parse_placement_ruling(json.loads(span_file.read_text(encoding="utf-8")))
    except (OSError, ValueError, PlacementError) as exc:
        message: str = f"cannot read the span file {span_file}: {exc}"
        raise HierarchyError(message) from exc
    return {entry[KEY_ITEM_ID].strip() for entry in ruling["noCode"] if entry[KEY_ITEM_ID].strip()}
