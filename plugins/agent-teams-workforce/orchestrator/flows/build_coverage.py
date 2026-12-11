"""The coverage gate a Task's build must pass before it completes.

At the final suite, after every other deterministic check passes, the build runs the repository's own
declared ``coverage`` task (``task coverage``, an optional delivery entry point of every repository type
that requires ``test`` except the system test repository's, ``build_delivery``). The task runs the
repository's whole unit suite with coverage measured over the whole repository (application code,
infrastructure code and deployment code) and writes a Cobertura XML report, or a JaCoCo XML report,
to ``.agent-workforce/reports/coverage.xml`` (:data:`REPORT`). The gate reads the report's line
coverage: at least :data:`THRESHOLD` percent passes. A lower total stands in for the suite as a failing
check of kind ``coverage`` whose findings name the total (``COV001``) and every file with uncovered
lines (``COV002``); the build hands them to the unit test writer to add unit tests. A repository that
declares no ``coverage`` task yet, and a task that succeeds but writes no readable report, are not
measured: the checks record :data:`NO_TASK`, or the gate's output records :data:`UNMEASURED` with the
reason, and the gate passes.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - Bundled expat mitigates entity expansion and external entities are never resolved.
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from orchestrator.core.io import write_json
from orchestrator.flows.build_suite import SuiteResult

if TYPE_CHECKING:
    from collections.abc import Iterable

COVERAGE_CHECK: Final = "coverage"
"""The kind of the coverage check, which runs only at the final suite."""
COVERAGE_TASK: Final = "coverage"
"""The repository's declared Taskfile task that measures coverage and writes :data:`REPORT`."""
REPORT: Final = Path(".agent-workforce") / "reports" / "coverage.xml"
"""Where the coverage task writes its Cobertura or JaCoCo XML report, relative to the worktree."""
THRESHOLD: Final = 80.0
"""The least line coverage, in percent of the whole repository, that passes the gate."""
STAGE: Final = "final-suite"
"""The stage whose deterministic checks include the coverage gate."""
BELOW_EXIT: Final = 1
"""The exit status of a coverage check that ran and found the total below the threshold."""
HUNDRED: Final = 100.0
UNMEASURED: Final = "coverage not measured"
"""How the gate's output begins when it passes without measuring coverage."""
NO_TASK: Final = f"{UNMEASURED}: no coverage task yet"
"""What the checks record for a repository that declares no ``coverage`` task yet."""


@dataclass(frozen=True, slots=True)
class FileCoverage:
    """The line coverage of one measured file."""

    path: str
    covered: int
    missed: int


def _cobertura(root: ET.Element) -> list[FileCoverage]:
    """Read each class's lines from a Cobertura report.

    Returns:
        One entry per class element, by its file name.

    """
    return [
        FileCoverage(
            str(item.get("filename", "")),
            sum(1 for line in item.iter("line") if int(line.get("hits", "0")) > 0),
            sum(1 for line in item.iter("line") if int(line.get("hits", "0")) == 0),
        )
        for item in root.iter("class")
    ]


def _line_counter(element: ET.Element) -> tuple[int, int]:
    """Read the direct LINE counter of a JaCoCo element.

    Returns:
        The covered and missed line counts; zero for an element with no LINE counter.

    """
    counter: ET.Element | None = next(
        (item for item in element.findall("counter") if item.get("type") == "LINE"),
        None,
    )
    if counter is None:
        return 0, 0
    return int(counter.get("covered", "0")), int(counter.get("missed", "0"))


def _jacoco(root: ET.Element) -> list[FileCoverage]:
    """Read each source file's LINE counter from a JaCoCo report.

    Returns:
        One entry per source file, by its package path and name.

    """
    return [
        FileCoverage(f"{package.get('name', '')}/{source.get('name', '')}", *_line_counter(source))
        for package in root.iter("package")
        for source in package.findall("sourcefile")
    ]


