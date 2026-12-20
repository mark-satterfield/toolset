"""A Task bead's text and metadata from its plan entry: the contract block, the description, the metadata."""

from __future__ import annotations

from pathlib import Path
from typing import Final

import portfolio_path  # ruff: ignore[unused-import] - Puts the plugin's contract modules on the path first.

# isort: split
import contracts
from beadgraph import (
    fingerprints,
)
from contracts import JsonObject, JsonValue, json_object
from hierarchy import (
    SIZE_KEYS,
    Task,
)
from typeguard import CollectionCheckStrategy, check_type, typechecked

# isort: split
from bead_metadata import (
    CDS_DESIGN_SOURCE_BUNDLE,
    CDS_DESIGN_SOURCE_CDS,
    CDS_DESIGN_SOURCE_NONE,
    KEY_ACCEPTANCE_CRITERIA,
    KEY_ADDS_TO_ENTRIES,
    KEY_BUILD_PREREQUISITES,
    KEY_BUILDS_ENTRIES,
    KEY_CDS_ARTIFACT,
    KEY_CDS_BUILD_SPECS,
    KEY_CDS_BUNDLE_PATH,
    KEY_CDS_DESIGN_SOURCE,
    KEY_DECISION_IDS,
    KEY_DEFINITION_OF_DONE,
    KEY_ELAB_KEY,
    KEY_MATRIX_ELEMENTS,
    KEY_RELEASES_PACKAGE,
    KEY_REMEDIATES_REPOSITORY,
    KEY_REPO_PATH,
    KEY_REQUIREMENT_IDS,
    KEY_RUNS_AFTER_STORIES,
    KEY_SPEC_PATH,
    KEY_SPEC_PATHS,
    KEY_SPEC_SECTIONS,
    KEY_SURFACES,
    KEY_TEST_STRATEGY,
    UNKNOWN,
)

# isort: split
from beadwrite.common import ARGUMENT_ERROR, json_text


def _strategy_line(strategy: JsonObject | None) -> str:
    """Return a Task's test strategy as one contract line.

    Args:
        strategy: The strategy the spec states, or None.

    Returns:
        The line.

    """
    if not strategy:
        return "unknown (the spec states none)"
    env: list[str] = [
        str(x).strip()
        for x in check_type(
            strategy.get("envMatrix") or [],
            list[JsonValue],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        )
        if str(x).strip()
    ]
    source: str = f" (from {strategy['source']})" if strategy.get("source") else ""
    return (
        f"pyramid={strategy.get('pyramid') or 'n/a'}; "
        f"coverageThreshold={strategy.get('coverageThreshold') or 'n/a'}; "
        f"envMatrix={', '.join(env) or 'n/a'}{source}"
    )


#: What each design source of a web-ui Task means for the build, as the contract states it.
DESIGN_SOURCE_TEXT: Final[dict[str, str]] = {
    CDS_DESIGN_SOURCE_BUNDLE: "built from the cds bundle the owner supplied, and audited against it",
    CDS_DESIGN_SOURCE_CDS: "designed with the CDS design system (cds-ui-implementer and the project's "
    "design system config), and audited against the live design system",
    CDS_DESIGN_SOURCE_NONE: "changes no design (copy, or data wired into an existing element); built "
    "like any other code change, with no cds design step or audit",
}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def contract_block(task: Task, root: Path | None) -> str:
    """Return the build contract appended to a Task's description.

    Args:
        task: The Task.
        root: The project root its spec paths are relative to.

    Returns:
        The Markdown block.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(task, Task)) or not (isinstance(root, Path) or root is None):
        raise TypeError(ARGUMENT_ERROR)

    def listed(items: list[str]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- (none)"

    if task.surfaces is None:
        surfaces: str = "unknown (none declared)"
    else:
        surfaces = ", ".join(task.surfaces) or "(declared none — internal-only)"
    spec: str = task.spec_paths[0] if task.spec_paths else "MISSING — no spec reference could be recorded for this Task"
    lines: list[str] = [
        "## Spec contract",
        f"Paths are relative to the project root{f' ({root})' if root else ''}.",
        f"Spec: {spec}",
    ]
    if len(task.spec_paths) > 1:
        lines.append(f"Spec documents:\n{listed(task.spec_paths)}")
    lines += [
        f"Spec sections:\n{listed(task.spec_sections)}",
        f"Requirement ids: {', '.join(task.requirement_ids) or '(none)'}",
        f"Matrix ids (stack, entries built, shared capabilities used):\n{listed(task.matrix_elements)}",
    ]
    if task.adds_to_entries:
        lines.append(
            "Adds to (another Epic's Task builds the entry; build only this Epic's addition, "
            f"after {', '.join(task.owner_blockers)}):\n{listed(task.adds_to_entries)}",
        )
    if task.events:
        lines.append(f"Events built (each with its publisher):\n{listed(task.events)}")
    lines += [
        f"Surfaces: {surfaces}",
        f"Test strategy: {_strategy_line(task.test_strategy)}",
        f"Definition of Done:\n{listed(task.definition_of_done)}",
    ]
    if task.cds_design_source:
        lines.append(
            f"Design source: {task.cds_design_source} — " + DESIGN_SOURCE_TEXT.get(task.cds_design_source, ""),
        )
    if len(task.cds_artifacts) == 1:
        art: dict[str, str] = task.cds_artifacts[0]
        lines.append(f"cds artifact: {art['kind']} {art['slug']}")
    if task.cds_bundle_path or task.cds_build_specs:
        lines += [
            f"cds bundle: {task.cds_bundle_path or '(none resolved)'}",
            f"cds build specs:\n{listed(task.cds_build_specs)}",
        ]
    return "\n".join(lines)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def task_text(task: Task, root: Path | None) -> str:
    """Return a Task's full description: its repository, its prose, then its build contract.

    Args:
        task: The Task.
        root: The project root.

    Returns:
        The description.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(task, Task)) or not (isinstance(root, Path) or root is None):
        raise TypeError(ARGUMENT_ERROR)
    repository: str = f"Repository: {task.repo_path} — work only in this repository."
    return "\n\n".join(x for x in (repository, task.description, contract_block(task, root)) if x)


