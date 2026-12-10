"""Correct one matrix problem of an Epic's architecture: an ``architecture`` correction record.

The architecture check of any Epic records each problem ``atw-matrix check`` reports that names no
entry of that Epic as a record for the Epic that owns it, and, once its own corrections are spent,
each problem of its own matrix that is left as a record for itself
(``architecture_check.record_matrix_problem``). The record's key is the Epic and the problem's
sentence, so finding it again adds nothing. ``correction.resolve`` plans one session of the
solutions architect for it (:func:`fix_step`): the architect writes one matrix change file that
repoints or removes the link the problem names. The output check applies the file to a copy of the
matrix that is never written and refuses it while any operation fails or ``atw-matrix check`` still
reports the problem. The accepted file is applied to the matrix in one locked update, and the record
is done.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from matrix_contract import ROLE_SOLUTIONS_ARCHITECT
from matrixstore import heading_problems, read_matrix
from matrixwrite import apply_change_file, apply_changes
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.journal_steps import AgentLaunch, Completion, NewStep, StepGroup, StepRun, file_artifact
from orchestrator.flows.architecture_files import ARCHITECT, matrix_file
from orchestrator.flows.correction_state import (
    PROBLEM,
    problem_file,
    record_file,
    starts_writing,
    work_folder,
)

if TYPE_CHECKING:
    from pathlib import Path

    from matrixstore import Matrix
    from matrixwrite import ApplyResult
    from step_journal_contract import StepPlan

FIX_DESCRIPTION: Final = "Correct one matrix problem of the architecture"
"""The request of the solutions architect's session for an ``architecture`` record."""
FIX_PURPOSE: Final = "The matrix check no longer reports the problem"
CHANGES: Final = "matrix changes"
"""The artifact of the accepted change file."""


def fix_step() -> Completion:
    """Plan the solutions architect's session for an ``architecture`` record.

    Returns:
        The completion that plans that one step.

    """
    plan: StepPlan = {"description": FIX_DESCRIPTION, "purpose": FIX_PURPOSE, "agent": ARCHITECT, "inputs": []}
    return Completion(add=(StepGroup((NewStep(plan),)),))


def _failures(applied: ApplyResult, changes: Path) -> list[str]:
    """State each operation of a change file that failed.

    Returns:
        One sentence per failure, with its index.

    """
    return [
        f"{changes} operation {'(file)' if failure['index'] is None else failure['index']} "
        f"({failure['op'] or 'no op'}): {failure['error']}"
        for failure in applied["failures"]
    ]


def remaining(problem: str, changes: Path) -> list[str]:
    """Apply a change file to a copy of the matrix that is never written, and say what is still wrong.

    Returns:
        Each operation that fails, and one sentence when ``atw-matrix check`` still reports the
        problem on the copy; empty when the file corrects it.

    """
    matrix: Matrix = read_matrix(matrix_file())
    failed: list[str] = _failures(apply_changes(matrix, changes, ROLE_SOLUTIONS_ARCHITECT), changes)
    if problem in {*matrix.problems(), *heading_problems(matrix)}:
        failed.append(
            f"atw-matrix check still reports the problem once {changes} is applied: {problem}. Repoint the link to "
            "the heading of the document that states what it links, or remove the link",
        )
    return failed


def _apply(changes: Path) -> list[str]:
    """Apply the accepted change file to the matrix in one locked update.

    Returns:
        Each operation that failed, when the matrix changed since the output check; empty when it
        was applied.

    """
    return _failures(apply_change_file(matrix_file(), changes, ROLE_SOLUTIONS_ARCHITECT), changes)


def fix(run: StepRun) -> AgentLaunch:
    """Build the solutions architect's session that corrects one ``architecture`` record.

    Returns:
        The launch: its output is a matrix change file, refused while :func:`remaining` finds
        anything; its accept applies the file and finishes the record as done.

    """
    path: Path = record_file(run)
    record: corrections.Correction = corrections.read(path)
    need: corrections.ArchitectureNeed = check_type(record["need"], corrections.ArchitectureNeed)
    problem: Path = problem_file(run, record)

    def check(output: Path) -> None:
        found: list[str] = run.tools.portfolio_read(run.inputs.stage, remaining, need["problem"], output)
        if found:
            raise ValueError("\n".join(found))

    def accept(accepted: StepRun, output: Path) -> Completion:
        starts_writing(accepted)
        refused: list[str] = accepted.tools.portfolio(accepted.inputs.stage, _apply, output)
        if refused:
            raise ValueError("\n".join(refused))
        result: corrections.Result = {
            "tasks": [],
            "stories": [],
            "edges": [],
            "refused": [],
            "files": [],
            "documents": [],
            "served": [],
        }
        corrections.finish(path, "done", f"the matrix change file {output} corrects: {need['problem']}", result)
        return Completion(artifacts=(file_artifact(CHANGES, output),))

    return AgentLaunch(
        output=work_folder(run) / "architecture" / "matrix-changes.json",
        validate=check,
        outcome="One matrix change file after which atw-matrix check no longer reports the problem.",
        accept=accept,
        request=f"{FIX_DESCRIPTION}: {need['problem']}",
        files=((PROBLEM, problem),),
    )
