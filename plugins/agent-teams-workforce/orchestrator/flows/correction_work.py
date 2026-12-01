"""The Tasks stage of ``correction.apply``: write a correction's new Tasks, their blockers and scores.

Each attempt's work has a folder of its own. The new Tasks are created together, so an attempt
that stops wrote all of them or none. Whatever is left (blockers, the Story's Tasks file, scores)
is finished by the next apply of the record, in the same attempt or a later one. A Task is
selected for building only when it is scored, so its score is written last.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
import beadwrite
import buildowner
import hierarchy
import scoring
from bead_metadata import KEY_ELAB_KEY, KEY_WSJF
from step_journal_contract import BEAD_TYPE_STORY, BEAD_TYPE_TASK, BeadId
from typeguard import check_type

from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object, write_json
from orchestrator.core.journal_changes import create_child_journal
from orchestrator.core.journal_steps import StepRun, file_artifact, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import ownership_lock
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_new_story import final_files, new_files, story_key
from orchestrator.flows.correction_resolve import JOURNALS
from orchestrator.flows.correction_rows import add_rows, file_keys, taken_keys
from orchestrator.flows.correction_state import APPLY, read_facts, runs_folder, starts_writing
from orchestrator.flows.correction_story import ARTIFACTS, takes_work
from orchestrator.flows.correction_tasks import WORK, Missing, Prepared
from orchestrator.flows.correction_writes import EDGES, WRITTEN, digest, prepare, read_writes, write_all
from orchestrator.flows.elaboration_files import (
    CRITERIA,
    DATA_MODEL,
    SPEC,
    STORY_DOCUMENT,
    TASK_KEY,
    TASKS_FILE,
    control_repository,
    project_root,
)
from orchestrator.flows.story_files import story_source, writer_files

if TYPE_CHECKING:
    from orchestrator.core.corrections import Facts
    from orchestrator.core.io import JsonValue
    from orchestrator.flows.correction_text import Place
    from orchestrator.flows.correction_writes import Copies

SUFFIX: Final = "-tasks"
"""What the folder of an attempt's Tasks adds to the name of the attempt's own."""
PREPARED: Final = "prepared.json"
FINISHED: Final = "finished.json"
HANDED: Final = (SPEC, DATA_MODEL, CRITERIA, STORY_DOCUMENT, TASKS_FILE)
"""The Story's files that a new Task's journal holds."""


def _read(folder: Path) -> Prepared:
    return check_type(strict_json(folder / PREPARED), Prepared)


def _files(work: Prepared) -> hierarchy.StoryFiles:
    return writer_files(work["missing"]["source"], Path(work["tasks"]))


def _planned(run: StepRun, work: Prepared) -> list[hierarchy.Task]:
    tasks: list[hierarchy.Task] = run.tools.portfolio(APPLY, beadwrite.plan_tasks, _files(work), project_root())
    return [task for task in tasks if task.key in work["keys"]]


def _story(facts: Facts, work: Prepared) -> str:
    """Find the bead of the Story that the new Tasks go in.

    Returns:
        Its id; empty while a new Story has none.

    """
    source: dict[str, JsonValue] = work["missing"]["source"]
    found: list[str] = [
        bead.id
        for bead in facts.graph.beads.values()
        if bead.parent == source["epic"] and bead.metadata.get(KEY_ELAB_KEY) == story_key(source)
    ]
    return str(source["story"]) or next(iter(found), "")


def _written(facts: Facts, work: Prepared, planned: list[hierarchy.Task]) -> dict[str, str]:
    """Find the beads of the new Tasks.

    Returns:
        Each Task key that has a bead in the Story, with the bead's id.

    """
    story: str = _story(facts, work)
    if not story:
        return {}
    held: dict[str | None, str] = {
        bead.metadata.get(KEY_ELAB_KEY): bead.id for bead in facts.graph.beads.values() if bead.parent == story
    }
    return {task.key: held[task.elab_key] for task in planned if task.elab_key and task.elab_key in held}


def _refuse_stale(run: StepRun, facts: Facts, work: Prepared, planned: list[hierarchy.Task]) -> None:
    """Check that the Story can still take the new Tasks, as they were prepared.

    Raises:
        StepError: Its deployment has started or it has no open Task, its release Task has
            started, another Task took a new Task's key, or another Epic came to own an entry
            that a new Task builds.

    """
    source: dict[str, JsonValue] = work["missing"]["source"]
    story: str = str(source["story"])
    takes: bool = takes_work(facts, story, runs_folder(run)) if story else source["epic"] in facts.graph.beads
    problems: list[str] = [] if takes else [f"{story or source['epic']} can take no new Task"]
    release: str | None = work["missing"]["releaseTask"]
    if release and (release not in facts.graph.beads or beadwrite.task_started(facts.graph.beads[release])):
        problems.append(f"the release Task {release} has started")
    own: set[str | None] = {task.elab_key for task in planned}
    taken: set[str] = {key for name, key in taken_keys(facts, story).items() if name not in own}
    if story:
        taken |= file_keys(Path(check_type(source["files"], dict[str, str])[TASKS_FILE]))
    problems.extend(f"the Task key {key} is taken" for key in work["keys"] if key in taken)
    claimed: set[str] = {entry for task in planned for entry in (*task.builds_entries, *task.adds_to_entries)}
    items = run.tools.portfolio_read(APPLY, hierarchy.story_builds, _files(work).scope)
    cited = [item for item in items.values() if item.get("matrixId") in claimed]
    problems.extend(buildowner.ownership_drift(cited, facts.builders, str(source["epic"])))
    if problems:
        raise StepError(APPLY, OTHER_CAUSE, tuple(problems))


def hold(run: StepRun, folder: Path, copies: Copies) -> None:
    """Keep an attempt's prepared work, and back up the Tasks file it changes, before any write.

    Args:
        run: The running step.
        folder: The folder of the attempt's Tasks.
        copies: The copies.

    Raises:
        StepError: Nothing is prepared, or the Story or its Tasks file changed since it was.

    """
    if (folder / PREPARED).is_file():
        return
    for earlier in _unfinished(folder.parent):
        if not _created(run, earlier):
            write_json(earlier / FINISHED, {"finished": False})
    stated: JsonValue = latest(run, WORK)
    if not isinstance(stated, str):
        raise StepError(APPLY, OTHER_CAUSE, ("no Task is prepared for the missing work",))
    work: Prepared = check_type(strict_json(Path(stated)), Prepared)
    _refuse_stale(run, read_facts(run.tools, APPLY), work, _planned(run, work))
    source: dict[str, JsonValue] = work["missing"]["source"]
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    text: str = Path(work["tasks"]).read_bytes().decode("utf-8")
    contents: dict[str, str] = {files[TASKS_FILE]: text}
    before: dict[str, str | None] = {files[TASKS_FILE]: work["before"]}
    if not source["story"]:
        contents = new_files(run, source, text)
        before = {target: digest(held) for target, held in copies.read(list(contents)).items()}
        source = {**source, "files": json_object(dict(final_files(run, source)))}
    places: dict[str, Place] = {
        target: {
            "place": target,
            "paths": [target],
            "original": target,
            "before": before[target],
            "mustChange": True,
        }
        for target in contents
    }
    prepare(folder, contents, places, copies)
    kept: Path = folder / "tasks.json"
    kept.write_bytes(text.encode("utf-8"))
    missing: Missing = {**work["missing"], "source": source}
    write_json(folder / PREPARED, json_object({**work, "missing": json_object(dict(missing)), "tasks": str(kept)}))


def _create(run: StepRun, work: Prepared, planned: list[hierarchy.Task]) -> dict[str, str]:
    """Create the new Tasks together, unless they exist.

    Returns:
        Each Task key with its bead's id.

    """
    with ownership_lock(f"{APPLY} {run.bead} {run.step['id']}"):
        facts: Facts = read_facts(run.tools, APPLY)
        found: dict[str, str] = _written(facts, work, planned)
        if len(found) == len(planned):
            return found
        _refuse_stale(run, facts, work, planned)
        writer: beadgraph.Writer = beadgraph.Writer(control_repository())
        run.tools.portfolio(
            APPLY,
            beadwrite.write_story_tasks,
            writer,
            str(work["missing"]["source"]["epic"]),
            _files(work),
            root=project_root(),
            keys=[task.key for task in planned],
            append_only=True,
        )
    return _written(read_facts(run.tools, APPLY), work, planned)


def _journals(run: StepRun, work: Prepared, planned: list[hierarchy.Task], ids: dict[str, str]) -> None:
    """Create each new Task's journal, and a new Story's, with the Story's files."""
    source: dict[str, JsonValue] = work["missing"]["source"]
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    if not source["story"]:
        create_child_journal(
            runs_folder(run) / JOURNALS,
            BeadId(_story(read_facts(run.tools, APPLY), work)),
            BEAD_TYPE_STORY,
            [
                {
                    "description": f"Write the Story bead of {Path(str(source['repoPath'])).name}",
                    "purpose": "The missing work has a Story of its own",
                    "script": APPLY,
                },
            ],
            [file_artifact(name, Path(path)) for name, path in files.items()],
        )
    handed = [file_artifact(name, Path(files[name])) for name in HANDED]
    for task in planned:
        create_child_journal(
            runs_folder(run) / JOURNALS,
            BeadId(ids[task.key]),
            BEAD_TYPE_TASK,
            [
                {
                    "description": f"Write the Task bead {task.key}: {task.title}",
                    "purpose": "The missing work has this Task as a bead",
                    "script": APPLY,
                },
            ],
            [*handed, value_artifact(TASK_KEY, task.key)],
        )


