"""Test 8: a failed command's whole output is in the log file; the terminal shows one line."""

from __future__ import annotations

import asyncio
import contextvars
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Final

from atw.command import CommandResult, run_command
from atw.log import TRACE, setup_sdlc_logging
from atw.log_writer import LogWriter

if TYPE_CHECKING:
    from pathlib import Path

EXECUTION_START: Final = "2026-12-17T14:30:05Z"
FAILING_COMMAND: Final = ("sh", "-c", "echo to-stdout; echo to-stderr >&2; exit 3")


async def _run(log_file: Path, terminal: io.StringIO) -> CommandResult:
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=1) as executor:
        writer: LogWriter = LogWriter(
            loop,
            contextvars.copy_context(),
            executor,
            log_file=log_file,
            file_level=TRACE,
            terminal_level=logging.INFO,
            terminal=terminal,
        )
        setup_sdlc_logging(writer, EXECUTION_START)
        result: CommandResult = await run_command(FAILING_COMMAND, time_limit=10)
        await writer.flush()
    return result


def test_run_command_failure(tmp_path: Path) -> None:
    """Exit 3: both outputs are ERROR lines in the file; the terminal has one summary line."""
    root: logging.Logger = logging.getLogger()
    saved: list[logging.Handler] = list(root.handlers)
    terminal: io.StringIO = io.StringIO()
    log_file: Path = tmp_path / "run.log"
    try:
        result: CommandResult = asyncio.run(_run(log_file, terminal))
    finally:
        root.handlers = saved
    assert result.returncode == 3
    assert not result.ok
    file_lines: list[str] = log_file.read_text(encoding="utf-8").splitlines()
    error_lines: list[str] = [line for line in file_lines if " | ERROR | " in line]
    assert any(line.endswith(" | to-stdout") for line in error_lines)
    assert any(line.endswith(" | to-stderr") for line in error_lines)
    assert any(" | DEBUG | " in line and "exited 3" in line for line in file_lines)
    terminal_lines: list[str] = terminal.getvalue().splitlines()
    assert len(terminal_lines) == 1
    assert "failed (exit 3); output: " in terminal_lines[0]
    assert str(log_file) in terminal_lines[0]
