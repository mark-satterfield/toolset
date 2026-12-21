"""The Story of an Epic in the system test repository, as steps of the Epic's journal.

Every Epic whose Stories have run their spec steps gets one Story in the system test repository
(the repository of the type ``tests``), whose Tasks write the Epic's functional tests and its
system integration tests there. The functional tests check the PRD's requirements end to end, one
item per requirement; the system integration tests check the interfaces and events between two of
the Epic's Stories, one item per dependency the Stories' repository contexts record between them.
A Task's build writes the tests and checks that they load and are collected, and never runs them:
they run after the Stories the Task names under ``runsAfterStories`` are deployed and pass their
deployment validation.

The context step writes the Story's files as a spec container writes them (the contracts
document, a data model that specifies none, the criteria document and the Story document), with a
span and an elements file of their own that place only the test items, and plans the Story bead
write; that write plans the Story's Tasks container under Tasks, as every other Story's does.

No Story is planned when the Epic has no requirement and no dependency between two of its Stories,
nor when the fleet holds no system test repository; the latter is a finding for the Epic.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import starmap
from pathlib import Path
from typing import TYPE_CHECKING, Final

import hierarchy
from matrixsync import RequirementRead, parse_requirements
from matrixtraverse import stack_type
from typeguard import check_type

from orchestrator.core import item_loop
from orchestrator.core.agents import strict_json
from orchestrator.core.findings import record_for_run
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.item_args import KEYS, ArgumentKeys
from orchestrator.core.journal_registry import script_step
from orchestrator.core.journal_steps import Completion, NewStep, StepGroup, StepRun, file_artifact, value_artifact
from orchestrator.flows.architecture_files import ARTIFACT_TRD
from orchestrator.flows.elaboration_files import (
    ARTIFACT_REPOSITORIES,
    ARTIFACT_TESTS_ELEMENTS,
    ARTIFACT_TESTS_SPAN,
    CONTEXT,
    CRITERIA,
    DATA_MODEL,
    REPOSITORY,
    SPEC,
    SPECS_CONTAINER,
    STORY_DOCUMENT,
    STORY_DOCUMENT_SCHEMA,
    STORY_WRITE,
    TESTS_CONTEXT,
    Repository,
    objects,
    repository,
    repository_inputs,
    write_contract,
)
from orchestrator.flows.elaboration_support import SPEC_AUTHORING_PHASE, enter_phase
from orchestrator.flows.repository_creation import existing_path, inventory
from orchestrator.flows.spec_authoring import (
    not_applicable_text,
    spec_context_path,
    spec_document_path,
    story_document_path,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from orchestrator.core.journal_steps import StepInputs
    from orchestrator.core.plan_contract import StepPlan

TESTS_TYPE: Final = "tests"
"""The repository type (the last token of its name) of the system test repository."""
TESTS_CONTEXT_SCHEMA: Final = "tests-context.schema.json"
TESTS_SPAN_FILE: Final = "tests-scoping.json"
TESTS_ELEMENTS_FILE: Final = "tests-elements.json"
FUNCTIONAL: Final = "functional"
INTEGRATION: Final = "system-integration"
_FRONT_MATTER: Final = ("---", "decisionIds: []", "usedAsBuilt: []", "---", "")
_TITLE_LIMIT: Final = 500
"""The most characters a Story title holds (``story-document.schema.json``)."""


@dataclass(frozen=True)
class _Story:
    """One Story of the Epic's span, with the spec documents its container recorded."""

    held: Repository
    contracts: Path
    criteria: Path
    context: Path

    @property
    def key(self) -> str:
        """The Story's elaboration key."""
        return f"story:{self.held.slug}"

    @property
    def name(self) -> str:
        """The name of the Story's repository."""
        return Path(self.held.path).name


def _story(held: StepInputs) -> _Story:
    """Read one Story of the span from what its spec container recorded.

    Returns:
        The Story.

    """
    return _Story(repository(held), held.file(SPEC), held.file(CRITERIA), held.file(CONTEXT))


def functional_items(requirements: Sequence[RequirementRead], stories: Sequence[_Story]) -> list[dict[str, JsonValue]]:
    """State one functional test item per requirement of the PRD.

    Returns:
        The items, each naming every Story of the Epic as a Story its tests may need deployed.

    """
    keys: list[JsonValue] = [story.key for story in stories]
    return [
        {
            "id": f"FT-{requirement.key}",
            "element": f"Functional tests of the requirement {requirement.name}",
            "kind": FUNCTIONAL,
            "stories": keys,
            "sources": [f"PRD requirement {requirement.name}"],
        }
        for requirement in requirements
    ]


def _dependencies(story: _Story, by_key: dict[str, _Story]) -> list[tuple[_Story, _Story, str]]:
    """Read the dependencies one Story's repository context records on another Story of the Epic.

    Returns:
        The Story, the Story that builds the far end, and one line naming the dependency.

    """
    return [
        (story, by_key[str(dependency["builtBy"])], f"{dependency['from']} {dependency['kind']} {dependency['to']}")
        for dependency in objects(strict_json(story.context).get("dependsOn"))
        if str(dependency.get("builtBy")) in by_key and by_key[str(dependency["builtBy"])] is not story
    ]