def _blockers(
    run: StepRun,
    folder: Path,
    work: Prepared,
    planned: list[hierarchy.Task],
    ids: dict[str, str],
) -> list[dict[str, str]]:
    """Write the new Tasks' blockers, and make the release Task follow the new Tasks.

    What is written is saved first, so that the result of a stopped write names it too.

    Returns:
        Every dependency the work wrote.

    """
    story: str = _story(read_facts(run.tools, APPLY), work)
    lacking: dict[str, list[str]] = run.tools.portfolio(
        APPLY,
        beadwrite.new_task_blockers,
        control_repository(),
        story,
        _files(work),
        root=project_root(),
        keys=list(ids),
    )
    facts: Facts = read_facts(run.tools, APPLY)
    needed: dict[str, list[str]] = {ids[task.key]: work["missing"]["code"] for task in planned if task.releases_package}
    release: str | None = work["missing"]["releaseTask"]
    if release:
        needed[release] = list(ids.values())
    for task, names in needed.items():
        absent: list[str] = [name for name in names if name not in facts.graph.beads[task].blockers]
        lacking[task] = list(dict.fromkeys([*lacking.get(task, []), *absent]))
    added: dict[str, list[str]] = {task: names for task, names in lacking.items() if names}
    saved: Path = folder / EDGES
    held: list[dict[str, str]] = (
        check_type(strict_json(saved)["edges"], list[dict[str, str]]) if saved.is_file() else []
    )
    rows: list[dict[str, str]] = [
        *(row for row in held if row["producer"] in facts.graph.beads[row["consumer"]].blockers),
        *({"consumer": task, "producer": name} for task, names in added.items() for name in names),
    ]
    write_json(saved, json_object({"edges": rows}))
    if added:
        writer: beadgraph.Writer = beadgraph.Writer(control_repository())
        run.tools.portfolio(APPLY, writer.write_blocks, added)
    return rows


