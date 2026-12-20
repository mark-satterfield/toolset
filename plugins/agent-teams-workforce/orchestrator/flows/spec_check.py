"""A spec author's own run of the scripted checks its documents must pass, before it hands them over.

``atw-spec-check --context <repository context> <document>=<path> ...``, where ``<document>`` is
``spec`` (the contracts), ``data-model`` or ``criteria``, runs on each named file the same check the
step runs when the author hands the documents over (:func:`spec_authoring.document_checker`): the
citations against the matrix (``ATW_MATRIX`` or the control repository's) and the architecture root
(``ATW_ARCH_PATH``), the criteria document's structure, and ``usedAsBuilt`` against the context's
``addition`` entries and the spec pack's requirements of the Epic's own TRD beside it. It prints one
JSON object, ``{"ok": ..., "problems": [...], "unstated": [...]}``, and exits 1 when a document fails.
``unstated`` is a warning that never fails the check: each heading of the design values beside the
context that the Story's three spec documents cite, with its code spans none of them states
(``spec_values.unstated_values``), the documents named on the command line read in place of the ones
in the context's folder.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
from matrixstore import Matrix, matrix_path, read_matrix

from orchestrator.core.agents import CONTENT_FAILURES
from orchestrator.flows.elaboration_files import CRITERIA, DATA_MODEL, SPEC
from orchestrator.flows.spec_authoring import addition_entries, document_checker, pack_obligations, spec_document_path
from orchestrator.flows.spec_pack import pack_path
from orchestrator.flows.spec_values import design_values_path, unstated_values

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from orchestrator.core.io import JsonValue
    from orchestrator.core.models import OutputValidator

DOCUMENTS: Final[dict[str, str]] = {"spec": SPEC, "data-model": DATA_MODEL, "criteria": CRITERIA}
"""The document names the command takes, each with its artifact name."""
CONTEXT_PREFIX: Final = "spec-"
CONTEXT_SUFFIX: Final = ".context.json"
"""A repository context is ``spec-<slug>.context.json`` in the Epic's work directory, beside its spec documents."""


def _named(value: str) -> tuple[str, Path]:
    """Parse one ``<document>=<path>`` argument.

    Returns:
        The artifact name and the file.

    Raises:
        argparse.ArgumentTypeError: The document is not one the command checks.

    """
    document, _, path = value.partition("=")
    if document not in DOCUMENTS or not path:
        message: str = f"expected <document>=<path> with <document> one of {', '.join(DOCUMENTS)}: {value!r}"
        raise argparse.ArgumentTypeError(message)
    return DOCUMENTS[document], Path(path).resolve()


def problems(context: Path | None, documents: Sequence[tuple[str, Path]]) -> list[str]:
    """Run the check of each document and collect what fails.

    Args:
        context: The repository context file, or None.
        documents: Each document's artifact name and file.

    Returns:
        Every problem, each naming its file; empty when every document passes.

    Raises:
        ValueError: A contracts or data-model document is named and ``ATW_ARCH_PATH`` is not set.

    """
    additions: set[str] | None = None if context is None else addition_entries(context)
    pack: Path | None = None if context is None else pack_path(context)
    obligations: dict[str, list[str]] | None = pack_obligations(pack) if pack is not None and pack.is_file() else None
    cited: bool = any(name != CRITERIA for name, _ in documents)
    arch_value: str = env.get(env.Var.ARCH_PATH) or ""
    if cited and not arch_value:
        message: str = f"{env.Var.ARCH_PATH.value} names no architecture root"
        raise ValueError(message)
    matrix: Matrix | None = read_matrix(matrix_path(None, os.environ)) if cited else None
    found: list[str] = []
    for name, path in documents:
        check: OutputValidator = document_checker(name, additions, matrix, Path(arch_value), obligations=obligations)
        try:
            check(path)
        except CONTENT_FAILURES as failed:
            found.append(f"{path}: {failed}")
    return found


def unstated(context: Path | None, documents: Sequence[tuple[str, Path]]) -> list[dict[str, JsonValue]]:
    """List the design values none of the Story's spec documents states, as warnings.

    Args:
        context: The repository context file, or None, which lists nothing.
        documents: Each named document's artifact name and file; each is read in place of the
            document of that name in the context's folder.

    Returns:
        Each heading the documents cite in the design values beside the context, with its code
        spans no document states (``spec_values.unstated_values``); empty without a context or a
        design values file.

    """
    if context is None or not design_values_path(context).is_file():
        return []
    slug: str = context.name.removeprefix(CONTEXT_PREFIX).removesuffix(CONTEXT_SUFFIX)
    files: dict[str, Path] = {name: spec_document_path(context.parent, slug, name) for name in DOCUMENTS.values()}
    files.update(documents)
    texts: list[str] = [file.read_text(encoding="utf-8") for file in files.values() if file.is_file()]
    return unstated_values(design_values_path(context), texts)


def main(argv: Sequence[str] | None = None) -> int:
    """Check the named spec documents and print the result.

    Returns:
        0 when every document passes, 1 otherwise.

    """
    parser = argparse.ArgumentParser(prog="atw-spec-check", description=__doc__.splitlines()[0])
    parser.add_argument("--context", type=Path, help="the repository context file (spec-<slug>.context.json)")
    parser.add_argument("documents", nargs="+", type=_named, help="<document>=<path>")
    args: argparse.Namespace = parser.parse_args(argv)
    found: list[str] = problems(args.context, args.documents)
    warnings: list[dict[str, JsonValue]] = unstated(args.context, args.documents)
    sys.stdout.write(json.dumps({"ok": not found, "problems": found, "unstated": warnings}) + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
