"""Bring the tools on this machine to the central version file: `polyrepo versions-tools`.

Every row with an `install` command is a tool or language toolchain installed on the owner's
machine. A language row wants its capped `selected` version, any other row its `latest`. The
row's `version_command` prints what is installed; when that does not match, the `install` command
runs. Both commands run in the user's login shell, so shell functions such as `nvm` work, and a
`{version}` in them is the wanted version. A row with a `family` (for example `maven` for Java)
is skipped when no fleet repository builds that Lambda runtime family.
"""

from __future__ import annotations

import dataclasses
import os
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the rows' own commands with a list argv
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable

    from versions_spec import Entry, LambdaRuntimeFamily, VersionsSpec

LANGUAGE: Final = "language"
VERSION: Final = re.compile(r"\d+(?:\.\d+)+|\d+")
PLACEHOLDER: Final = "{version}"
MARKER: Final = "__polyrepo_versions_tools__"
"""Printed before a row's command, so the shell's own start-up output is not read as its version."""
DEFAULT_SHELL: Final = "/bin/zsh"
COMMAND_TIMEOUT: Final = 1800


@dataclasses.dataclass(frozen=True)
class ToolState:
    """One row's installed and wanted versions, and what versions-tools did about it."""

    name: str
    wanted: str
    installed: str | None
    action: str
    detail: str = ""


def wanted_version(entry: Entry) -> str | None:
    """Name the version a row wants on this machine.

    Returns:
        `selected` for a language row, `latest` for any other, or None when the resolver has not filled it in.

    """
    return entry.selected if entry.ecosystem == LANGUAGE else entry.latest


def _shell(command: str, version: str) -> subprocess.CompletedProcess[str]:
    """Run a row's command in the user's login shell with `{version}` filled in.

    Returns:
        The completed process; a timeout comes back as returncode 124.

    """
    shell = os.environ.get("SHELL") or DEFAULT_SHELL
    argv = [shell, "-lic", f"printf '%s\\n' {MARKER}; {command.replace(PLACEHOLDER, version)} 2>&1"]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False)  # ruff: ignore[subprocess-without-shell-equals-true] - list argv
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(argv, 124, "", f"timed out after {exc.timeout} seconds")


def installed_version(entry: Entry, wanted: str) -> str | None:
    """Read the installed version with the row's `version_command`.

    Returns:
        The first version number it prints, or None when it fails or prints none.

    """
    if entry.version_command is None:
        return None
    cp = _shell(entry.version_command, wanted)
    output = cp.stdout.split(MARKER, 1)[-1]
    match = VERSION.search(output) if cp.returncode == 0 else None
    return match.group(0) if match else None


def matches(installed: str | None, wanted: str) -> bool:
    """Say whether the installed version is the wanted one, or a patch of the wanted language version.

    Returns:
        True when `installed` equals `wanted` or starts with `wanted` and a dot.

    """
    bare = wanted.removeprefix("v")
    return installed is not None and (installed == bare or installed.startswith(f"{bare}."))


def _last_line(cp: subprocess.CompletedProcess[str]) -> str:
    lines = [line for line in cp.stdout.split(MARKER, 1)[-1].splitlines() if line.strip()]
    return lines[-1].strip() if lines else f"exit {cp.returncode}"


def _skipped(entry: Entry, wanted: str | None, families: frozenset[LambdaRuntimeFamily]) -> ToolState | None:
    """Say why a row is not checked: not resolved yet, or its family is built by no repository.

    Returns:
        The row's state, or None when it is checked.

    """
    if wanted is None:
        return ToolState(entry.name, "", None, "unresolved", "run versions-resolve")
    if entry.family is not None and entry.family not in families:
        return ToolState(entry.name, wanted, None, "not-needed", f"no repository builds {entry.family.value}")
    return None


def tool_state(entry: Entry, families: frozenset[LambdaRuntimeFamily], *, write: bool) -> ToolState | None:
    """Check one row and, when writing, install the wanted version.

    Returns:
        The row's state, or None for a row with no `install` command.

    """
    wanted = wanted_version(entry)
    if entry.install is None:
        return None
    skipped = _skipped(entry, wanted, families)
    if skipped is not None or wanted is None:
        return skipped
    installed = installed_version(entry, wanted)
    if matches(installed, wanted):
        return ToolState(entry.name, wanted, installed, "current")
    if not write:
        return ToolState(entry.name, wanted, installed, "out-of-date")
    cp = _shell(entry.install, wanted)
    if cp.returncode != 0:
        return ToolState(entry.name, wanted, installed, "failed", _last_line(cp))
    return ToolState(entry.name, wanted, installed, "installed", entry.install.replace(PLACEHOLDER, wanted))


def tool_states(spec: VersionsSpec, families: Iterable[LambdaRuntimeFamily], *, write: bool) -> list[ToolState]:
    """Check every row with an `install` command, installing in order when writing.

    Returns:
        One state per such row.

    """
    built = frozenset(families)
    states = (tool_state(entry, built, write=write) for entry in spec.entries)
    return [state for state in states if state is not None]
