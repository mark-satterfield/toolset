"""Logging for the SDLC process and the item process: eight fields, one format, one command runner.

Every record carries Execution Start, Lane, Item, Time, Level, Phase, Step and Message. Lane,
Item, Phase and Step come from context variables, so each event-loop callback and task logs the
fields of the context it runs in. In the SDLC process the handler hands each formatted entry to
the log writer on the main loop (:class:`atw.log_writer.LogWriter`); in the item process it writes
the entry as a JSON ``log`` event on stdout (:class:`JsonEventSink`), or, run by hand, renders it
to stderr (:class:`StreamSink`).
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, NamedTuple, Protocol, TextIO

from atw import env
from atw.log_writer import LogEntry, LogWriter

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

__all__ = [
    "TRACE",
    "LogEntry",
    "LogWriter",
    "LoopThread",
    "child_context",
    "log_scope",
    "setup_item_logging",
    "setup_sdlc_logging",
    "start_loop_thread",
]

TRACE: Final = 5
logging.addLevelName(TRACE, "TRACE")
NONE: Final = "-"
DEFAULT_LANE: Final = "sdlc"
LEVEL_NAMES: Final[Mapping[str, int]] = {
    "TRACE": TRACE,
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}
DETAIL_ATTR: Final = "atw_detail"
PHASE_ATTR: Final = "atw_phase"
STEP_ATTR: Final = "atw_step"
TIME_ATTR: Final = "atw_time"

LANE: Final[contextvars.ContextVar[str]] = contextvars.ContextVar("atw_lane", default=DEFAULT_LANE)
ITEM: Final[contextvars.ContextVar[str]] = contextvars.ContextVar("atw_item", default=NONE)
PHASE: Final[contextvars.ContextVar[str]] = contextvars.ContextVar("atw_phase", default=NONE)
STEP: Final[contextvars.ContextVar[str]] = contextvars.ContextVar("atw_step", default=NONE)
FIELDS: Final[Mapping[str, contextvars.ContextVar[str]]] = {"lane": LANE, "item": ITEM, "phase": PHASE, "step": STEP}


def utc_stamp(moment: datetime, *, millis: bool) -> str:
    """Format a moment as UTC ISO 8601 ending in Z.

    Args:
        moment: The moment.
        millis: Whether to keep millisecond precision.

    Returns:
        The formatted time.

    """
    spec: str = "milliseconds" if millis else "seconds"
    return moment.astimezone(UTC).isoformat(timespec=spec).replace("+00:00", "Z")


def _set_fields(fields: Mapping[str, str]) -> None:
    unknown: set[str] = set(fields) - set(FIELDS)
    if unknown:
        message: str = f"unknown log fields: {sorted(unknown)}"
        raise ValueError(message)
    for name, value in fields.items():
        FIELDS[name].set(value)


@contextmanager
def log_scope(**fields: str) -> Generator[None]:
    """Set log fields (lane, item, phase, step) for the block and reset them after it.

    Args:
        **fields: Field name to value.

    Yields:
        Nothing; the fields hold inside the block.

    Raises:
        ValueError: A field name is not one of lane, item, phase, step.

    """
    unknown: set[str] = set(fields) - set(FIELDS)
    if unknown:
        message: str = f"unknown log fields: {sorted(unknown)}"
        raise ValueError(message)
    tokens: list[tuple[contextvars.ContextVar[str], contextvars.Token[str]]] = [
        (FIELDS[name], FIELDS[name].set(value)) for name, value in fields.items()
    ]
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def child_context(parent: contextvars.Context, **fields: str) -> contextvars.Context:
    """Copy a context and set log fields in the copy.

    Args:
        parent: The context to copy.
        **fields: Field name to value.

    Returns:
        The new context; the parent is unchanged.

    """
    context: contextvars.Context = parent.copy()
    context.run(_set_fields, fields)
    return context


class LoopThread(NamedTuple):
    """An event loop running on a thread of its own, and the context its callbacks run in."""

    loop: asyncio.AbstractEventLoop
    context: contextvars.Context
    thread: threading.Thread


def _run_forever(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    try:
        loop.run_forever()
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def start_loop_thread(name: str, *, lane: str, item: str) -> LoopThread:
    """Start a thread running a new event loop, with a context in which lane and item are set.

    Every ``call_soon_threadsafe``, ``call_later`` and ``create_task`` aimed at the loop passes
    ``context=`` the returned context, so its callbacks log the lane and item. The loop itself runs
    in a copy of that context (a context cannot be entered twice at once).

    Args:
        name: The thread's name.
        lane: The Lane field of the context.
        item: The Item field of the context.

    Returns:
        The loop, its context and its thread, already started.

    """
    loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
    context: contextvars.Context = child_context(contextvars.copy_context(), lane=lane, item=item)
    thread: threading.Thread = threading.Thread(target=context.copy().run, args=(_run_forever, loop), name=name)
    thread.start()
    return LoopThread(loop, context, thread)


@dataclass(frozen=True)
class RecordFields:
    """The eight fields of one record, the message split into lines."""

    level: str
    time: str
    phase: str
    step: str
    messages: tuple[str, ...]
    detail: str | None


def record_fields(record: logging.LogRecord) -> RecordFields:
    """Read a record's fields from the current context and the record's own overrides.

    Args:
        record: The record.

    Returns:
        Its fields.

    """
    text: str = record.getMessage()
    if record.exc_info:
        text = f"{text}\n{logging.Formatter().formatException(record.exc_info)}"
    stamp: str = getattr(record, TIME_ATTR, None) or utc_stamp(datetime.fromtimestamp(record.created, UTC), millis=True)
    return RecordFields(
        level=logging.getLevelName(record.levelno),
        time=stamp,
        phase=getattr(record, PHASE_ATTR, None) or PHASE.get(),
        step=getattr(record, STEP_ATTR, None) or STEP.get(),
        messages=tuple(text.splitlines()) or ("",),
        detail=getattr(record, DETAIL_ATTR, None),
    )


class EntrySink(Protocol):
    """Where the handler hands each formatted entry."""

    def __call__(self, entry: LogEntry) -> None:
        """Accept one entry."""
        ...


class AtwHandler(logging.Handler):
    """Format a record in the emitting thread's context and hand it to a sink."""

    def __init__(self, sink: EntrySink, execution_start: str) -> None:
        """Bind the sink and the run's Execution Start."""
        super().__init__(level=TRACE)
        self.sink: EntrySink = sink
        self.execution_start: str = execution_start

    def emit(self, record: logging.LogRecord) -> None:
        """Format the record into an entry and hand it to the sink."""
        try:
            fields: RecordFields = record_fields(record)
            self.sink(
                LogEntry(
                    levelno=record.levelno,
                    execution_start=self.execution_start,
                    lane=LANE.get(),
                    item=ITEM.get(),
                    time=fields.time,
                    level=fields.level,
                    phase=fields.phase,
                    step=fields.step,
                    messages=fields.messages,
                    detail=fields.detail,
                ),
            )
        except ValueError, TypeError, OSError, RuntimeError:
            self.handleError(record)


