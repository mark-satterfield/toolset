"""``correction.specification``: prepare the exact specification text a correction needs.

For missing work, the author adds its text to the documents of the open Story that takes it. For a
wrong text, its owner gets every live copy: the working and filed documents, the revisions
open Tasks name, and each quote in an open Task or its Story. No document or bead is changed
here, and a requirements document is never a place.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from bead_metadata import KEY_REPO_PATH
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.correction_owner import Owners
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_copies import places_of, wrong_text
from orchestrator.flows.correction_design import read_decision
from orchestrator.flows.correction_new_story import prepare_story
from orchestrator.flows.correction_replaced import REPLACED, replaced_texts
from orchestrator.flows.correction_resolve import SCOPE, Plan, finished_code
from orchestrator.flows.correction_review import first_text, planned_documents, planned_facts, text_name
from orchestrator.flows.correction_state import (
    DECISION,
    PROBLEM,
    SPECIFICATION,
    problem_file,
    read_facts,
    record_file,
    runs_folder,
    work_folder,
)
from orchestrator.flows.correction_story import (
    SPECIFICATIONS,
    STORY,
    StoryChoice,
    needed_entries,
    open_stories,
    work_repository,
)
from orchestrator.flows.correction_text import (
    CRITERIA_SUFFIX,
    DATA_MODEL_SUFFIX,
    Draft,
    documents,
    save_places,
)
from orchestrator.flows.elaboration_files import AUTHOR_CONTRACTS, AUTHOR_DATA_MODEL

if TYPE_CHECKING:
    import beadgraph

    from orchestrator.core.corrections import Correction, Facts, WrongSpecNeed
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_registry import Registry
    from orchestrator.flows.correction_matrix import Element


def _added(run: StepRun) -> list[Element]:
    decided: JsonValue = latest(run, DECISION)
    return read_decision(strict_json(Path(decided)))["addedElements"] if isinstance(decided, str) else []


def _code(run: StepRun, record: Correction, facts: Facts) -> list[beadgraph.Bead]:
    """Read the finished code that only needs its release.

    Returns:
        Its Tasks that beads holds. Only a Story that holds all of it can release it.

    Raises:
        StepError: There is such code, and beads holds none of its Tasks.

    """
    named: list[str] = finished_code(record, check_type(dict(run.params()), Plan), facts)
    held: list[beadgraph.Bead] = [facts.graph.beads[task] for task in named if task in facts.graph.beads]
    if named and not held:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"beads holds none of {', '.join(named)}",))
    return held


def choose_story(run: StepRun, record: Correction, facts: Facts) -> StoryChoice:
    """Choose where a record's missing work goes.

    Args:
        run: The running step.
        record: The record.
        facts: The tracker and the matrix.

    Returns:
        The choice.

    Raises:
        StepError: Nothing names the work's repository, or finished code is in several.

    """
    added: list[Element] = _added(run)
    code: list[beadgraph.Bead] = _code(run, record, facts)
    scope: dict[str, JsonValue] = strict_json(Path(check_type(run.params()["scope"], str)))
    future: Facts = planned_facts(run, facts)
    entries: list[str] = needed_entries(record, added, future)
    built_in: set[str] = {Path(task.metadata.get(KEY_REPO_PATH, "")).name for task in code} - {""}
    if len(built_in) > 1:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"one release cannot hold code of {sorted(built_in)}",))
    stated: str | None = next(iter(built_in), check_type(scope["repository"], str | None))
    repository: str | None = run.tools.portfolio(SPECIFICATION, work_repository, stated, entries, added, future)
    if repository is None:
        message: str = f"nothing names the repository that builds what {record['id']} needs"
        raise StepError(SPECIFICATION, OTHER_CAUSE, (message,))
    epic: str = str(run.bead)
    homes: set[JsonValue] = {task.parent for task in code}
    sources: list[dict[str, JsonValue]] = run.tools.portfolio(
        SPECIFICATION,
        open_stories,
        facts,
        epic,
        repository,
        entries,
        runs_folder(run),
    )
    return {
        "epic": epic,
        "repository": repository,
        "entries": entries,
        "source": next((source for source in sources if not code or homes == {source["story"]}), None),
    }


def additions(owners: Owners, source: dict[str, JsonValue], runs: Path) -> list[Draft]:
    """List the places that missing text is added to.

    Args:
        owners: The tracker, the matrix and the roots.
        source: The files of the Story that takes the work.
        runs: The folder that holds the step journals' folder.

    Returns:
        Every live copy of the Story's three specification documents. The criteria must change.

    """
    files: dict[str, str] = check_type(source["files"], dict[str, str])
    copies: list[Path] = [
        copy
        for name in SPECIFICATIONS
        for copy in (owners.copies(Path(files[name]), runs) or [Path(files[name]).resolve()])
    ]
    drafts: list[Draft] = documents(list(dict.fromkeys(copies)), None, frozenset())
    return [replace(draft, must_change=draft.place.endswith(CRITERIA_SUFFIX)) for draft in drafts]


def _missing_text(run: StepRun, record: Correction) -> Completion:
    """Choose the Story of missing work, and start adding its text.

    Returns:
        The choice, with the step of the author of the contracts and the criteria. A new Story's
        files are prepared first.

    """
    facts: Facts = read_facts(run.tools, SPECIFICATION)
    choice: StoryChoice = choose_story(run, record, facts)
    drafts: list[Draft]
    if choice["source"] is None:
        choice, drafts = prepare_story(run, choice, _added(run), facts)
    else:
        drafts = additions(Owners(facts), choice["source"], runs_folder(run))
    source: dict[str, JsonValue] = json_object(choice["source"])
    places: Path = save_places(work_folder(run) / "specification", drafts)
    held: dict[str, JsonValue] = {name: latest(run, name) for name in (SCOPE, DECISION, text_name("design"))}
    files: dict[str, str] = {PROBLEM: str(problem_file(run, record))}
    files.update({name: check_type(path, str) for name, path in held.items() if path is not None})
    files.update(planned_documents(run, facts))
    files["repository context"] = check_type(source["files"], dict[str, str])["repository context"]
    return Completion(
        artifacts=(value_artifact(STORY, json_object(dict(choice))),),
        add=(StepGroup((first_text("specification", AUTHOR_CONTRACTS, places, None, files),)),),
    )


def specification(run: StepRun) -> Completion:
    """Save the places of a correction's specification text, and start its author.

    Returns:
        The step of the agent that owns the document; nothing when a wrong design text is in no
        specification. For missing work, see ``_missing_text``; when the design does not need it,
        only the texts that ask for it.

    """
    record: Correction = corrections.read(record_file(run))
    stated: tuple[Path, str] | None = wrong_text(record)
    if stated is None:
        replaced: list[WrongSpecNeed] = replaced_texts(run, record)
        if replaced:
            return Completion(artifacts=(value_artifact(REPLACED, [json_object(dict(need)) for need in replaced]),))
        return _missing_text(run, record)
    owners: Owners = Owners(read_facts(run.tools, SPECIFICATION))
    drafts: list[Draft] = places_of(owners, record, runs_folder(run), str(run.bead))
    if not drafts:
        return Completion()
    places: Path = save_places(work_folder(run) / "specification", drafts)
    decided: dict[str, JsonValue] = {name: latest(run, name) for name in (DECISION, text_name("design"))}
    files: dict[str, str] = {PROBLEM: str(problem_file(run, record))}
    files.update({name: check_type(path, str) for name, path in decided.items() if path is not None})
    agent: str = AUTHOR_DATA_MODEL if stated[0].name.endswith(DATA_MODEL_SUFFIX) else AUTHOR_CONTRACTS
    return Completion(add=(StepGroup((first_text("specification", agent, places, stated[1], files),)),))


def attach(registry: Registry) -> None:
    """Register the specification's step.

    Args:
        registry: The correction flow's registry.

    """
    registry.script_step(SPECIFICATION)(specification)
