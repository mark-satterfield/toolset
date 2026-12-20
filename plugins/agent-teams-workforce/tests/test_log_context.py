"""Test 7: the eight log fields and how each place that runs code gets them."""

from __future__ import annotations

import asyncio
import concurrent.futures
import io
import logging
from typing import TYPE_CHECKING, Final

import pytest
from atw import contracts
from atw.log import (
    DEFAULT_LANE,
    NONE,
    PHASE_ATTR,
    STEP_ATTR,
    AtwHandler,
    JsonEventSink,
    child_context,
    log_scope,
    start_loop_thread,
)

if TYPE_CHECKING:
    import contextvars
    from collections.abc import Generator

    from atw.log_writer import LogEntry

EXECUTION_START: Final = "2026-12-17T14:30:05Z"
WAIT: Final = 1.0


class Collector:
    """A sink that keeps every entry."""

    def __init__(self) -> None:
        """Start empty."""
        self.entries: list[LogEntry] = []

    def __call__(self, entry: LogEntry) -> None:
        """Keep the entry."""
        self.entries.append(entry)


@pytest.fixture
def collected() -> Generator[tuple[logging.Logger, Collector]]:
    """Give a logger whose records reach a collector.

    Yields:
        The logger and the collector.

    """
    collector: Collector = Collector()
    logger: logging.Logger = logging.getLogger("test_log_context")
    logger.handlers = [AtwHandler(collector, EXECUTION_START)]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    yield logger, collector
    logger.handlers = []


def _fields(entry: LogEntry) -> tuple[str, str, str, str]:
    return entry.lane, entry.item, entry.phase, entry.step


def test_defaults_and_eight_fields(collected: tuple[logging.Logger, Collector]) -> None:
    """Outside every lane the fields are sdlc and -, and a line has eight fields."""
    logger, collector = collected
    logger.info("hello")
    entry: LogEntry = collector.entries[0]
    assert _fields(entry) == (DEFAULT_LANE, NONE, NONE, NONE)
    assert len(entry.lines()[0].split(" | ")) == 8
    assert entry.lines()[0].startswith(EXECUTION_START)


def test_log_scope_resets(collected: tuple[logging.Logger, Collector]) -> None:
    """log_scope sets fields for its block only."""
    logger, collector = collected
    with log_scope(phase="build", step="build:final-suite"):
        logger.info("inside")
    logger.info("after")
    assert _fields(collector.entries[0])[2:] == ("build", "build:final-suite")
    assert _fields(collector.entries[1])[2:] == (NONE, NONE)


def test_multi_line_message(collected: tuple[logging.Logger, Collector]) -> None:
    """A message with line breaks is one line per message line, each with the same fields."""
    logger, collector = collected
    logger.error("first\nsecond\nthird")
    lines: list[str] = collector.entries[0].lines()
    assert [line.rsplit(" | ", 1)[1] for line in lines] == ["first", "second", "third"]
    assert len({line.rsplit(" | ", 1)[0] for line in lines}) == 1


def test_loop_thread_task_and_post(collected: tuple[logging.Logger, Collector]) -> None:
    """Lane callbacks, item tasks and their done callbacks, and posted callbacks log the receiver's fields."""
    logger, collector = collected
    lane = start_loop_thread("lane-build", lane="build", item="LANE")
    finished: concurrent.futures.Future[None] = concurrent.futures.Future()

    async def item_work() -> None:
        await asyncio.sleep(0)
        logger.info("item task")

    def on_item_done(_task: asyncio.Task[None]) -> None:
        logger.info("item done")
        finished.set_result(None)

    def start_item() -> None:
        logger.info("lane callback")
        item_context: contextvars.Context = child_context(lane.context, item="ssbd-a.1.3")
        task: asyncio.Task[None] = lane.loop.create_task(item_work(), context=item_context)
        task.add_done_callback(on_item_done, context=item_context)

    with log_scope(lane="deploy", item="ssbd-other"):
        lane.loop.call_soon_threadsafe(start_item, context=lane.context)
    finished.result(timeout=WAIT)
    lane.loop.call_soon_threadsafe(lane.loop.stop)
    lane.thread.join(timeout=WAIT)
    by_message: dict[str, LogEntry] = {entry.messages[0]: entry for entry in collector.entries}
    assert (by_message["lane callback"].lane, by_message["lane callback"].item) == ("build", "LANE")
    assert (by_message["item task"].lane, by_message["item task"].item) == ("build", "ssbd-a.1.3")
    assert (by_message["item done"].lane, by_message["item done"].item) == ("build", "ssbd-a.1.3")
    assert not lane.thread.is_alive()


def test_item_log_event_keeps_its_phase_and_step(collected: tuple[logging.Logger, Collector]) -> None:
    """An item process log event renders under the receiver's lane and item with its own phase and step."""
    logger, collector = collected
    stream: io.StringIO = io.StringIO()
    item_logger: logging.Logger = logging.getLogger("test_item_process")
    item_logger.handlers = [AtwHandler(JsonEventSink(stream), EXECUTION_START)]
    item_logger.propagate = False
    with log_scope(phase="build", step="build:final-suite"):
        item_logger.warning("pytest exited 1")
    item_logger.handlers = []
    event = contracts.parse_event(stream.getvalue().strip())
    assert isinstance(event, contracts.LogEvent)
    with log_scope(lane="build", item="ssbd-a.1.3"):
        logger.log(
            logging.getLevelNamesMapping()[event.level],
            event.message,
            extra={PHASE_ATTR: event.phase, STEP_ATTR: event.step},
        )
    assert _fields(collector.entries[0]) == ("build", "ssbd-a.1.3", "build", "build:final-suite")