class StreamSink:
    """Render entries in the eight-field format to a stream at or above a level."""

    def __init__(self, stream: TextIO, level: int) -> None:
        """Bind the stream and its lowest level."""
        self.stream: TextIO = stream
        self.level: int = level

    def __call__(self, entry: LogEntry) -> None:
        """Write the entry's lines."""
        if entry.levelno < self.level:
            return
        self.stream.write("".join(f"{line}\n" for line in entry.lines()))
        self.stream.flush()


class JsonEventSink:
    """Write each entry as one JSON ``log`` event line (the item process's stdout)."""

    def __init__(self, stream: TextIO) -> None:
        """Bind the event stream."""
        self.stream: TextIO = stream

    def __call__(self, entry: LogEntry) -> None:
        """Write the entry as an event."""
        event: dict[str, str | None] = {
            "event": "log",
            "time": entry.time,
            "level": entry.level,
            "phase": entry.phase,
            "step": entry.step,
            "message": "\n".join(entry.messages),
            "detail": entry.detail,
        }
        self.stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        self.stream.flush()


def _install(handler: logging.Handler) -> None:
    root: logging.Logger = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(TRACE)


def setup_sdlc_logging(writer: LogWriter, execution_start: str) -> None:
    """Route every record of the SDLC process to the log writer on the main loop.

    Args:
        writer: The log writer; records reach it through ``call_soon_threadsafe``.
        execution_start: The run's Execution Start field.

    """
    _install(AtwHandler(writer.submit, execution_start))


def setup_item_logging(stdout: TextIO | None = None, stderr: TextIO | None = None) -> None:
    """Route the item process's records: JSON events on stdout under the SDLC process, else stderr.

    Args:
        stdout: The event stream; sys.stdout when None.
        stderr: The stream used when run by hand; sys.stderr when None.

    """
    started: str | None = env.get(env.Var.EXECUTION_START)
    if started is not None:
        _install(AtwHandler(JsonEventSink(stdout or sys.stdout), started))
        return
    now: str = utc_stamp(datetime.now(UTC), millis=False)
    _install(AtwHandler(StreamSink(stderr or sys.stderr, logging.INFO), now))
