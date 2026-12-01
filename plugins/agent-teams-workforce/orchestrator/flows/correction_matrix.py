"""The matrix as it will be once a correction's design is applied.

A specification can cite a heading or an element that only ``correction.apply`` writes. Its check
reads a copy of the matrix that already holds them. Nothing here changes the matrix file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NotRequired, TypedDict

from matrix_contract import (
    AUTHORITY_SIDE,
    HOME_RELATIONSHIP,
    KIND_EVENT,
    KIND_STACK,
    REL_PUBLISHES,
    EntryId,
    MatrixError,
)
from matrixstore import Matrix, as_entry_id, kind_of
from matrixsync import sync_documents
from matrixtraverse import ATTR_APP
from matrixwrite import link, put

from orchestrator.flows.repo_scoping import can_build, placements

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

PLANNED_FOLDER: Final = "planned-architecture"


class Element(TypedDict):
    """An element that a correction's design adds."""

    id: str
    kind: str
    name: str
    stack: str
    reason: str
    publishedBy: list[str]
    app: NotRequired[str]


def _unfit(matrix: Matrix, row: Element) -> str | None:
    """Find why no Story can build an added element in its stack.

    Returns:
        The problem; None when a Story can.

    """
    entry: EntryId = as_entry_id(row["id"])
    if kind_of(entry) == KIND_STACK:
        return None
    if can_build(matrix, entry) and row["stack"] in placements(matrix, entry):
        return None
    return f"{entry} cannot be built in {row['stack']}: an event is built where the entries in publishedBy have a home"


def add_elements(matrix: Matrix, elements: Sequence[Element]) -> None:
    """Add a design's elements, each in its home stack or with its publishers.

    An element or a relationship that the matrix refuses raises ``MatrixError``.

    Args:
        matrix: The matrix, changed in place.
        elements: The elements.

    Raises:
        MatrixError: An element's kind is not that of its id, only an event has publishers, or no
            Story could build an element in its stack.

    """
    stated: dict[EntryId, Element] = {as_entry_id(row["id"]): row for row in elements}
    problems: list[str] = [
        f"{entry} is not a {row['kind']} with its own publishers: only an event has publishedBy, and needs it"
        for entry, row in stated.items()
        if kind_of(entry) != row["kind"] or (kind_of(entry) == KIND_EVENT) != bool(row["publishedBy"])
    ]
    if problems:
        raise MatrixError("; ".join(problems))
    for entry in sorted(stated, key=lambda found: kind_of(found) != KIND_STACK):
        put(
            matrix,
            kind_of(entry),
            AUTHORITY_SIDE,
            entry_id=entry,
            name=stated[entry]["name"],
            purpose=stated[entry]["reason"],
            attributes={ATTR_APP: app} if (app := stated[entry].get("app")) else None,
        )
    homed: list[EntryId] = [entry for entry in stated if kind_of(entry) not in {KIND_STACK, KIND_EVENT}]
    for entry in homed:
        link(matrix, HOME_RELATIONSHIP, entry, as_entry_id(stated[entry]["stack"]), AUTHORITY_SIDE)
    published: list[tuple[str, EntryId]] = [(by, entry) for entry, row in stated.items() for by in row["publishedBy"]]
    for publisher, event in published:
        link(matrix, REL_PUBLISHES, as_entry_id(publisher), event, AUTHORITY_SIDE)
    unfit: list[str] = [problem for row in elements if (problem := _unfit(matrix, row)) is not None]
    if unfit:
        raise MatrixError("; ".join(unfit))


def planned(matrix: Matrix, elements: Sequence[Element], texts: Mapping[str, str], folder: Path) -> Matrix:
    """Copy the matrix, with a correction's elements and the headings of its design text.

    An element that the matrix refuses raises ``MatrixError``.

    Args:
        matrix: The matrix now; it is not changed.
        elements: The elements the design adds.
        texts: What each changed design document will say, by its path under the architecture root.
        folder: The correction's folder that the documents are written to, to be read from.

    Returns:
        The copy.

    """
    copy: Matrix = Matrix(matrix.document())
    add_elements(copy, elements)
    root: Path = folder / PLANNED_FOLDER
    root.mkdir(parents=True, exist_ok=True)
    for relative, content in texts.items():
        file: Path = root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    sync_documents(copy, root, paths=list(texts))
    return copy
