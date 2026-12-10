"""The spec pack of one repository's Story: what its spec sessions read instead of the vault.

The repository context step writes it (``spec-pack.schema.json``) beside the repository context.
It holds the entries the Story builds with their approved marks, the constraints and shared
capabilities that bind the entries, the requirements of the Epic's TRD that bind them, and the
contract files the repository holds today. The headings the Story's scopes name are listed in the
repository context, not here: a spec session reads the text of the ones its work turns on with
``atw-matrix heading``, from the vault's last commit (the approved architecture promotion
committed). A spec session reads the pack, not the vault and not the matrix.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from matrix_contract import KIND_CONSTRAINT, REL_APPLIES_TO
from matrixheadings import document_body
from matrixsync import heading_texts
from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from matrix_contract import Entry, EntryId
    from matrixquery import StoryScope
    from matrixstore import Matrix

ATTR_TRD: Final = "trd"
ATTR_RESOURCE_TYPE: Final = "resourceType"
ATTR_SELECTOR: Final = "selector"
SKIPPED_FOLDERS: Final[frozenset[str]] = frozenset({
    ".git",
    ".claude",
    ".worktrees",
    ".venv",
    "venv",
    "node_modules",
    "cdk.out",
    "dist",
    "build",
    ".next",
    "coverage",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
})
"""Folders of a repository that hold no contract of its own: tools, dependencies and build output."""
CONTRACT_FILE: Final[re.Pattern[str]] = re.compile(
    r"(^(openapi|swagger|asyncapi)[^/]*\.(ya?ml|json)$)|(\.(graphql|gql)$)|(\.schema\.json$)",
    re.IGNORECASE,
)
"""The file names of API, event and data contracts: OpenAPI, AsyncAPI, GraphQL and JSON Schema files."""


def pack_path(context: Path) -> Path:
    """Name the spec pack beside a repository context (``spec-<slug>.context.json``).

    Returns:
        ``spec-<slug>.pack.json`` in the same folder.

    """
    return context.with_name(context.name.removesuffix(".context.json") + ".pack.json")


def _own_requirement(binding: Mapping[str, JsonValue], epic: str) -> str | None:
    """Name the requirement of the Epic's own TRD that one constraint of the pack points at.

    Returns:
        The requirement id; None when the constraint points at no requirement of that Epic's TRD.

    """
    pointer: JsonValue = json_object(binding["constraint"]).get(ATTR_TRD)
    if not isinstance(pointer, dict) or pointer.get("epic") != epic:
        return None
    return str(pointer.get("requirement"))


def _listed(value: JsonValue) -> list[JsonValue]:
    """Narrow a pack field to the list the schema defines it as.

    Returns:
        The list.

    Raises:
        TypeError: The value is no list.

    """
    if not isinstance(value, list):
        message: str = f"a spec pack list field holds {type(value).__name__}"
        raise TypeError(message)
    return value


def obligated_entries(pack: Mapping[str, JsonValue]) -> dict[str, list[str]]:
    """Name the entries a requirement of the pack's own Epic's TRD applies to.

    A requirement applies to an entry when a constraint of the pack points at it (its ``trd``
    names the pack's Epic) and names the entry under ``appliesTo``. The requirement is that Epic's
    work on the entry, so no spec document of its Story lists the entry as used as built.

    Args:
        pack: A spec pack (``spec-pack.schema.json``).

    Returns:
        Each such entry with the ids of the requirements that apply to it, sorted.

    """
    epic: str = check_type(pack["epic"], str)
    pairs: set[tuple[str, str]] = {
        (str(json_object(applied)["entry"]), requirement)
        for binding in _listed(pack["constraints"])
        if (requirement := _own_requirement(json_object(binding), epic)) is not None
        for applied in _listed(json_object(binding).get("appliesTo", []))
    }
    obligated: dict[str, list[str]] = {}
    for entry, requirement in sorted(pairs):
        obligated.setdefault(entry, []).append(requirement)
    return obligated


def entry_rows(matrix: Matrix, ids: Iterable[EntryId]) -> list[JsonValue]:
    """Describe the entries a Story builds, each with whether it is approved.

    Returns:
        One row per entry: its id, kind, name and purpose, its resource type (null when it has
        none), and whether it carries the approved mark. An id the matrix does not hold gives a row
        with only its id.

    """
    rows: list[JsonValue] = []
    entry_id: EntryId
    for entry_id in ids:
        found: Entry | None = matrix.find(entry_id)
        if found is None:
            rows.append(dict.fromkeys(("kind", "name", "purpose", "resourceType", "approved")) | {"id": entry_id})
            continue
        resource: JsonValue = found.attributes.get(ATTR_RESOURCE_TYPE)
        rows.append({
            "id": found.id,
            "kind": found.kind,
            "name": found.name,
            "purpose": found.purpose,
            "resourceType": resource if isinstance(resource, str) else None,
            "approved": found.approved,
        })
    return rows


def scope_bindings(scopes: Sequence[StoryScope]) -> tuple[list[JsonValue], list[JsonValue]]:
    """Gather the constraints and shared capabilities the story scopes of a Story name.

    Returns:
        The constraints, each once by its id, and the shared capabilities, each once by its
        feature, as ``atw-matrix story-scope`` prints them.

    """
    constraints: dict[str, JsonValue] = {}
    capabilities: dict[str, JsonValue] = {}
    scope: StoryScope
    for scope in scopes:
        for binding in scope["constraints"]:
            constraints.setdefault(str(binding["constraint"]["id"]), json_object(dict(binding)))
        for capability in scope["capabilities"]:
            capabilities.setdefault(str(capability["feature"]["id"]), json_object(dict(capability)))
    return list(constraints.values()), list(capabilities.values())


def trd_requirements(
    matrix: Matrix,
    bead: str,
    trd: str,
    constraints: Sequence[JsonValue],
) -> list[JsonValue]:
    """Gather the TRD requirements that bind what a Story builds.

    Args:
        matrix: The matrix.
        bead: The Epic's beads id.
        trd: The text of the Epic's TRD.
        constraints: The constraints that bind the Story's entries (:func:`scope_bindings`).

    Returns:
        One row per requirement: each constraint with a TRD pointer among ``constraints``, then
        each requirement of this Epic's TRD that applies to the Epic as a whole (its constraint
        names no entry and no selector). A row holds the requirement id, its Epic, its
        constraint and, for this Epic's TRD, the requirement's text (null when the TRD has no
        such heading, and for another Epic's TRD).

    """
    texts: dict[str, str] = heading_texts(document_body(trd))
    rows: dict[str, JsonValue] = {}

    def add(constraint: str, pointer: Mapping[str, JsonValue]) -> None:
        epic: str = str(pointer.get("epic"))
        requirement: str = str(pointer.get("requirement"))
        rows.setdefault(
            constraint,
            {
                "requirement": requirement,
                "epic": epic,
                "constraint": constraint,
                "text": texts.get(requirement) if epic == bead else None,
            },
        )

    binding: JsonValue
    for binding in constraints:
        view: dict[str, JsonValue] = json_object(json_object(binding)["constraint"])
        pointer: JsonValue = view.get(ATTR_TRD)
        if isinstance(pointer, dict):
            add(check_type(view["id"], str), pointer)
    entry: Entry
    for entry in matrix.entries((KIND_CONSTRAINT,)):
        held: JsonValue = entry.attributes.get(ATTR_TRD)
        if not isinstance(held, dict) or held.get("epic") != bead or ATTR_SELECTOR in entry.attributes:
            continue
        if not matrix.outgoing(entry.id, (REL_APPLIES_TO,)):
            add(entry.id, held)
    return list(rows.values())


def contract_files(repo: Path) -> list[str]:
    """List the contract files a repository holds today.

    Returns:
        The path under the repository of each OpenAPI, AsyncAPI, GraphQL and JSON Schema file
        outside its tool, dependency and build folders, in walk order; empty when the repository
        has no checkout.

    """
    found: list[str] = []
    folder: str
    folders: list[str]
    files: list[str]
    for folder, folders, files in os.walk(repo):
        folders[:] = sorted(name for name in folders if name not in SKIPPED_FOLDERS)
        found.extend(
            str((Path(folder) / name).relative_to(repo)) for name in sorted(files) if CONTRACT_FILE.search(name)
        )
    return found
