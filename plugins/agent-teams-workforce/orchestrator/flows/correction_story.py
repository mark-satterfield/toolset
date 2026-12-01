"""Choose the Story that a correction's missing work belongs to.

The owner Epic's open Story for the repository takes the work when nothing of it has been
deployed, its files are found, it already builds every entry the work needs, and it still has an
open Task. Otherwise the work needs a Story of its own. Nothing is written here.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

import hierarchy
from bead_metadata import KEY_REPO_PATH
from matrix_contract import EntryId
from step_journal_contract import STATUS_PLANNED, BeadId, Journal
from typeguard import check_type

from orchestrator.core import pipeline_steps, step_journal
from orchestrator.core.io import JsonValue, json_object
from orchestrator.flows.correction_resolve import JOURNALS
from orchestrator.flows.repo_scoping import can_build, placements, repository_name
from orchestrator.flows.spec_authoring import story_used_as_built
from orchestrator.flows.story_files import story_source

if TYPE_CHECKING:
    from collections.abc import Collection

    import beadgraph

    from orchestrator.core.corrections import Correction, Facts
    from orchestrator.flows.correction_matrix import Element

STORY: Final = "correction story"
"""The value artifact that holds the choice; ``correction.tasks`` reads it."""
ARTIFACTS: Final = "artifacts"
SPECIFICATIONS: Final = ("spec", "data model", "criteria")
"""A Story's specification documents, by their names among its files."""


class StoryChoice(TypedDict):
    """Where missing work goes: its repository, the entries it builds, and the Story's files.

    ``source`` is what ``story_files.story_source`` returns for the open Story that takes the
    work. For a new Story, ``correction_new_story`` gives the same shape with an empty ``story``;
    until it does, the source is None.
    """

    epic: str
    repository: str
    entries: list[str]
    source: dict[str, JsonValue] | None


def needed_entries(record: Correction, added: Collection[Element], facts: Facts) -> list[str]:
    """Name the entries that the missing work builds.

    Args:
        record: The record.
        added: The elements the correction's design adds.
        facts: The matrix.

    Returns:
        The record's entries that a Story can build, then the added elements.

    """
    stated: list[str] = [name for name in record["need"]["matrixIds"] if can_build(facts.matrix, EntryId(name))]
    return list(dict.fromkeys([*stated, *(row["id"] for row in added)]))


def work_repository(
    stated: str | None,
    entries: Collection[str],
    added: Collection[Element],
    facts: Facts,
) -> str | None:
    """Name the repository that the missing work goes in.

    A stack the naming command can name no repository for raises ``ValueError``.

    Args:
        stated: The repository the correction's scope names.
        entries: The entries the work builds.
        added: The elements the correction's design adds.
        facts: The matrix as the design will leave it.

    Returns:
        The stated name; else the repository of the home stack of an added element, or of the
        first entry that has one; None when none is known.

    """
    if stated:
        return stated
    stacks: list[EntryId] = [
        *(EntryId(row["stack"]) for row in added),
        *(stack for entry in entries for stack in placements(facts.matrix, EntryId(entry))),
    ]
    return repository_name(facts.matrix, stacks[0]) if stacks else None


def _untouched(journals: Path, story: str) -> bool:
    """Tell whether a Story's deployment has not started.

    Returns:
        True when the Story has no journal, or every deployment step of it is still planned. A
        done step that wrote the Story or its Tasks is no deployment.

    """
    path: Path = step_journal.journal_path(journals, BeadId(story))
    if not path.is_file():
        return True
    journal: Journal = step_journal.read_journal(path)
    deploys: set[str | None] = {plan.get("script") for plan in pipeline_steps.plans(journal["pipeline"])}
    return all(step["status"] == STATUS_PLANNED for step in journal["steps"] if step.get("script") in deploys)


def takes_work(facts: Facts, story: str, runs: Path) -> bool:
    """Tell whether a Story can still get a Task.

    Args:
        facts: The tracker.
        story: The Story.
        runs: The folder that holds the step journals' folder.

    Returns:
        True for an open Story with an open Task, when its deployment has not started.

    """
    beads: dict[str, beadgraph.Bead] = facts.graph.beads
    found: beadgraph.Bead | None = beads.get(story)
    return (
        found is not None
        and found.kind == "story"
        and not found.closed
        and any(held.kind == "task" and not held.closed and held.parent == story for held in beads.values())
        and _untouched(runs / JOURNALS, story)
    )


def _built(source: dict[str, JsonValue]) -> set[str]:
    """Name the entries a Story builds, without those it only uses as built.

    Returns:
        The matrix ids.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    span: hierarchy.SpanFiles = hierarchy.SpanFiles(Path(files["span"]), Path(files["elements"]))
    items: list[dict[str, JsonValue]] = [json_object(item) for item in hierarchy.story_builds(span).values()]
    built: set[str] = {str(item.get("matrixId")) for item in items if item["slug"] == source["slug"]}
    contracts, data_model, criteria = (Path(files[name]) for name in SPECIFICATIONS)
    return built - set(story_used_as_built(contracts, data_model, criteria))


def open_stories(
    facts: Facts,
    epic: str,
    repository: str,
    entries: Collection[str],
    runs: Path,
) -> list[dict[str, JsonValue]]:
    """Find the open Stories that can take missing work.

    Args:
        facts: The tracker.
        epic: The owner Epic.
        repository: The name of the work's repository.
        entries: The entries the work builds.
        runs: The folder that holds the step journals' folder.

    Returns:
        What ``story_files.story_source`` returns for each Story that can, in id order.

    """
    beads: dict[str, beadgraph.Bead] = facts.graph.beads
    candidates: list[beadgraph.Bead] = [
        beads[name]
        for name in sorted(beads)
        if beads[name].parent == epic
        and Path(beads[name].metadata.get(KEY_REPO_PATH, "")).name.casefold() == repository.casefold()
        and takes_work(facts, name, runs)
    ]
    found: list[dict[str, JsonValue] | str] = [
        story_source(runs / JOURNALS, runs / ARTIFACTS, story, beads[epic]) for story in candidates
    ]
    return [source for source in found if isinstance(source, dict) and _built(source) >= set(entries)]
