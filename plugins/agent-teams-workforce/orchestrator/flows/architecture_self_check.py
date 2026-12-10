"""The solutions architect's own run of the architecture check, in its session, before it finishes.

``atw-architecture-check --context <context file> [--result <path>]`` runs on the architect's
result the checks the architecture check step runs after the result is accepted
(``architecture_check.mechanical_problems`` and the element checklist), on a copy of the matrix
(``ATW_MATRIX`` or the control repository's) with the Epic's change file applied and never written.
The context file names the Epic, the result, the review log and the architecture root; the change
file is the one beside it. It prints one JSON object, ``{"ok": ..., "problems": [...],
"stateValues": [...], "otherEpics": [...]}``, and exits 1 when a problem is left. ``problems`` are
the architect's to correct; ``stateValues`` are decided values whose home heading does not state
them yet, which the check hands to the architecture maintainer, and ``otherEpics`` are matrix
problems of other Epics: neither makes the result fail.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
from architecture_work_contract import (
    ArchitectureWorkError,
    validate_architecture_context,
    validate_architecture_result,
)
from matrix_contract import ROLE_SOLUTIONS_ARCHITECT, MatrixError
from matrixchecklist import sentence
from matrixstore import heading_problems, read_matrix
from matrixwrite import apply_changes
from review_criteria import load_criteria

from orchestrator.flows.architecture_check import element_values, mechanical_problems, split_unfilled
from orchestrator.flows.architecture_files import CHANGE_FILE, PLUGIN, matrix_file
from orchestrator.flows.spec_review import CRITERIA_FILE

if TYPE_CHECKING:
    from collections.abc import Sequence

    from architecture_work_contract import ArchitectureContext, ArchitectureResult, CheckResult, ElementValue
    from matrixchecklist import UnfilledValue
    from matrixstore import Matrix
    from matrixwrite import ApplyResult
    from review_criteria import Criteria

COMMAND: Final = "atw-architecture-check"


class SelfCheck(TypedDict):
    """What the command prints."""

    ok: bool
    problems: list[str]
    stateValues: list[str]
    otherEpics: list[str]


def _read(path: Path) -> object:
    """Read one JSON file.

    Returns:
        The decoded value.

    Raises:
        ValueError: The file cannot be read or is not JSON.

    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        message: str = f"{path}: {error}"
        raise ValueError(message) from error


def _changed_matrix(changes: Path) -> tuple[Matrix, list[str]]:
    """Read the matrix and apply the architect's change file to it, writing nothing.

    Returns:
        The matrix as the change file leaves it, and one sentence per operation that fails.

    """
    matrix: Matrix = read_matrix(matrix_file())
    if not changes.is_file():
        return matrix, []
    applied: ApplyResult = apply_changes(matrix, changes, ROLE_SOLUTIONS_ARCHITECT)
    return matrix, [
        f"{changes} operation {'(file)' if failure['index'] is None else failure['index']} "
        f"({failure['op'] or 'no op'}): {failure['error']}"
        for failure in applied["failures"]
    ]


def check(context_file: Path, result_file: Path | None) -> SelfCheck:
    """Run the architecture check's mechanical checks on the architect's result as it stands.

    Args:
        context_file: The Epic's architecture context file.
        result_file: The result to check; None checks the one the context names.

    Returns:
        What the command prints: every problem the architect corrects, first the change file's
        failed operations; ``ok`` is true when there is none.

    A ``ValueError`` means: the context or the result cannot be read, or the context does not
    satisfy its contract. A ``MatrixError`` means: the matrix cannot be read.

    """
    context: ArchitectureContext = validate_architecture_context(_read(context_file), str(context_file))
    path: Path = result_file or Path(context["resultPath"])
    try:
        result: ArchitectureResult = validate_architecture_result(_read(path), str(path))
    except ArchitectureWorkError as invalid:
        return {"ok": False, "problems": [str(invalid)], "stateValues": [], "otherEpics": []}
    matrix: Matrix
    refused: list[str]
    matrix, refused = _changed_matrix(context_file.parent / CHANGE_FILE)
    found: list[str] = [*matrix.problems(), *heading_problems(matrix)]
    criteria_and_log: tuple[Criteria, Path] = (load_criteria(PLUGIN / CRITERIA_FILE), Path(context["reviewLogPath"]))
    checked: CheckResult = mechanical_problems(context["bead"], matrix, found, result, criteria_and_log)[0]
    unfilled: list[UnfilledValue] = element_values(matrix, result, Path(context["architectureRoot"]))[1]
    architect: list[UnfilledValue]
    unstated: list[ElementValue]
    architect, unstated = split_unfilled(result, unfilled)
    keys: set[tuple[str, str, str]] = {(entry["element"], entry["criterion"], entry["item"]) for entry in unstated}
    problems: list[str] = [*refused, *checked["problems"], *(sentence(value) for value in architect)]
    return {
        "ok": not problems,
        "problems": problems,
        "stateValues": [
            sentence(value) for value in unfilled if (value["element"], value["criterion"], value["item"]) in keys
        ],
        "otherEpics": checked.get("otherEpics", []),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Check the architect's result and print what the check finds.

    Returns:
        0 when the architect has nothing to correct, 1 otherwise.

    """
    parser = argparse.ArgumentParser(prog=COMMAND, description=__doc__.splitlines()[0])
    parser.add_argument("--context", type=Path, required=True, help="the Epic's architecture context file")
    parser.add_argument("--result", type=Path, help="the result to check, when not the one the context names")
    args: argparse.Namespace = parser.parse_args(argv)
    try:
        found: SelfCheck = check(args.context.resolve(), None if args.result is None else args.result.resolve())
    except (ValueError, MatrixError) as error:
        found = {"ok": False, "problems": [str(error)], "stateValues": [], "otherEpics": []}
    sys.stdout.write(json.dumps(found) + "\n")
    return 0 if found["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