def _score(run: StepRun, tasks: set[str]) -> None:
    """Score exactly the new Tasks.

    Raises:
        StepError: One could not be scored, so no build would ever select it.

    """
    graph: beadgraph.Graph = read_facts(run.tools, APPLY).graph
    writer: beadgraph.Writer = beadgraph.Writer(control_repository())
    scored = run.tools.portfolio(APPLY, scoring.score_tasks, graph, writer, tasks)
    if scored["unscored"]:
        raise StepError(APPLY, OTHER_CAUSE, tuple(f"{row['id']}: {row['reason']}" for row in scored["unscored"]))


def _write(run: StepRun, folder: Path, copies: Copies) -> dict[str, list[str]]:
    """Write one attempt's Tasks, or whatever of them is left to write.

    A new Story's files come before its bead, which records their hashes. An open Story's Tasks
    file takes the new Tasks' rows only once the new Tasks exist.

    Returns:
        Each new Task, and the release Task, with the blockers the work gave it.

    """
    work: Prepared = _read(folder)
    source: dict[str, JsonValue] = work["missing"]["source"]
    if not source["story"] and not (folder / WRITTEN).is_file():
        starts_writing(run)
        write_all(folder, read_writes(folder) or [], copies)
    planned: list[hierarchy.Task] = _planned(run, work)
    starts_writing(run)
    ids: dict[str, str] = _create(run, work, planned)
    _journals(run, work, planned, ids)
    rows: list[dict[str, str]] = _blockers(run, folder, work, planned, ids)
    if source["story"]:
        target: str = check_type(source["files"], dict[str, str])[TASKS_FILE]
        add_rows(folder, Path(target), Path(work["tasks"]), work["keys"], copies)
    _score(run, set(ids.values()))
    write_json(folder / FINISHED, {"finished": True})
    made: dict[str, list[str]] = {task: [] for task in ids.values()}
    for row in rows:
        made.setdefault(row["consumer"], []).append(row["producer"])
    return made