def files_of(report: Path) -> list[FileCoverage]:
    """Read the per-file line coverage of a Cobertura or JaCoCo XML report.

    Args:
        report: The coverage task's report.

    Returns:
        Each measured file's covered and missed lines.

    An unreadable report propagates its ``OSError``, one that is not XML its ``ET.ParseError``, and a
    count that is not a number its ``ValueError``.

    Raises:
        ValueError: The report is neither Cobertura nor JaCoCo.

    """
    root: ET.Element = ET.parse(report).getroot()  # ruff: ignore[suspicious-xml-element-tree-usage] - Bundled expat mitigates entity expansion and external entities are never resolved.
    if root.tag == "coverage":
        return _cobertura(root)
    if root.tag == "report":
        return _jacoco(root)
    message: str = f"{report} is neither a Cobertura nor a JaCoCo report (root element {root.tag})"
    raise ValueError(message)


def percent(files: Iterable[FileCoverage]) -> float:
    """Compute the line coverage of a set of files.

    Returns:
        Covered lines as a percentage of all measured lines; 0 when no line was measured.

    """
    measured: list[FileCoverage] = list(files)
    total: int = sum(item.covered + item.missed for item in measured)
    if total == 0:
        return 0.0
    return HUNDRED * sum(item.covered for item in measured) / total


def _findings(report: Path, files: list[FileCoverage], total: float) -> str:
    """State a coverage shortfall as one located finding per line.

    Returns:
        ``COV001`` on the report for the total, then ``COV002`` for each file with uncovered lines,
        the most uncovered first.

    """
    uncovered: list[FileCoverage] = sorted((item for item in files if item.missed), key=lambda item: -item.missed)
    lines: list[str] = [
        (
            f"{report}:1: COV001 line coverage of the whole repository is {total:.1f}%, below the required "
            f"{THRESHOLD:.0f}%: add unit tests for the uncovered code; never exclude code or lower the threshold"
        ),
        *(
            f"{item.path}:1: COV002 {item.missed} of {item.covered + item.missed} lines uncovered "
            f"({percent([item]):.1f}% covered)"
            for item in uncovered
        ),
    ]
    return "\n".join(lines)


def _restated(ran: SuiteResult, exit_code: int, stdout: str, stderr: str) -> SuiteResult:
    """Record the gate's verdict as the check's result and evidence.

    Returns:
        The coverage check's result, with its evidence beside the task's own.

    """
    evidence: Path = ran.evidence.with_name(f"{ran.evidence.stem}-gate.json")
    write_json(evidence, {"command": ran.command, "exit": exit_code, "stdout": stdout, "stderr": stderr})
    return SuiteResult(ran.command, exit_code, stdout, stderr, evidence)


def judged(ran: SuiteResult, tree: Path) -> SuiteResult:
    """Judge the coverage task's report against the threshold.

    Args:
        ran: The result of ``task coverage`` in the worktree.
        tree: The worktree the task ran in.

    Returns:
        The task's own result when it failed; when it passed, the same result for coverage at or above
        :data:`THRESHOLD`, a result with exit :data:`BELOW_EXIT` and the findings below it, or a passing
        result whose output begins with :data:`UNMEASURED` when the report is missing or unreadable.

    """
    if ran.exit_code != 0:
        return ran
    report: Path = tree / REPORT
    try:
        files: list[FileCoverage] = files_of(report)
    except (OSError, ET.ParseError, ValueError) as error:
        detail: str = (
            f"{UNMEASURED}: `task {COVERAGE_TASK}` exited 0 but wrote no readable Cobertura or JaCoCo XML report "
            f"at {REPORT}: {error}"
        )
        return _restated(ran, 0, f"{detail}\n{ran.stdout}", ran.stderr)
    total: float = percent(files)
    if total >= THRESHOLD:
        return ran
    return _restated(ran, BELOW_EXIT, _findings(REPORT, files, total), ran.stderr)
