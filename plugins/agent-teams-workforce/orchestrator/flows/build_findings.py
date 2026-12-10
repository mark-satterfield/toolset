"""Read the findings of a check or of the commit hooks as records, and write their complete list.

One parser serves every place the build or the deploy lane hands check findings to a fixer: the
deterministic checks of a passing suite (``build_checks``: ``task lint``, ``pre-commit run``, CDK
synth and the template check), the commit hooks of a checkpoint (``build_hooks``) and the deploy
fixer's commit (``story_deploy_fix``). Each finding is a :class:`Finding`
``{source, file, line, rule, message}``: ``source`` is the hook id, or the check (the runner's
``== <check> ==`` section when it prints one). The complete list goes to a JSON file
(:func:`write`) that the fixer's request names, so no finding is trimmed away.

The recognized formats are Ruff (full and concise), mypy and every ``file:line: error: message
[code]`` tool, tsc, ESLint (stylish), ShellCheck (tty and gcc), the cdk-nag, cfn-lint and EC2
security group report lines of ``.code-checks``, Ruff format and Prettier, and pre-commit's large-file hook. A
failed hook block or check section with no line in a recognized format gives one finding per
reported line, with no rule.

A round of fixing makes progress when it shrinks the set of finding keys (:func:`keys`,
:func:`shrank`); the key leaves out the line number, which an edit above a finding moves.

A check or hook could not run (:func:`unrunnable`) when it exited with a status other than 0 or
1 (``task`` reports its command's status as ``exit status N``), or when its output shows a
traceback, a missing command or file, or an operating-system error while no finding carries a
rule: it reported nothing, so a fixer has nothing to fix.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core.io import JsonValue, json_object, write_json

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

FINDINGS_EXIT: Final = 1
"""The exit status of a checker that ran and reported findings."""
TASK_EXIT: Final = re.compile(r'^task: Failed to run task "[^"]+": exit status (\d+)\s*$', re.MULTILINE)
"""The Task CLI's report of its command's own exit status, which it replaces with its own."""
UNRUNNABLE: Final = re.compile(
    r"Traceback \(most recent call last\)|command not found|failed: \[Errno|No such file or directory"
    r"|^Executable `[^`]+` not found|^An (?:unexpected )?error has occurred: ",
    re.MULTILINE,
)
"""Output that shows a checker could not run, rather than that it found something."""
SECTION: Final = re.compile(r"^== (?P<check>.+?)(?: \(could not run\))? ==\s*$")
"""The ``.code-checks/run.py`` header of one check's output."""
HOOK_STATUS: Final = re.compile(r"^(?P<name>.*?)\.{3,}(?:\(no files to check\))?(?P<status>Passed|Failed|Skipped)\s*$")
"""pre-commit's status line of one hook."""
HOOK_ID: Final = re.compile(r"^- hook id: (\S+)\s*$")
HOOK_METADATA: Final = re.compile(
    r"^- (?:hook id|exit code|duration): |^- files were modified by this hook\s*$|^task: ",
)
"""pre-commit's notes on a failed hook, and the Task CLI's own lines, none of which is a finding."""
AUTO_FIXED: Final = "- files were modified by this hook"
"""pre-commit's note that a hook changed the files it checked, its only diagnostic when it fixed them itself."""
RUFF_HEADER: Final = re.compile(r"^(?P<rule>[A-Z]{1,4}\d{1,4}|[a-z][a-z0-9]*(?:-[a-z0-9]+)+):? (?P<message>.+)$")
RUFF_LOCATION: Final = re.compile(r"^\s*-->\s*(?P<file>[^:\s]+):(?P<line>\d+)(?::\d+)?\s*$")
LOCATED_RULE: Final = re.compile(
    r"^(?P<file>[^\s:()]+):(?P<line>\d+):(?:\d+:)?\s*(?P<rule>[A-Z]{1,4}\d{1,4})\b:?\s+(?P<message>.+)$",
)
COMPILER: Final = re.compile(
    r"^(?P<file>[^\s:()]+):(?P<line>\d+):(?:\d+:)?\s*(?:error|warning):\s*(?P<message>.*?)"
    r"(?:\s+\[(?P<rule>[A-Za-z0-9-]+)\])?\s*$",
)
TSC: Final = re.compile(
    r"^(?P<file>\S.*?)(?:\((?P<line>\d+),\d+\):|:(?P<pretty>\d+):\d+ -) (?:error|warning) "
    r"(?P<rule>TS\d+): (?P<message>.+)$",
)
ESLINT_FILE: Final = re.compile(r"^(?P<file>\S+\.[cm]?[jt]sx?)\s*$")
ESLINT_ENTRY: Final = re.compile(r"^\s+(?P<line>\d+):\d+\s+(?:error|warning)\s+(?P<message>.+?)\s{2,}(?P<rule>\S+)\s*$")
SHELLCHECK_FILE: Final = re.compile(r"^In (?P<file>.+) line (?P<line>\d+):\s*$")
SHELLCHECK_ENTRY: Final = re.compile(r"\^[-^]*\s(?P<rule>SC\d{4})\s*(?:\([a-z]+\))?:\s*(?P<message>.+)$")
CDK_NAG: Final = re.compile(r"^(?P<file>[^:\s]+): (?:ERROR|WARN|WARNING|INFO) (?P<rule>\S+) (?P<message>\S+: .+)$")
CFN_LINT: Final = re.compile(r"^(?:[^:\s]+: )?(?P<file>[^:\s]+): cfn-lint (?P<rule>[EWI]\d+) at (?P<message>.+)$")
SECURITY_GROUP: Final = re.compile(
    r"^(?:[^:\s]+: )?(?P<file>\S+\.template\.json): (?P<message>\S+ \(AWS::EC2::\S+\) .+)$",
)
SECURITY_GROUP_RULE: Final = "ec2-description"
FORMATTED: Final = re.compile(
    r"^(?:Would reformat|unformatted): (?P<file>\S+)\s*$|^\[warn\] (?P<warned>[^\s\[]\S*)\s*$",
)
FORMAT_RULE: Final = "format"
LARGE_FILE: Final = re.compile(r"^(?P<file>\S+) \((?P<size>\d+) KB\) exceeds (?P<limit>\d+) KB\.?\s*$")
LARGE_FILE_RULE: Final = "check-added-large-files"
SINGLE_LINE_PATTERNS: Final = (LOCATED_RULE, COMPILER, TSC, CDK_NAG, CFN_LINT)
"""The single-line formats whose line carries the file, the line or the rule, and the message."""


