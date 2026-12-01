"""The files an elaborated Story was written from, read without changing a journal.

New work is added to a Story from the same files its elaboration wrote: its span, its
specification documents, its contexts and its Tasks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import hierarchy
from bead_metadata import KEY_ELAB_KEY, KEY_REPO_PATH
from step_journal_contract import BeadId, Journal
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.io import JsonValue, json_object
from orchestrator.flows.elaboration_files import CRITERIA, DATA_MODEL, SPEC, task_context_path, tasks_path
from orchestrator.flows.repo_scoping import ELEMENTS_FILE, SPAN_FILE
from orchestrator.flows.spec_authoring import spec_context_path, spec_document_path, story_document_path

if TYPE_CHECKING:
    import beadgraph

REQUIRED: tuple[str, ...] = (
    "span",
    "elements",
    "spec",
    "data model",
    "criteria",
    "story document",
    "task context",
    "repository context",
    "tasks",
)
"""The producer Story's files the decomposer and the writer are handed."""


def _done_files(journal: Journal) -> dict[str, str]:
    """Read accepted file pointers without changing their original journal.

    Returns:
        The latest completed file artifact for each exact artifact name.

    """
    return {
        artifact["name"]: artifact["path"]
        for step in step_journal.steps_in_order(journal)
        if step["status"] == "done"
        for artifact in step["artifacts"]
        if artifact["kind"] == "file"
    }


def on_disk(work: Path, slug: str) -> dict[str, str]:
    """Name a Story's files in the folder they are written in.

    Args:
        work: The folder; an elaborated Story's is its Epic's work folder.
        slug: The Story's slug.

    Returns:
        Each required file (:data:`REQUIRED`) by its artifact name.

    """
    paths: dict[str, Path] = {
        "span": work / SPAN_FILE,
        "elements": work / ELEMENTS_FILE,
        "spec": spec_document_path(work, slug, SPEC),
        "data model": spec_document_path(work, slug, DATA_MODEL),
        "criteria": spec_document_path(work, slug, CRITERIA),
        "story document": story_document_path(work, slug),
        "task context": task_context_path(work, slug),
        "repository context": spec_context_path(work, slug),
        "tasks": tasks_path(work, slug),
    }
    return {name: str(path) for name, path in paths.items()}


def _journal_files(directory: Path, story: beadgraph.Bead, epic: beadgraph.Bead) -> dict[str, str]:
    """Read the producer Story's file pointers from the done steps of its Story and Epic journals.

    Returns:
        Each file artifact the journals' done steps recorded; empty when a journal does not exist.

    """
    story_path: Path = step_journal.journal_path(directory, BeadId(story.id))
    epic_path: Path = step_journal.journal_path(directory, BeadId(epic.id))
    files: dict[str, str] = {}
    if epic_path.is_file():
        journal: Journal = step_journal.read_journal(epic_path)
        files.update(_done_files(journal))
        for step in step_journal.steps_in_order(journal):
            matches: bool = any(
                artifact["name"] == "repository"
                and artifact["kind"] == "value"
                and isinstance(artifact["value"], dict)
                and artifact["value"].get("repoPath") == story.metadata.get(KEY_REPO_PATH)
                for artifact in step["artifacts"]
            )
            if step["status"] == "done" and matches:
                for descendant in step_journal.steps_in_order({**journal, "steps": [step]}):
                    if descendant["status"] == "done":
                        files.update({
                            artifact["name"]: artifact["path"]
                            for artifact in descendant["artifacts"]
                            if artifact["kind"] == "file"
                            and artifact["name"] in {"task context", "repository context", "tasks"}
                        })
    if story_path.is_file():
        files.update(_done_files(step_journal.read_journal(story_path)))
    return files


def _usable(path: str | None) -> bool:
    """Tell whether a recorded file pointer names a file that exists.

    Returns:
        True for an absolute path to an existing file.

    """
    return path is not None and Path(path).is_absolute() and Path(path).is_file()


def story_source(
    directory: Path,
    artifacts: Path,
    story: beadgraph.Bead,
    epic: beadgraph.Bead,
) -> dict[str, JsonValue] | str:
    """Resolve the producer Story's authoring files: from done journal records, else from its Epic's work folder.

    A file the Story's and Epic's journals record in a done step is taken from there; a file they
    do not record is taken from the Epic's work directory, where the elaboration writes it.

    Returns:
        The source identity and its file pointers; or one line saying what is missing, when a
        file is found nowhere or the contexts name another Story.

    """
    slug: str = story.metadata.get(KEY_ELAB_KEY, "").removeprefix("story:")
    if not slug:
        return f"producer Story {story.id} has no elaboration key"
    recorded: dict[str, str] = _journal_files(directory, story, epic)
    disk: dict[str, str] = on_disk(artifacts / epic.id, slug)
    files: dict[str, str] = {name: recorded[name] if _usable(recorded.get(name)) else disk[name] for name in REQUIRED}
    absent: list[str] = [name for name in REQUIRED if not _usable(files[name])]
    if absent:
        return f"producer Story {story.id} lacks its {', '.join(absent)} files"
    task_context: dict[str, JsonValue] = json_object(
        json.loads(Path(files["task context"]).read_text(encoding="utf-8")),
    )
    spec_context: dict[str, JsonValue] = json_object(
        json.loads(Path(files["repository context"]).read_text(encoding="utf-8")),
    )
    expected: dict[str, JsonValue] = {"slug": slug, "epic": epic.id, "repoPath": story.metadata.get(KEY_REPO_PATH)}
    if any(context.get(key) != value for context in (task_context, spec_context) for key, value in expected.items()):
        return f"producer Story {story.id} context identity does not match its files"
    return {
        "story": story.id,
        "epic": epic.id,
        "slug": slug,
        "repoPath": story.metadata[KEY_REPO_PATH],
        "files": {name: files[name] for name in REQUIRED},
    }


def writer_files(source: dict[str, JsonValue], tasks: Path) -> hierarchy.StoryFiles:
    """Name the files the Task writer reads for a Story, with a Tasks file that adds to its own.

    Args:
        source: What :func:`story_source` returned.
        tasks: The Tasks file.

    Returns:
        The writer's files.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    return hierarchy.StoryFiles(
        slug=check_type(source["slug"], str),
        repo=check_type(source["repoPath"], str),
        scope=hierarchy.SpanFiles(Path(files["span"]), Path(files["elements"])),
        story=Path(files["story document"]),
        specs=tuple(Path(files[name]) for name in ("spec", "data model", "criteria")),
        tasks=tasks,
    )
