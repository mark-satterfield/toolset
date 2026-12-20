"""The SDLC process's log writer: one object on the main loop that appends to the run log and the terminal.

Entries arrive from any thread through :meth:`LogWriter.submit` (``call_soon_threadsafe`` onto the
main loop). The writer numbers the file lines as entries arrive, collects them, and every 0.2
seconds appends the batch to the file and the terminal on the one-worker ``file_io`` executor, so a
slow disk never delays a loop. A detail entry (a failed command's output) is shown on the terminal
as one line naming the file lines that hold it.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, TextIO

if TYPE_CHECKING:
    import contextvars
    from concurrent.futures import Executor
    from pathlib import Path

FLUSH_DELAY: Final = 0.2


@dataclass(frozen=True)
class LogEntry:
    """One record: its eight fields, its message split into lines, and its detail summary."""

    levelno: int
    execution_start: str
    lane: str
    item: str
    time: str
    level: str
    phase: str
    step: str
    messages: tuple[str, ...]
    detail: str | None = None

    @property
    def prefix(self) -> str:
        """The first seven fields joined with the separator, ending in it."""
        return (
            f"{self.execution_start} | {self.lane} | {self.item} | {self.time} | {self.level} | "
            f"{self.phase} | {self.step} | "
        )

    def lines(self) -> list[str]:
        """Return one formatted line per message line.

        Returns:
            The lines, without line endings.

        """
        prefix: str = self.prefix
        return [f"{prefix}{message}" for message in self.messages]


@dataclass
class _Batch:
    file_lines: list[str] = field(default_factory=list)
    terminal_lines: list[str] = field(default_factory=list)


class LogWriter:
    """Collect entries on the main loop and append them to the run log file and the terminal."""

    def __init__(  # ruff: ignore[too-many-parameters] - each argument is one fixed part of the writer
        self,
        loop: asyncio.AbstractEventLoop,
        context: contextvars.Context,
        executor: Executor,
        *,
        log_file: Path,
        file_level: int,
        terminal_level: int,
        terminal: TextIO | None = None,
    ) -> None:
        """Bind the main loop, its context, the file_io executor, the file and the two levels."""
        self.loop: asyncio.AbstractEventLoop = loop
        self.context: contextvars.Context = context
        self.executor: Executor = executor
        self.log_file: Path = log_file
        self.file_level: int = file_level
        self.terminal_level: int = terminal_level
        self.terminal: TextIO = terminal if terminal is not None else sys.stdout
        self.file_line_count: int = 0
        self.pending: _Batch = _Batch()
        self.timer: asyncio.TimerHandle | None = None
        self.writes: set[asyncio.Future[None]] = set()

    def submit(self, entry: LogEntry) -> None:
        """Hand an entry to the writer from any thread."""
        self.loop.call_soon_threadsafe(self.write, entry, context=self.context)

    def write(self, entry: LogEntry) -> None:
        """Accept an entry on the main loop: number its file lines and arm the flush timer."""
        lines: list[str] = entry.lines()
        in_file: bool = entry.levelno >= self.file_level
        first_line: int = self.file_line_count + 1
        if in_file:
            self.pending.file_lines.extend(lines)
            self.file_line_count += len(lines)
        if entry.levelno >= self.terminal_level:
            self.pending.terminal_lines.extend(self._terminal_lines(entry, lines, in_file=in_file, first=first_line))
        if self.timer is None:
            self.timer = self.loop.call_later(FLUSH_DELAY, self._on_timer, context=self.context)

    def _terminal_lines(self, entry: LogEntry, lines: list[str], *, in_file: bool, first: int) -> list[str]:
        if entry.detail is None or not in_file:
            return lines
        last: int = first + len(lines) - 1
        return [f"{entry.prefix}{entry.detail}; output: {self.log_file} lines {first}-{last}"]

    def _on_timer(self) -> None:
        self.timer = None
        future: asyncio.Future[None] = self._start_flush()
        future.add_done_callback(self._on_flushed, context=self.context)

    def _start_flush(self) -> asyncio.Future[None]:
        batch: _Batch = self.pending
        self.pending = _Batch()
        future: asyncio.Future[None] = self.loop.run_in_executor(self.executor, self._append, batch)
        self.writes.add(future)
        future.add_done_callback(self.writes.discard, context=self.context)
        return future

    def _on_flushed(self, future: asyncio.Future[None]) -> None:
        error: BaseException | None = future.exception()
        if error is not None:
            sys.stderr.write(f"log writer could not write {self.log_file}: {error}\n")

    def _append(self, batch: _Batch) -> None:
        if batch.file_lines:
            with self.log_file.open("a", encoding="utf-8") as handle:
                handle.write("".join(f"{line}\n" for line in batch.file_lines))
        if batch.terminal_lines:
            self.terminal.write("".join(f"{line}\n" for line in batch.terminal_lines))
            self.terminal.flush()

    async def flush(self) -> None:
        """Write everything collected so far and wait for every write in flight."""
        queued: asyncio.Future[None] = self.loop.create_future()
        self.loop.call_soon(queued.set_result, None, context=self.context)
        await queued  # every entry submitted before this call has now been written
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self._start_flush()
        await asyncio.gather(*self.writes)
