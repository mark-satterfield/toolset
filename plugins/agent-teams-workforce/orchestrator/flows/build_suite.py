"""Declared suite commands executed directly, with their complete output retained as evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import declaredtasks
from driver_surface_types import SUITE_TIMEOUT_DEFAULT, SUITE_TIMEOUT_ENV

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object, write_json
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import seconds
from orchestrator.core.tools import CommandResult, Tools
from orchestrator.flows import build_findings

TAIL_LINES: Final = 120
FAILURE_LINE: Final = re.compile(r"^(?:FAILED|ERROR)\s+(\S+?)(?:\s+-\s+.*)?$")
RESULTS: Final = ("baseline", "redRun", "greenRun", "refactorRun", "finalRun")
"""The value artifacts a suite result, or the failing deterministic check standing in for it, is recorded as."""
TESTS_LABEL: Final = "failing tests"
FINDINGS_LABEL: Final = "findings"


@dataclass(frozen=True, slots=True)
class SuiteResult:
    """A factual suite result; zero exit does not itself establish requirement coverage."""

    command: str
    exit_code: int
    stdout: str
    stderr: str
    evidence: Path

    def document(self) -> dict[str, JsonValue]:
        """Return the build journal's suite artifact, including unabridged evidence location.

        Returns:
            The command, exit, output tail and failures explicitly named by the runner.

        """
        lines: list[str] = (self.stdout + "\n" + self.stderr).splitlines()
        failures: list[JsonValue] = [_failure(match) for line in lines if (match := FAILURE_LINE.match(line))]
        return {
            "command": self.command,
            "exitCode": self.exit_code,
            "tail": "\n".join(lines[-TAIL_LINES:]),
            "failing": failures,
            "summary": next((line for line in reversed(lines) if line.strip()), ""),
            "evidence": str(self.evidence),
        }


def _failure(match: re.Match[str]) -> dict[str, JsonValue]:
    """Preserve a pytest failure identifier without diagnosing its cause.

    Returns:
        One failure in the suite artifact's existing shape.

    """
    identifier: str = match.group(1)
    filename, _, test = identifier.partition("::")
    return {"kind": "test" if test else "load", "file": filename, "test": test, "line": match.group(0)}


def declared_command(tree: Path, supplied: str = "") -> str | None:
    """Use a previously declared command, otherwise the repository's explicit test task.

    Args:
        tree: The repository worktree.
        supplied: Exact command already recorded by the repository's build contract.

    Returns:
        A declared command, or None when declaration needs a configuration judgment.

    Raises:
        TypeError: Arguments have invalid types.
        ValueError: The tree is not an absolute directory.

    """
    if not isinstance(tree, Path) or not isinstance(supplied, str):
        message: str = "suite declaration requires a Path and a command string"
        raise TypeError(message)
    if not tree.is_absolute() or not tree.is_dir():
        message = f"suite worktree is not an absolute directory: {tree}"
        raise ValueError(message)
    if supplied.strip():
        return supplied.strip()
    return declared_task(tree, declaredtasks.TEST)


def declared_task(tree: Path, task: str) -> str | None:
    """Name the Task CLI command of a task the repository's Taskfile declares.

    Args:
        tree: The repository worktree.
        task: The task's name, for example ``lint``.

    Returns:
        ``task <name>`` when the tree's Taskfile declares it, otherwise None.

    Raises:
        StepError: The Task CLI could not list the Taskfile's tasks.

    """
    try:
        declared: frozenset[str] = declaredtasks.declared_tasks(tree)
    except declaredtasks.TaskfileError as error:
        msg = "build:baseline"
        raise StepError(msg, OTHER_CAUSE, (str(error),)) from error
    return f"task {task}" if task in declared else None


def noted_suite(command: str, evidence: Path, note: str) -> SuiteResult:
    """Record a suite that passes without running, because the task it runs is not declared yet.

    Args:
        command: The command the suite runs once its task is declared.
        evidence: Full result file.
        note: Why nothing ran, recorded as the suite's output.

    Returns:
        A passing result whose output is the note.

    """
    write_json(evidence, {"command": command, "exit": 0, "stdout": note, "stderr": "", "ran": False})
    return SuiteResult(command, 0, note, "", evidence)


def run_suite(tools: Tools, tree: Path, command: str, evidence: Path, stage: str) -> SuiteResult:
    """Execute the exact declared shell command with no model session or output relay.

    Args:
        tools: The dispatch's command and failure boundary.
        tree: Repository worktree.
        command: Repository-declared command, without adaptation or framework inference.
        evidence: Full result file.
        stage: Journal step key for attribution.

    Returns:
        The exact command result, including nonzero exits.

    Raises:
        TypeError: Arguments violate the suite execution contract.
        ValueError: The command is blank or paths are not absolute.

    """
    if not isinstance(tools, Tools) or not isinstance(tree, Path) or not isinstance(evidence, Path):
        message: str = "suite execution requires Tools and Path arguments"
        raise TypeError(message)
    if not isinstance(command, str) or not isinstance(stage, str):
        message = "suite command and stage must be strings"
        raise TypeError(message)
    if not command.strip() or not tree.is_absolute() or not evidence.is_absolute():
        message = "suite command must be declared and paths must be absolute"
        raise ValueError(message)
    result: CommandResult = tools.command(
        ["/bin/sh", "-c", command],
        stage=stage,
        cwd=tree,
        timeout=seconds(SUITE_TIMEOUT_ENV, float(SUITE_TIMEOUT_DEFAULT)),
        check=False,
    )
    write_json(evidence, json_object(result.to_json()))
    return SuiteResult(command, result.exit, result.stdout, result.stderr, evidence)


def failure_ids(suite: dict[str, JsonValue]) -> tuple[str, list[str]]:
    """Identify what a failing suite result fails on, so rounds compare failures and not trees.

    Args:
        suite: A suite result, or the failing deterministic check that stands in for it
            (``build_checks``: ``check`` and its ``findings`` file).

    Returns:
        ``findings`` and the check's sorted finding keys, each prefixed with the check, for a check
        result; ``failing tests`` and the sorted failing test ids (``file::test``, or the file for a
        collection error) otherwise. The ids are empty when the runner named none, or the findings
        file cannot be read.

    """
    check: JsonValue = suite.get("check")
    if isinstance(check, str):
        try:
            found: tuple[build_findings.Finding, ...] = build_findings.read(Path(str(suite.get("findings"))))
        except OSError, ValueError, TypeError, KeyError:
            found = ()
        return FINDINGS_LABEL, [f"{check}: {key}" for key in build_findings.keys(found)]
    named: JsonValue = suite.get("failing")
    failing: list[JsonValue] = named if isinstance(named, list) else []
    ids: set[str] = {
        f"{entry.get('file')}::{entry.get('test')}" if entry.get("test") else str(entry.get("file"))
        for entry in (json_object(item) for item in failing)
    }
    return TESTS_LABEL, sorted(ids)
