"""Record what a Story's deploy finds that only the elaboration lane corrects, for the Story to wait on.

The deploy writes no Task, specification or matrix entry. When it meets work no repository has done, a
design no deployable stack can meet, or a matrix that names a publisher that publishes nothing, it
writes a correction record (``core.corrections``) and the Story waits until that record is done or
the code it deploys changes. Every Task of the Story is recorded as waiting, none blocking: they are
closed, and the Story, not a Task, waits. The same problem always gives the same record key (a
``missing-work`` record per repository and output, an ``architecture`` record per Epic and problem,
a ``wrong-spec`` record per file and text), so a deploy that finds it again records nothing twice.

The deploy fix (``story_deploy_fix``) and the mechanism step (``deploy_mechanism``) call
:func:`record` directly. The driver's own deploy steps run this module as a command (:func:`main`),
which prints one JSON object: ``{"ok": true, "record": <path>}``, or ``{"ok": false, "error": ...}``
with exit status 1.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Final

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    importlib.import_module("orchestrator")  # The package adds the shared contract paths.

import beadgraph
from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.io import WORK_DIRECTORY_PARTS, JsonValue, json_object
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import build_corrections

EPIC_KIND: Final = "epic"
TASK_KIND: Final = "task"
KIND_MISSING: Final = "missing-work"
KIND_ARCHITECTURE: Final = "architecture"
EXIT_FAILED: Final = 1


class DeployCorrectionError(ValueError):
    """The problem cannot be recorded; the message says why."""


def runs_folder() -> Path:
    """Name the pipeline's runs folder, where the correction records are.

    Returns:
        ``<control repository>/.claude/workflow-runs``.

    """
    return control_repo().joinpath(*WORK_DIRECTORY_PARTS[:-1])


def epic_of(graph: beadgraph.Graph, story: str) -> str:
    """Find the Epic a Story belongs to.

    Returns:
        The nearest ancestor of kind ``epic``.

    Raises:
        DeployCorrectionError: The Story has no Epic above it in the tracker.

    """
    bead: beadgraph.Bead | None = graph.beads.get(story)
    while bead is not None and bead.kind != EPIC_KIND:
        bead = graph.beads.get(bead.parent or "")
    if bead is None:
        message: str = f"Story {story} has no Epic above it in the tracker"
        raise DeployCorrectionError(message)
    return bead.id


def missing(
    repository: str | None,
    output_key: str,
    output: str,
    statement: str,
    evidence: list[str],
) -> corrections.Problem:
    """Describe work no repository has done, which a Task of ``repository`` builds.

    Args:
        repository: The repository whose code must change; None when only the specification names where.
        output_key: The output's short kebab-case name, one record per repository and key.
        output: What is missing, in words.
        statement: Why the deploy needs it and what the work is.
        evidence: The absolute paths that show it.

    Returns:
        The ``missing-work`` problem.

    """
    need: corrections.Need = {
        "output": output,
        "requiredStage": "built",
        "matrixIds": [],
        "repository": repository,
        "statement": statement,
        "evidence": evidence,
    }
    return corrections.missing_work(output_key, need)


def architecture(epic: str, problem: str, statement: str, evidence: list[str]) -> corrections.Problem:
    """Describe a matrix problem the Epic's architecture corrects.

    Returns:
        The ``architecture`` problem, one record per Epic and problem sentence.

    """
    need: corrections.ArchitectureNeed = {
        "epic": epic,
        "problem": problem,
        "matrixIds": [],
        "statement": statement,
        "evidence": evidence,
    }
    return corrections.architecture_problem(need)


def wrong(entry: dict[str, JsonValue], evidence: list[str]) -> corrections.Problem:
    """Describe specification text a deployable stack cannot meet, once its place and wording are checked.

    Args:
        entry: ``file``, ``wrongText``, ``reason`` and ``authority`` (``build_corrections.checked_wrong_spec``).
        evidence: The absolute paths that show it.

    Returns:
        The ``wrong-spec`` problem.

    Raises:
        DeployCorrectionError: The text is not where the entry says, or only the owner changes the document.

    """
    try:
        return build_corrections.checked_wrong_spec(entry, runs_folder(), evidence)
    except build_corrections.RefusedError as error:
        raise DeployCorrectionError(str(error)) from error


def record(graph: beadgraph.Graph, story: str, problem: corrections.Problem, evidence: str) -> Path:
    """Record a problem a Story's deploy found, with every Task of the Story waiting and none blocking.

    Args:
        graph: The tracker.
        story: The Story whose deploy found it.
        problem: The problem.
        evidence: The absolute path of what shows it in this deploy.

    Returns:
        The record's file.

    Raises:
        DeployCorrectionError: The Story has no Task to record it for, or the record cannot be written.

    """
    tasks: list[str] = sorted(
        bead.id for bead in graph.beads.values() if bead.parent == story and bead.kind == TASK_KIND
    )
    if not tasks:
        message: str = f"Story {story} has no Task to record the correction for"
        raise DeployCorrectionError(message)
    runs: Path = runs_folder()
    try:
        found: list[Path] = [
            corrections.record_problem(runs, problem, corrections.waiting(task, story, evidence, blocking=False))
            for task in tasks
        ]
    except corrections.CorrectionError as error:
        raise DeployCorrectionError(str(error)) from error
    return found[-1]


def _problem(graph: beadgraph.Graph, args: argparse.Namespace) -> corrections.Problem:
    """Build the problem the command's arguments describe.

    Returns:
        A ``missing-work`` problem, or an ``architecture`` problem of the Story's Epic.

    """
    evidence: list[str] = check_type(args.evidence, list[str])
    if args.kind == KIND_ARCHITECTURE:
        return architecture(epic_of(graph, args.story), args.problem, args.statement, evidence)
    return missing(args.repository or None, args.output_key, args.output, args.statement, evidence)


def main() -> int:
    """Record one problem for a Story's deploy.

    Returns:
        0 when the record was written, its path printed; 1 when it could not be, the reason printed.

    """
    parser = argparse.ArgumentParser(description="Record what a Story's deploy needs the elaboration lane to correct.")
    parser.add_argument("--story", required=True)
    parser.add_argument("--kind", required=True, choices=(KIND_MISSING, KIND_ARCHITECTURE))
    parser.add_argument("--statement", required=True, help="why the deploy needs it and what must change")
    parser.add_argument("--evidence", required=True, action="append", help="an absolute path that shows it")
    parser.add_argument("--repository", default="", help="missing-work: the repository whose code must change")
    parser.add_argument("--output-key", default="", help="missing-work: the output's kebab-case key")
    parser.add_argument("--output", default="", help="missing-work: what is missing")
    parser.add_argument("--problem", default="", help="architecture: the matrix problem, one sentence")
    args: argparse.Namespace = parser.parse_args()
    try:
        graph: beadgraph.Graph = beadgraph.load(control_repo())
        path: Path = record(graph, args.story, _problem(graph, args), str(args.evidence[0]))
    except (DeployCorrectionError, ValueError, OSError) as error:
        sys.stdout.write(json.dumps({"ok": False, "error": str(error)}) + "\n")
        return EXIT_FAILED
    sys.stdout.write(json.dumps(json_object({"ok": True, "record": str(path)})) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
