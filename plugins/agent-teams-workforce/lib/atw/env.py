"""Every ``ATW_*`` variable the item process reads, typed.

This is the one plugin module that reads ``os.environ``. Each name is declared in
``skills/pipeline-contracts/schemas/driver-surface.schema.json``; the SDLC process sets them for
each item process it starts.
"""

from __future__ import annotations

import math
import os
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping


class Var(StrEnum):
    """The names of the item process's environment."""

    CONTROL_REPO = "ATW_CONTROL_REPO"
    PROJECT_ROOT = "ATW_PROJECT_ROOT"
    ARCH_PATH = "ATW_ARCH_PATH"
    DOCS_ROOT = "ATW_DOCS_ROOT"
    WORK_ROOT = "ATW_WORK_ROOT"
    STATE_DIR = "ATW_STATE_DIR"
    MATRIX = "ATW_MATRIX"
    LOG_DIR = "ATW_LOG_DIR"
    EXECUTION_START = "ATW_EXECUTION_START"
    LANE = "ATW_LANE"
    REPOS_ROOT = "ATW_REPOS_ROOT"
    AWS_PROFILE = "ATW_AWS_PROFILE"
    DEPLOY_ENV = "ATW_DEPLOY_ENV"
    PR_COMMAND = "ATW_PR_COMMAND"
    NAMING_COMMAND = "ATW_NAMING_COMMAND"
    DOCS_INDEX_COMMAND = "ATW_DOCS_INDEX_COMMAND"
    DESIGN_PACKAGES_DIR = "ATW_DESIGN_PACKAGES_DIR"
    ORCH_SESSIONS = "ATW_ORCH_SESSIONS"
    BD_TIMEOUT = "ATW_BD_TIMEOUT"
    SESSION_IDLE = "ATW_SESSION_IDLE"
    SESSION_LIMIT = "ATW_SESSION_LIMIT"
    SUBAGENT_IDLE = "ATW_SUBAGENT_IDLE"
    HEARTBEAT = "ATW_HEARTBEAT"
    SUITE_TIMEOUT = "ATW_SUITE_TIMEOUT"
    GIT_TIMEOUT = "ATW_GIT_TIMEOUT"
    GIT_COMMIT_TIMEOUT = "ATW_GIT_COMMIT_TIMEOUT"
    REPO_CREATE_TIMEOUT = "ATW_REPO_CREATE_TIMEOUT"
    ARCH_LOCK_WAIT = "ATW_ARCH_LOCK_WAIT"
    GIT_LOCK_WAIT = "ATW_GIT_LOCK_WAIT"
    BUILT_VERSION_LOCK_WAIT = "ATW_BUILT_VERSION_LOCK_WAIT"
    MATRIX_ROLE = "ATW_MATRIX_ROLE"


DEFAULT_SECONDS: Final[Mapping[Var, float]] = {
    Var.BD_TIMEOUT: 180.0,
    Var.SESSION_IDLE: 1800.0,
    Var.SESSION_LIMIT: 7200.0,
    Var.SUBAGENT_IDLE: 300.0,
    Var.HEARTBEAT: 60.0,
    Var.SUITE_TIMEOUT: 1800.0,
    Var.GIT_TIMEOUT: 120.0,
    Var.GIT_COMMIT_TIMEOUT: 600.0,
    Var.REPO_CREATE_TIMEOUT: 3600.0,
    Var.ARCH_LOCK_WAIT: 120.0,
    Var.GIT_LOCK_WAIT: 120.0,
    Var.BUILT_VERSION_LOCK_WAIT: 3600.0,
}
DEFAULT_ORCH_SESSIONS: Final = 4


class EnvironmentVariableError(LookupError):
    """A required variable is unset or a value does not parse."""


def get(var: Var, environ: Mapping[str, str] | None = None) -> str | None:
    """Read one variable.

    Args:
        var: The variable.
        environ: The environment to read; the process environment when None.

    Returns:
        The stripped value, or None when it is unset or blank.

    """
    source: Mapping[str, str] = os.environ if environ is None else environ
    value: str = source.get(var.value, "").strip()
    return value or None


def required(var: Var, environ: Mapping[str, str] | None = None) -> str:
    """Read one variable that must be set.

    Args:
        var: The variable.
        environ: The environment to read; the process environment when None.

    Returns:
        The stripped value.

    Raises:
        EnvironmentVariableError: The variable is unset or blank.

    """
    value: str | None = get(var, environ)
    if value is None:
        message: str = f"{var.value} is not set"
        raise EnvironmentVariableError(message)
    return value


def path(var: Var, environ: Mapping[str, str] | None = None) -> Path:
    """Read one variable that must be set, as a path.

    Args:
        var: The variable.
        environ: The environment to read; the process environment when None.

    Returns:
        The value as a path.

    """
    return Path(required(var, environ))


def seconds(var: Var, environ: Mapping[str, str] | None = None) -> float:
    """Read a number of seconds.

    Args:
        var: The variable; it must have an entry in DEFAULT_SECONDS.
        environ: The environment to read; the process environment when None.

    Returns:
        The positive, finite value, or the variable's default when it is unset.

    Raises:
        EnvironmentVariableError: The value is not a positive finite number.

    """
    raw: str | None = get(var, environ)
    if raw is None:
        return DEFAULT_SECONDS[var]
    try:
        value: float = float(raw)
    except ValueError as error:
        message: str = f"{var.value}={raw!r} is not a number of seconds"
        raise EnvironmentVariableError(message) from error
    if not math.isfinite(value) or value <= 0:
        message = f"{var.value}={raw!r} must be positive and finite"
        raise EnvironmentVariableError(message)
    return value


def orch_sessions(environ: Mapping[str, str] | None = None) -> int:
    """Read how many agent sessions one item process runs at once (``ATW_ORCH_SESSIONS``).

    Args:
        environ: The environment to read; the process environment when None.

    Returns:
        The positive count, 4 when it is unset.

    Raises:
        EnvironmentVariableError: The value is not a positive integer.

    """
    raw: str | None = get(Var.ORCH_SESSIONS, environ)
    if raw is None:
        return DEFAULT_ORCH_SESSIONS
    if not raw.isdigit() or int(raw) < 1:
        message: str = f"{Var.ORCH_SESSIONS.value}={raw!r} must be a positive integer"
        raise EnvironmentVariableError(message)
    return int(raw)