def integration_items(stories: Sequence[_Story]) -> list[dict[str, JsonValue]]:
    """State one system integration test item per dependency between two Stories of the Epic.

    Returns:
        The items, each naming the two Stories its tests need deployed and their contracts documents.

    """
    by_key: dict[str, _Story] = {story.held.story_key: story for story in stories}
    found: list[tuple[_Story, _Story, str]] = [
        dependency for story in stories for dependency in _dependencies(story, by_key)
    ]
    unique: dict[str, tuple[_Story, _Story, str]] = {line: (start, end, line) for start, end, line in found}
    return [
        {
            "id": f"SIT-{number}",
            "element": f"System integration tests of {line} between {start.name} and {end.name}",
            "kind": INTEGRATION,
            "stories": [start.key, end.key],
            "sources": [str(start.contracts), str(end.contracts)],
        }
        for number, (start, end, line) in enumerate(unique.values(), 1)
    ]


def tests_repository(rows: Sequence[JsonValue]) -> str | None:
    """Find the system test repository among the repositories present.

    Returns:
        Its clone's path; None when the fleet holds none in full.

    """
    # shortcut: the first system test repository present is taken; upgrade when the fleet holds more than one.
    found: list[str] = sorted(
        path
        for path in (
            existing_path(json_object(row)) for row in rows if stack_type(str(json_object(row)["name"])) == TESTS_TYPE
        )
        if path
    )
    return found[0] if found else None


def _contracts_text(
    title: str,
    requirements: Sequence[RequirementRead],
    stories: Sequence[_Story],
    items: Sequence[dict[str, JsonValue]],
) -> str:
    """Write the Story's contracts document: what each test item checks, with the text it traces to.

    The requirement text is copied in, so the build never reads the PRD.

    Returns:
        The document.

    """
    text: dict[str, str] = {
        f"FT-{requirement.key}": requirement.text.split("\n", 1)[-1].strip() for requirement in requirements
    }
    lines: list[str] = [
        *_FRONT_MATTER,
        f"# System tests of {title}",
        "",
        "A build writes these tests and checks that each loads and is collected; it never runs them.",
        "They run after the Stories a Task names under runsAfterStories are deployed and pass their",
        "deployment validation.",
        "",
        "## Stories under test",
        "",
        *(
            f"- `{story.key}`: {story.name}; contracts `{story.contracts}`; criteria `{story.criteria}`"
            for story in stories
        ),
    ]
    for item in items:
        lines.extend([
            "",
            f"## {item['id']}: {item['element']}",
            "",
            f"Stories: {', '.join(map(str, check_type(item['stories'], list[JsonValue])))}.",
        ])
        lines.extend([
            "",
            text.get(str(item["id"]))
            or f"Contracts: {', '.join(map(str, check_type(item['sources'], list[JsonValue])))}.",
        ])
    return "\n".join([*lines, ""])


def _criteria_text(name: str, items: Sequence[dict[str, JsonValue]]) -> str:
    """Write the Story's criteria document: one criterion per test item, and its Definition of Done.

    Returns:
        The document.

    """
    return "\n".join([
        *_FRONT_MATTER,
        f"# Acceptance criteria of {name}",
        "",
        "## Acceptance criteria",
        "",
        *(
            f"- **AC-{number}** ({item['id']}) Given the tests of {item['id']}, "
            f"when the test runner of {name} collects them, then each loads, is collected "
            f"and asserts what the contracts document states for {item['id']}."
            for number, item in enumerate(items, 1)
        ),
        "",
        "## Definition of Done",
        "",
        f"- **DOD-1** Every test the Story's Tasks write is collected by the test runner of {name} without error.",
        "- **DOD-2** The build runs none of the tests it writes.",
        "- **DOD-3** Every test names the item it checks (FT-<requirement> or SIT-<n>).",
        "",
    ])


