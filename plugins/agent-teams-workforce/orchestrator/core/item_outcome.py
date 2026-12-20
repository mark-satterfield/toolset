"""The item process's handback, from a flow's result document or from the failure that ended it.

The flows still return the old result document (``ok``, ``prUrl``, ``hold``, ``failure``). Until
they return outcomes themselves, this module maps that document onto the slim handback of
``atw.contracts``:

| Old result | Handback |
|---|---|
| ``prUrl`` and not ``lifecycleDone`` | ``again``, reason ``pull-request`` |
| ``hold`` | ``again``, reason ``backoff`` |
| ``ok`` | ``advanced`` |
| classification ``interrupted`` | ``again``, cause ``shutdown`` |
| classification ``transient``, cause ``quota``, or ``api`` with a reset time | ``paused`` |
| any other ``transient`` | ``again`` with its cause |
| any other failure, or a refusal | ``failed`` |
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from atw.contracts import Handback

from .handback import failure_for
from .handback_contract import (
    API_CAUSE,
    INTERRUPTED_CLASS,
    OTHER_CAUSE,
    QUOTA_CAUSE,
    SHUTDOWN_CAUSE,
    TRANSIENT_CLASS,
    Failure,
)
from .io import JsonValue, json_object

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .models import RunContext

_log: Final = logging.getLogger(__name__)
REFUSAL_CAUSE: Final = "refusal"


def _text(document: Mapping[str, JsonValue], key: str) -> str | None:
    value: JsonValue = document.get(key)
    return value if isinstance(value, str) and value else None


def _iso(moment: JsonValue) -> str | None:
    if isinstance(moment, bool) or not isinstance(moment, int | float):
        return None
    return datetime.fromtimestamp(moment, UTC).isoformat()


def _waits_for_pull_request(result: Mapping[str, JsonValue]) -> bool:
    return _text(result, "prUrl") is not None and result.get("lifecycleDone") is not True


def from_failure(failure: Mapping[str, JsonValue], headline: str | None) -> Handback:
    """Map an old failure record onto a handback.

    Args:
        failure: The ``failure`` object of an old result document.
        headline: The result's headline, the failure's message.

    Returns:
        ``again``, ``paused`` or ``failed``.

    """
    stage: str | None = _text(failure, "interruptedStage") or _text(failure, "stage")
    cause: str = _text(failure, "cause") or OTHER_CAUSE
    classification: str | None = _text(failure, "classification")
    if classification == INTERRUPTED_CLASS:
        return Handback(outcome="again", stage=stage, cause=SHUTDOWN_CAUSE, message=headline)
    if classification != TRANSIENT_CLASS:
        return Handback(outcome="failed", stage=stage, cause=cause, message=headline)
    resets_at: str | None = _iso(failure.get("resumeAt"))
    if cause == QUOTA_CAUSE or (cause == API_CAUSE and resets_at is not None):
        return Handback(
            outcome="paused",
            stage=stage,
            cause=cause,
            message=headline,
            reason="quota",
            resetsAt=resets_at,
        )
    return Handback(outcome="again", stage=stage, cause=cause, message=headline, reason="backoff")


def from_result(result: Mapping[str, JsonValue]) -> Handback:
    """Map a flow's old result document onto a handback.

    Args:
        result: The document the flow returned.

    Returns:
        The handback, by the table in this module's docstring.

    """
    stage: str | None = _text(result, "stage")
    headline: str | None = _text(result, "headline")
    if _waits_for_pull_request(result):
        url: str | None = _text(result, "prUrl")
        return Handback(outcome="again", stage=stage, message=headline, reason="pull-request", prUrl=url)
    if result.get("hold"):
        return Handback(outcome="again", stage=stage, message=headline, reason="backoff")
    if result.get("ok") is True:
        return Handback(outcome="advanced", stage=stage)
    failure: JsonValue = result.get("failure")
    if isinstance(failure, dict):
        return from_failure(failure, headline)
    cause: str = REFUSAL_CAUSE if result.get("refusal") else OTHER_CAUSE
    return Handback(outcome="failed", stage=stage, cause=cause, message=headline)


def clean_up(context: RunContext) -> None:
    """Run a context's cleanups, newest first, logging each that fails.

    Args:
        context: The run context; its cleanups stop the child processes the flow started.

    """
    cleanup: Callable[[], None]
    for cleanup in reversed(context.cleanup):
        try:
            cleanup()
        except OSError, RuntimeError, ValueError:
            _log.exception("flow cleanup failed")


def from_exception(context: RunContext | None, error: BaseException) -> Handback:
    """Map the failure that ended a flow, or the setup before it, onto a handback.

    Args:
        context: The run context, or None when the arguments could not be built.
        error: The failure.

    Returns:
        The handback ``failure_for``'s classification maps to.

    """
    running: str = context.stage if context is not None else "input"
    started: bool = context is not None and any(row.get("startedAt") for row in context.sessions)
    failure: Failure = failure_for(running, error, agent_started=started, setup=context is None)
    return from_failure(json_object(dict(failure)), str(error) or type(error).__name__)