@dataclass(frozen=True, slots=True)
class Finding:
    """One finding of a check or hook: where it is, which rule and what it says."""

    source: str
    """The hook id, or the check that reported it."""
    file: str | None
    line: int | None
    rule: str | None
    message: str

    def key(self) -> str:
        """Identify the finding across rounds, leaving out the line an edit above it moves.

        Returns:
            ``source|file|rule|message``.

        """
        return "|".join((self.source, self.file or "", self.rule or "", self.message))

    def text(self) -> str:
        """State the finding as one line.

        Returns:
            ``<source>: <file>:<line>: <rule> <message>``, leaving out what is unknown.

        """
        place: str = "".join((
            f"{self.file}:" if self.file else "",
            f"{self.line}:" if self.file and self.line is not None else "",
        ))
        return " ".join(part for part in (f"{self.source}:", place, self.rule or "", self.message) if part)

    def document(self) -> dict[str, JsonValue]:
        """Record the finding.

        Returns:
            ``{source, file, line, rule, message}``.

        """
        return {"source": self.source, "file": self.file, "line": self.line, "rule": self.rule, "message": self.message}


@dataclass(frozen=True, slots=True)
class HookBlock:
    """The output of one hook pre-commit reported as failed."""

    hook: str
    lines: tuple[str, ...]

    @property
    def auto_fixed(self) -> bool:
        """Tell whether the hook only changed the files it checked.

        Returns:
            True when the block notes that the hook modified files and reports no finding that names a
            rule: what else it prints (``Fixing <file>``, a count of fixed files) only says what it changed.

        """
        stated: list[str] = [line.strip() for line in self.lines]
        return AUTO_FIXED in stated and not [found for found in parse(self.hook, self.lines) if found.rule]


def _single(source: str, line: str) -> Finding | None:
    """Read one line in a single-line format.

    Returns:
        The finding, or None when the line is in none of them.

    """
    for pattern in SINGLE_LINE_PATTERNS:
        found: re.Match[str] | None = pattern.match(line)
        if found is None:
            continue
        groups: dict[str, str | None] = found.groupdict()
        number: str | None = groups.get("line") or groups.get("pretty")
        located: int | None = int(number) if number else None
        return Finding(source, groups["file"], located, groups.get("rule"), groups["message"] or "")
    return _whole_file(source, line)