def write_work(run: StepRun, applied: Path, current: Path, copies: Copies) -> dict[str, list[str]]:
    """Write the attempt's Tasks, and finish those an earlier attempt created.

    Args:
        run: The running step.
        applied: The folder of every attempt's writes.
        current: The folder of this attempt's Tasks; it need not exist.
        copies: The copies.

    Returns:
        Each Task this wrote or finished, and each release Task, with the blockers the work gave it.

    """
    made: dict[str, list[str]] = {}
    for folder in _unfinished(applied):
        if folder == current or _created(run, folder):
            made.update(_write(run, folder, copies))
    return made


def _unfinished(applied: Path) -> list[Path]:
    """List the attempts' folders whose work is prepared and neither finished nor given up.

    Returns:
        The folders, in order.

    """
    return [
        folder
        for folder in sorted(applied.glob(f"*{SUFFIX}"))
        if (folder / PREPARED).is_file() and not (folder / FINISHED).is_file()
    ]


def _created(run: StepRun, folder: Path) -> bool:
    """Tell whether an earlier attempt created its Tasks; one that did not has nothing to finish.

    Returns:
        True when it did.

    """
    work: Prepared = _read(folder)
    if not work["missing"]["source"]["story"] and not (folder / WRITTEN).is_file():
        return False
    return bool(_written(read_facts(run.tools, APPLY), work, _planned(run, work)))


def unwritten_work(after: Facts, made: dict[str, list[str]], tasks: list[str]) -> list[str]:
    """Read back the Tasks that were written.

    Args:
        after: What is there now.
        made: What :func:`write_work` returned.
        tasks: The new Tasks of every attempt.

    Returns:
        Each Task that is missing, lacks a blocker, or is new and has no score.

    """
    beads: dict[str, beadgraph.Bead] = after.graph.beads
    return [
        f"{task} is missing, unscored or lacks a blocker"
        for task, names in made.items()
        if task not in beads
        or not set(names) <= set(beads[task].blockers)
        or (task in tasks and not beads[task].metadata.get(KEY_WSJF))
    ]


def unwritten_stories(run: StepRun, after: Facts, stories: list[str]) -> list[str]:
    """Read back the new Stories, with the files that later work on them starts from.

    Args:
        run: The apply step.
        after: What is there now.
        stories: The new Stories of every attempt.

    Returns:
        What each Story lacks.

    """
    runs: Path = runs_folder(run)
    beads: dict[str, beadgraph.Bead] = after.graph.beads
    found: list[dict[str, JsonValue] | str] = [
        story_source(runs / JOURNALS, runs / ARTIFACTS, beads[story], beads[str(run.bead)]) for story in stories
    ]
    return [problem for problem in found if isinstance(problem, str)]