def _lane_metadata(task: Task) -> dict[str, str]:
    """Return the metadata that sends a Task's build down its own lane, for the keys it carries.

    Returns:
        The package it releases, the repository it remediates and the Stories its tests run after.

    """
    stated: dict[str, str | None] = {
        KEY_RELEASES_PACKAGE: task.releases_package,
        KEY_REMEDIATES_REPOSITORY: task.remediates_repository,
        KEY_RUNS_AFTER_STORIES: json_text(task.runs_after_stories) if task.runs_after_stories else None,
    }
    return {key: value for key, value in stated.items() if value}


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def task_metadata(task: Task) -> dict[str, str]:
    """Return every metadata key a Task is written with.

    Args:
        task: The Task, with its elaboration key.

    Returns:
        The metadata.

    Raises:
        TypeError: An argument violates the declared input contract.

    """
    if not (isinstance(task, Task)):
        raise TypeError(ARGUMENT_ERROR)
    m: dict[str, str] = {KEY_ELAB_KEY: task.elab_key or "", KEY_REPO_PATH: task.repo_path}
    if task.sizes:
        m.update({k: task.sizes[k] for k in SIZE_KEYS})
    if task.decision_ids:
        m[KEY_DECISION_IDS] = json_text(list(dict.fromkeys(task.decision_ids)))
    m[KEY_SPEC_SECTIONS] = json_text(task.spec_sections)
    m[KEY_ACCEPTANCE_CRITERIA] = json_text(task.acceptance)
    m[KEY_DEFINITION_OF_DONE] = json_text(task.definition_of_done)
    m[KEY_REQUIREMENT_IDS] = json_text(task.requirement_ids)
    m[KEY_MATRIX_ELEMENTS] = json_text(task.matrix_elements)
    m[KEY_BUILDS_ENTRIES] = json_text(task.builds_entries)
    m[KEY_ADDS_TO_ENTRIES] = json_text(task.adds_to_entries)
    m[KEY_BUILD_PREREQUISITES] = json_text(task.build_prerequisites)
    m.update(_lane_metadata(task))
    m[KEY_SURFACES] = json_text(task.surfaces) if task.surfaces is not None else UNKNOWN
    m[KEY_TEST_STRATEGY] = json_text(task.test_strategy) if task.test_strategy else UNKNOWN
    if task.cds_design_source:
        m[KEY_CDS_DESIGN_SOURCE] = task.cds_design_source
    if len(task.cds_artifacts) == 1:
        m[KEY_CDS_ARTIFACT] = json_text(task.cds_artifacts[0])
    if task.cds_bundle_path:
        m[KEY_CDS_BUNDLE_PATH] = task.cds_bundle_path
    if task.cds_build_specs:
        m[KEY_CDS_BUILD_SPECS] = json_text(task.cds_build_specs)
    if task.spec_paths:
        m[KEY_SPEC_PATH] = task.spec_paths[0]
        m[KEY_SPEC_PATHS] = json_text(task.spec_paths)
    return m


def judged_hash(title: str, text: str, priority: JsonValue) -> str:
    """Return the judging fingerprint of a Task carrying this content.

    Args:
        title: Its title.
        text: Its description.
        priority: Its priority as `bd` reports it.

    Returns:
        The fingerprint.

    """
    record: dict[str, contracts.JsonValue] = json_object({
        "id": "task",
        "title": title,
        "description": text,
        "issue_type": "task",
        "priority": priority,
    })
    return fingerprints([record]).get("task", "")
