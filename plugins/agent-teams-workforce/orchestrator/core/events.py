"""The item process's event sink: the flows' events, written as the events and log lines of ``atw``.

The flows still name their events with the old orchestrator event names. This sink maps each one
onto the item event contract (``atw.contracts``) and the log (``atw.log``):

- ``session``: a DEBUG log line;
- ``heartbeat``: a TRACE log line, so the SDLC process's idle watchdog is re-armed;
- ``fable-wall``: a ``rate-limit`` event;
- ``phase``: a ``step`` event, state ``started``;
- ``step``: a ``step`` event, state ``done``, for a step that is done, else an INFO log line;
- ``note`` and ``verdict``: log lines.

Run by hand (no ``ATW_EXECUTION_START``), the ``step``, ``cost`` and ``rate-limit`` events are log
lines too, so the terminal shows the eight-field format only.
"""

from __future__ import annotations

import logging
import sys
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from atw import env
from atw.contracts import CostEvent, RateLimitEvent, StepEvent, emit_event
from atw.log import TRACE

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from .handback_contract import EventName
    from .io import JsonValue

_log: Final = logging.getLogger(__name__)
DONE: Final = "done"
STARTED: Final = "started"
_FALLBACK_LOCK: Final = threading.RLock()


@runtime_checkable
class EventSink(Protocol):
    """A typed event channel accepting named facts."""

    def __call__(self, event: EventName, **facts: JsonValue) -> None:
        """Accept an event name and its facts."""
        ...


def _text(facts: dict[str, JsonValue], key: str) -> str:
    value: JsonValue = facts.get(key)
    return value if isinstance(value, str) else "-"


def _stream_lock() -> AbstractContextManager[object]:
    """Return the lock the log handler holds while it writes, so event and log lines never interleave.

    Returns:
        The root handler's lock, or a module lock when no handler is installed.

    """
    handlers: list[logging.Handler] = logging.getLogger().handlers
    lock: AbstractContextManager[object] | None = handlers[0].lock if handlers else None
    return lock if lock is not None else _FALLBACK_LOCK


def emit(event: StepEvent | CostEvent | RateLimitEvent) -> None:
    """Write a step, cost or rate-limit event: on stdout under the SDLC process, else as a log line.

    Args:
        event: The event.

    """
    if env.get(env.Var.EXECUTION_START) is None:
        _log.info("%s", event)
        return
    with _stream_lock():
        emit_event(event, sys.__stdout__)


def session_cost(result: dict[str, JsonValue] | None) -> None:
    """Write the ``cost`` event of a session from its stream's result, when the result names a cost.

    Args:
        result: The session's ``result`` stream event, or None when it ended without one.

    """
    cost: JsonValue = (result or {}).get("total_cost_usd")
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        return
    emit(CostEvent(usd=float(cost)))


def _resets_at(facts: dict[str, JsonValue]) -> str | None:
    moment: JsonValue = facts.get("resetsAt")
    if isinstance(moment, bool) or not isinstance(moment, int | float):
        return None
    return datetime.fromtimestamp(moment, UTC).isoformat()


class ItemEventSink:
    """Map the flows' events onto the item event contract and the log."""

    def __call__(self, event: EventName, **facts: JsonValue) -> None:
        """Write one event as the item process's event or log line.

        Args:
            event: The old event name.
            **facts: Its facts.

        """
        match event:
            case "session":
                _log.debug(
                    "session %s: agent %s, step %s, session %s, model %s, exit %s, cause %s",
                    _text(facts, "state"),
                    _text(facts, "agent"),
                    _text(facts, "step"),
                    _text(facts, "sessionId"),
                    _text(facts, "model"),
                    facts.get("exit"),
                    facts.get("cause"),
                )
            case "heartbeat":
                _log.log(TRACE, "heartbeat: sessions %s", facts.get("live"))
            case "fable-wall":
                emit(RateLimitEvent(resetsAt=_resets_at(facts)))
            case "phase":
                emit(StepEvent(phase=_text(facts, "phase"), step=_text(facts, "step"), state=STARTED))
            case "step":
                self._step(facts)
            case "note":
                _log.warning("%s: %s", _text(facts, "step"), _text(facts, "detail"))
            case "verdict":
                _log.info(
                    "%s %s: %s %s",
                    _text(facts, "phase"),
                    _text(facts, "label"),
                    _text(facts, "verdict"),
                    _text(facts, "detail"),
                )

    @staticmethod
    def _step(facts: dict[str, JsonValue]) -> None:
        phase: str = _text(facts, "container")
        key: str = _text(facts, "key")
        status: str = _text(facts, "status")
        if status != DONE:
            _log.info("step %s (%s) %s after %s s", key, phase, status, facts.get("seconds"))
            return
        emit(StepEvent(phase=phase, step=key, state=DONE))