def _whole_file(source: str, line: str) -> Finding | None:
    """Read a line that reports a whole file: unformatted, a refused security group text, or too large.

    Returns:
        The finding, or None.

    """
    formatted: re.Match[str] | None = FORMATTED.match(line)
    if formatted is not None:
        return Finding(source, formatted["file"] or formatted["warned"], None, FORMAT_RULE, "is not formatted")
    described: re.Match[str] | None = SECURITY_GROUP.match(line)
    if described is not None:
        return Finding(source, described["file"], None, SECURITY_GROUP_RULE, described["message"])
    large: re.Match[str] | None = LARGE_FILE.match(line)
    if large is not None:
        message: str = f"is {large['size']} KB, over the {large['limit']} KB limit"
        return Finding(source, large["file"], None, LARGE_FILE_RULE, message)
    return None


def _ruff_full(source: str, lines: Sequence[str]) -> Iterator[Finding]:
    """Read Ruff's full format, whose rule line is followed by a ``--> file:line:column`` line.

    Yields:
        Each finding in the order reported.

    """
    header: re.Match[str] | None = None
    for line in lines:
        location: re.Match[str] | None = RUFF_LOCATION.match(line)
        if location is not None and header is not None:
            yield Finding(source, location["file"], int(location["line"]), header["rule"], header["message"])
        header = None if location is not None else RUFF_HEADER.match(line.strip()) or header


def _place(named: re.Match[str]) -> tuple[str, int | None]:
    """Read the file, and for ShellCheck the line, that a file header names.

    Returns:
        The file and the line, if any.

    """
    number: str | None = named.groupdict().get("line")
    return named["file"], int(number) if number else None


def _under_file(source: str, lines: Sequence[str]) -> Iterator[Finding]:
    """Read the formats that name the file on a header line: ESLint stylish and ShellCheck tty.

    Yields:
        Each finding in the order reported.

    """
    place: tuple[str, int | None] | None = None
    for line in lines:
        named: re.Match[str] | None = ESLINT_FILE.match(line) or SHELLCHECK_FILE.match(line)
        place = _place(named) if named is not None else place
        entry: re.Match[str] | None = ESLINT_ENTRY.match(line) or SHELLCHECK_ENTRY.search(line)
        if entry is not None and place is not None:
            number: str | None = entry.groupdict().get("line")
            line_number: int | None = int(number) if number else place[1]
            yield Finding(source, place[0], line_number, entry["rule"], entry["message"].strip())


def parse(source: str, lines: Sequence[str]) -> tuple[Finding, ...]:
    """Read the findings of one check's or hook's output.

    Args:
        source: The hook id or check the output belongs to.
        lines: Its output lines.

    Returns:
        Each finding once, in the order reported; one finding per reported line, with no rule,
        when no line is in a recognized format.

    """
    reported: list[str] = [line.rstrip() for line in lines if line.strip() and not HOOK_METADATA.match(line.strip())]
    single: list[Finding] = [read for line in reported if (read := _single(source, line.strip())) is not None]
    located: list[Finding] = [*single, *_ruff_full(source, reported), *_under_file(source, reported)]
    if located:
        return tuple(dict.fromkeys(located))
    return tuple(dict.fromkeys(Finding(source, None, None, None, line.strip()) for line in reported))


def sections(check: str, output: str) -> list[tuple[str, list[str]]]:
    """Split a check's output into the sections of the checks it ran.

    Args:
        check: The check, the source of output before any section header.
        output: Its combined output.

    Returns:
        Each check's name and lines, in order: ``.code-checks/run.py`` prints ``== <check> ==``
        before each one; output with no header is one section named ``check``.

    """
    found: list[tuple[str, list[str]]] = [(check, [])]
    for line in output.splitlines():
        header: re.Match[str] | None = SECTION.match(line)
        found.extend([(header["check"], [])] if header is not None else [])
        found[-1][1].extend([] if header is not None else [line])
    return [(name, lines) for name, lines in found if any(line.strip() for line in lines)]


def parse_check(check: str, output: str) -> tuple[Finding, ...]:
    """Read the findings of a check's output, section by section.

    Args:
        check: The check that ran (for example ``lint`` or ``cdk-synth``).
        output: Its combined output.

    Returns:
        Every finding.

    """
    return tuple(found for name, lines in sections(check, output) for found in parse(name, lines))


def failed_hooks(output: str) -> list[HookBlock]:
    """Split pre-commit's output into the blocks of the hooks that failed.

    Args:
        output: The commit's or ``pre-commit run``'s combined output.

    Returns:
        One block per failed hook, from its status line to the next status line, with its
        non-blank lines; the hook is its ``- hook id:`` line, else its status line's name.

    """
    blocks: list[tuple[str, list[str]]] = []
    inside: bool = False
    for line in output.splitlines():
        status: re.Match[str] | None = HOOK_STATUS.search(line)
        if status is not None:
            inside = status["status"] == "Failed"
            blocks.extend([(status["name"].strip(), [])] if inside else [])
            continue
        if inside and line.strip():
            blocks[-1][1].append(line.rstrip())
    return [HookBlock(_hook_id(name, lines), tuple(lines)) for name, lines in blocks]


