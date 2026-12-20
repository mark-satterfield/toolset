"""The one way the SDLC process and the plugin run an external command: :func:`run_command`."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import shlex
import signal
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw.log import DETAIL_ATTR, TRACE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

STREAM_LIMIT: Final = 16 * 1024 * 1024

_log: Final = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandResult:
    """What one external command did."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool

    @property
    def ok(self) -> bool:
        """Report whether the command exited 0 and was not killed."""
        return self.returncode == 0 and not self.timed_out


def _kill_group(pid: int, killed: list[bool]) -> None:
    killed.append(True)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        killed.pop()  # the group ended before the deadline


def _log_result(result: CommandResult, command_line: str, ok_codes: frozenset[int]) -> None:
    _log.debug("%s exited %d in %.2fs", command_line, result.returncode, result.seconds)
    if result.returncode in ok_codes and not result.timed_out:
        if result.stdout or result.stderr:
            _log.log(TRACE, "output of %s\nstdout:\n%s\nstderr:\n%s", command_line, result.stdout, result.stderr)
        return
    cause: str = "timed out" if result.timed_out else f"failed (exit {result.returncode})"
    _log.error(
        "%s %s\nstdout:\n%s\nstderr:\n%s",
        command_line,
        cause,
        result.stdout,
        result.stderr,
        extra={DETAIL_ATTR: f"{command_line} {cause}"},
    )


async def run_command(  # ruff: ignore[too-many-parameters] - every keyword is one documented control of the command
    argv: Sequence[str],
    *,
    time_limit: float,
    cwd: Path | None = None,
    environ: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    ok_codes: frozenset[int] = frozenset({0}),
) -> CommandResult:
    """Run one external command as an asyncio subprocess in a process group of its own.

    The command line is logged at DEBUG with its exit code and duration. Output is logged at TRACE
    when the exit code is in ``ok_codes``, and otherwise as an ERROR record carrying both outputs
    whole, marked as detail. The whole process group is killed at ``time_limit``.

    Args:
        argv: The command and its arguments.
        time_limit: Seconds before the group is killed.
        cwd: Working directory.
        environ: The full environment; the inherited one when None.
        stdin: Bytes fed to the command's stdin; none when None.
        ok_codes: Exit codes that are not a failure.

    Returns:
        The command's result; a command that cannot start has exit code 127 and the OS error as stderr.

    Raises:
        ValueError: ``argv`` is empty or ``time_limit`` is not positive.
        CancelledError: The awaiting task was cancelled; the group is killed first.

    """
    if not argv or time_limit <= 0:
        message: str = f"run_command needs a command and a positive time limit, got {list(argv)!r} and {time_limit}"
        raise ValueError(message)
    command_line: str = shlex.join(argv)
    started: float = time.monotonic()
    killed: list[bool] = []
    try:
        process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=None if environ is None else dict(environ),
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=STREAM_LIMIT,
        )
    except OSError as error:
        result: CommandResult = CommandResult(tuple(argv), 127, "", str(error), time.monotonic() - started, False)
        _log_result(result, command_line, ok_codes)
        return result
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    deadline: asyncio.TimerHandle = loop.call_later(
        time_limit,
        _kill_group,
        process.pid,
        killed,
        context=contextvars.copy_context(),
    )
    try:
        out, err = await process.communicate(stdin)
    except asyncio.CancelledError:
        _kill_group(process.pid, killed)
        raise
    finally:
        deadline.cancel()
    result = CommandResult(
        tuple(argv),
        process.returncode if process.returncode is not None else -1,
        out.decode(errors="replace"),
        err.decode(errors="replace"),
        time.monotonic() - started,
        bool(killed),
    )
    _log_result(result, command_line, ok_codes)
    return result