def _span(
    path: str,
    slug: str,
    items: Sequence[dict[str, JsonValue]],
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """State the span and the elements files that place the test items in the system test repository.

    Returns:
        The span file's and the elements file's content, as ``hierarchy.story_builds`` reads them.

    """
    span: dict[str, JsonValue] = {
        "placements": [
            {
                "repoPath": path,
                "repoName": Path(path).name,
                "slug": slug,
                "frontend": False,
                "itemIds": [item["id"] for item in items],
                "rationale": "The system test repository holds the Epic's functional and system integration tests.",
            },
        ],
    }
    elements: dict[str, JsonValue] = {
        "items": [
            {"id": item["id"], "element": item["element"], "views": [], "evidence": item["sources"]} for item in items
        ],
    }
    return span, elements


def _write_files(
    run: StepRun,
    held: Repository,
    stories: Sequence[_Story],
    requirements: Sequence[RequirementRead],
    title: str,
) -> list[tuple[str, Path]]:
    """Write the Story's files in the Epic's work folder.

    Returns:
        Each file by the artifact name it is recorded under.

    """
    work: Path = run.context.work
    name: str = Path(held.path).name
    items: list[dict[str, JsonValue]] = [*functional_items(requirements, stories), *integration_items(stories)]
    span, elements = _span(held.path, held.slug, items)
    context: dict[str, JsonValue] = {
        "epic": str(run.bead),
        "repoPath": held.path,
        "slug": held.slug,
        "prd": str(_prd(run)),
        "items": list[JsonValue](items),
        "stories": [
            {
                "elabKey": story.key,
                "repoPath": story.held.path,
                "contracts": str(story.contracts),
                "criteria": str(story.criteria),
            }
            for story in stories
        ],
    }
    documents: dict[str, tuple[Path, str]] = {
        SPEC: (spec_document_path(work, held.slug, SPEC), _contracts_text(title, requirements, stories, items)),
        DATA_MODEL: (spec_document_path(work, held.slug, DATA_MODEL), not_applicable_text(DATA_MODEL, name, [], set())),
        CRITERIA: (spec_document_path(work, held.slug, CRITERIA), _criteria_text(name, items)),
    }
    for path, text in documents.values():
        path.write_text(text, encoding="utf-8")
    write_json(work / TESTS_SPAN_FILE, span)
    write_json(work / TESTS_ELEMENTS_FILE, elements)
    story: dict[str, JsonValue] = {
        "title": f"{name}: system tests of {title}"[:_TITLE_LIMIT],
        "description": (
            f"The functional and system integration tests of {title}, written in {name}; "
            f"specified in {documents[SPEC][0]}."
        ),
        "decisionIds": [],
    }
    return [
        (ARTIFACT_TESTS_SPAN, work / TESTS_SPAN_FILE),
        (ARTIFACT_TESTS_ELEMENTS, work / TESTS_ELEMENTS_FILE),
        (CONTEXT, write_contract(spec_context_path(work, held.slug), context, TESTS_CONTEXT_SCHEMA)),
        *((label, path) for label, (path, _) in documents.items()),
        (STORY_DOCUMENT, write_contract(story_document_path(work, held.slug), story, STORY_DOCUMENT_SCHEMA)),
    ]


def _prd(run: StepRun) -> Path:
    """Name the Epic's PRD file.

    Returns:
        Its path.

    """
    dispatch: ArgumentKeys = KEYS
    return Path(check_type(json_object(run.context.args[dispatch.KEY_PRD])[dispatch.PRD_PATH], str))


def _title(run: StepRun) -> str:
    """Read the PRD's title.

    Returns:
        The title, else the Epic's id.

    """
    dispatch: ArgumentKeys = KEYS
    return str(json_object(run.context.args[dispatch.KEY_PRD]).get(dispatch.PRD_TITLE) or run.bead)


@script_step(TESTS_CONTEXT)
def context(run: StepRun) -> Completion:
    """Write the Story of the Epic in the system test repository, and plan its Story bead write.

    Returns:
        The Story's repository, its files, the TRD handed on and the span's repositories with the
        system test repository added, with the Story bead write planned after this step; nothing
        when no Story is planned (the module's rule).

    """
    enter_phase(run.context, run.agents.emit, SPEC_AUTHORING_PHASE, TESTS_CONTEXT)
    stories: list[_Story] = [_story(held) for held in repository_inputs(run, SPECS_CONTAINER)]
    requirements: list[RequirementRead] = parse_requirements(_prd(run).read_text(encoding="utf-8"))
    if not requirements and not integration_items(stories):
        return Completion()
    path: str | None = tests_repository(objects(inventory(run.tools)["repos"]))
    if path is None:
        item_loop.wait(
            record_for_run(
                run,
                str(run.bead),
                kind="span-problem",
                detail=f"no system test repository (type {TESTS_TYPE!r}) is present, "
                "so the Epic has no system test Story",
                evidence=(str(_prd(run)),),
            ),
        )
        return Completion()
    slug: str = check_type(hierarchy.repo_slugs([path]), dict[str, str])[path]
    held: Repository = Repository(path, slug, f"S{len(stories) + 1}", frontend=False)
    written: list[tuple[str, Path]] = _write_files(run, held, stories, requirements, _title(run))
    repositories: list[JsonValue] = [*check_type(run.inputs.value(ARTIFACT_REPOSITORIES), list[JsonValue]), path]
    name: str = Path(path).name
    story_write: StepPlan = {
        "description": f"Write the Story bead of {name}",
        "purpose": "The Epic has one Story for its system tests",
        "script": STORY_WRITE,
        "inputs": [run.step["id"]],
    }
    return Completion(
        artifacts=(
            value_artifact(REPOSITORY, held.facts()),
            *starmap(file_artifact, written),
            file_artifact(ARTIFACT_TRD, run.inputs.file(ARTIFACT_TRD)),
            value_artifact(ARTIFACT_REPOSITORIES, repositories),
        ),
        add=(StepGroup((NewStep(story_write),)),),
    )