def _hook_id(name: str, lines: Sequence[str]) -> str:
    """Name a failed hook by its id, else by its status line's name.

    Returns:
        The hook id.

    """
    return next((found[1] for line in lines if (found := HOOK_ID.match(line.strip()))), name)


def parse_hooks(output: str) -> tuple[Finding, ...]:
    """Read the findings of every failed hook in pre-commit's output.

    Args:
        output: The commit's or ``pre-commit run``'s combined output.

    Returns:
        Every finding, its source the hook id.

    """
    return tuple(found for block in failed_hooks(output) for found in parse(block.hook, block.lines))


def output_of(evidence: Path) -> str:
    """Read a command's combined output from its evidence file.

    Args:
        evidence: The command evidence JSON (``stdout`` and ``stderr``).

    Returns:
        Standard output, then standard error. An unreadable file propagates its ``OSError``, and
        one that is not a JSON object its ``ValueError``.

    """
    recorded: dict[str, JsonValue] = json_object(json.loads(evidence.read_text(encoding="utf-8")))
    return f"{recorded.get('stdout') or ''}\n{recorded.get('stderr') or ''}"


def exit_status(exit_code: int, output: str) -> int:
    """Name the checker's own exit status, which the Task CLI replaces with its own.

    Returns:
        The status ``task`` reports as ``exit status N``, else the command's exit status.

    """
    reported: re.Match[str] | None = TASK_EXIT.search(output)
    return int(reported[1]) if reported is not None else exit_code


def unrunnable(exit_code: int, output: str, findings: Sequence[Finding]) -> bool:
    """Tell whether a failing check or hook could not run, so it reported no finding.

    Args:
        exit_code: The command's exit status.
        output: Its combined output.
        findings: What :func:`parse_check` or :func:`parse` read from it.

    Returns:
        True for an exit status other than 0 or 1, and for a traceback, a missing command or
        file, or an operating-system error in output where no finding carries a rule.

    """
    if exit_status(exit_code, output) not in {0, FINDINGS_EXIT}:
        return True
    return UNRUNNABLE.search(output) is not None and not any(found.rule for found in findings)


def keys(findings: Sequence[Finding]) -> list[str]:
    """Identify a set of findings for comparison between rounds.

    Returns:
        The sorted distinct keys.

    """
    return sorted({found.key() for found in findings})


def shrank(previous: Sequence[str], current: Sequence[str]) -> bool:
    """Tell whether a round of fixing made progress.

    Args:
        previous: The keys of the findings before the round.
        current: The keys after it.

    Returns:
        True when fewer distinct findings remain.

    """
    return len(set(current)) < len(set(previous))


def write(path: Path, findings: Sequence[Finding], evidence: str) -> Path:
    """Write the complete list of findings for a fixer to read.

    Args:
        path: The file to write.
        findings: Every finding.
        evidence: The command evidence they were read from.

    Returns:
        The file: ``{evidence, count, findings: [{source, file, line, rule, message}]}``.

    """
    path.parent.mkdir(parents=True, exist_ok=True)
    listed: list[JsonValue] = [found.document() for found in findings]
    write_json(path, {"evidence": evidence, "count": len(findings), "findings": listed})
    return path


def read(path: Path) -> tuple[Finding, ...]:
    """Read the findings a findings file (:func:`write`) lists.

    Args:
        path: The findings file.

    Returns:
        Its findings. An unreadable file propagates its ``OSError``, and one that is not a findings
        list its ``ValueError`` or ``TypeError``.

    """
    document: dict[str, JsonValue] = json_object(json.loads(path.read_text(encoding="utf-8")))
    return tuple(
        Finding(
            check_type(entry["source"], str),
            check_type(entry["file"], str | None),
            check_type(entry["line"], int | None),
            check_type(entry["rule"], str | None),
            check_type(entry["message"], str),
        )
        for entry in (json_object(item) for item in check_type(document["findings"], list[JsonValue]))
    )


def listing(findings: Sequence[Finding]) -> str:
    """State the findings one per line, as a held Task's finding names them.

    Returns:
        One line per finding.

    """
    return "\n".join(found.text() for found in findings)
