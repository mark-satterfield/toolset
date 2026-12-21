"""Direct agent sessions over the ``ClaudeSessions`` port: their limits, their stream facts and their stop.

A session runs as a coroutine on the item's loop. :meth:`SessionProcesses.run` starts it through
the port, reads its stream events as they arrive and ends it at its time limit, its idle limit, a
stalled subagent or the account wall; :meth:`SessionProcesses.stop_all` ends every live session of
the dispatch with one cancellation cause.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import signal
import sys
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import CollectionCheckStrategy, check_type, typechecked

from . import portfolio_bootstrap  # ruff: ignore[unused-import] - Imported for its sys.path setup.
from .handback_contract import OTHER_CAUSE
from .io import JsonValue, json_object
from .models import SessionFacts, StepError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping

    from atw.ports import ClaudeSessions, Session, SessionEvent, SessionRequest, SessionResult

# isort: split
# portfolio_bootstrap puts the pipeline-contracts scripts directory on sys.path; the contract import follows it.
from driver_surface_types import (
    BACKGROUND_WAIT_ENV,
    HEARTBEAT_DEFAULT,
    HEARTBEAT_ENV,
    PATH_ENV,
    RATE_LIMIT_EVENT_TYPE,
    RATE_LIMIT_INFO_KEY,
    RATE_LIMIT_STATUSES,
    REJECTED_STATUS,
    SCRATCH_ENV_KEYS,
    SESSION_IDLE_DEFAULT,
    SESSION_IDLE_ENV,
    SESSION_LIMIT_DEFAULT,
    SESSION_LIMIT_ENV,
    SUBAGENT_IDLE_DEFAULT,
    SUBAGENT_IDLE_ENV,
    WALL_PROBE_ALLOWED,
    WALL_PROBE_REJECTED,
    WALL_PROBE_TIMEOUT,
    WALL_PROBE_UNAVAILABLE,
    RateLimitInfo,
    UsageWindow,
    WallProbeResult,
    account_blocked,
)

_DURATIONS: tuple[tuple[str, str], ...] = (
    (SESSION_IDLE_ENV, SESSION_IDLE_DEFAULT),
    (SESSION_LIMIT_ENV, SESSION_LIMIT_DEFAULT),
    (SUBAGENT_IDLE_ENV, SUBAGENT_IDLE_DEFAULT),
    (HEARTBEAT_ENV, HEARTBEAT_DEFAULT),
)
AGENT_TOOLS: frozenset[str] = frozenset({"Agent", "Task"})
"""The Claude Code tool names that start a subagent; an open call of one is watched."""
SUBAGENT_CHECK_SECONDS: float = 15.0
"""How often the subagent transcripts of a session with an open Agent call are checked."""
TICK_SECONDS: Final = 1.0
"""The longest a session's watch waits for a stream line before it checks the session's limits again."""


def session_environment(scratch: Path) -> dict[str, str]:
    """Build a headless session's environment: the item process's own, with its scratch storage.

    The item process's Python folder goes first on the path, unresolved, so the session's commands run
    with the orchestrator's dependencies; the temporary-file variables point at ``scratch``, and
    background waits are off.

    Args:
        scratch: The session's scratch folder; it is created when absent.

    Returns:
        String environment variables for the session process.

    """
    scratch.mkdir(parents=True, exist_ok=True)
    environment: dict[str, str] = dict(os.environ)
    runtime_bin: str = str(Path(sys.executable).parent)
    inherited_path: list[str] = environment.get(PATH_ENV, os.defpath).split(os.pathsep)
    environment[PATH_ENV] = os.pathsep.join([runtime_bin, *(entry for entry in inherited_path if entry != runtime_bin)])
    environment.update(dict.fromkeys(SCRATCH_ENV_KEYS, str(scratch)))
    environment.update(BACKGROUND_WAIT_ENV)
    return environment


WALL_PROBE_ARGUMENTS: tuple[str, ...] = (
    "--model",
    "haiku",
    "--tools",
    "",
    "--setting-sources",
    "",
    "--strict-mcp-config",
    "--disable-slash-commands",
    "--no-session-persistence",
)
"""The probe's session: the smallest model, no tools, no settings, MCP servers, commands or saved transcript."""
WALL_PROBE_PROMPT: str = "Reply with the single word OK."
"""The one prompt the account-wall probe sends."""


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def subagent_transcripts(config: Path, directory: Path, session: str) -> Path:
    """Name the directory where Claude Code writes the transcripts of a session's subagents.

    Claude Code keeps a session's transcript under ``<config>/projects/<slug>/``, the slug being
    the session's resolved working directory with every character that is not a letter or a
    digit replaced by ``-``; the session's subagents write ``agent-<id>.jsonl`` with an
    ``agent-<id>.meta.json`` naming the parent's ``toolUseId`` in ``<session id>/subagents/``.

    Returns:
        The subagents directory, whether or not it exists yet.

    """
    slug: str = re.sub(r"[^A-Za-z0-9]", "-", str(directory.resolve()))
    return config / "projects" / slug / session / "subagents"


def _duration(env: Mapping[str, str], key: str, default: str) -> float:
    value = float(env.get(key, default))
    if value <= 0 or not math.isfinite(value):
        message = f"{key} must be positive and finite"
        raise ValueError(message)
    return value


@dataclass(frozen=True)
class SessionLimits:
    """How long a session may run, stay silent and leave a subagent silent, and how often it beats."""

    idle: float
    limit: float
    subagent_idle: float
    heartbeat: float

    @classmethod
    def of(cls, env: Mapping[str, str]) -> SessionLimits:
        """Read the limits from a session's environment.

        A limit that is not a positive, finite number of seconds raises ``ValueError``.

        Returns:
            The limits.

        """
        values: list[float] = [_duration(env, key, default) for key, default in _DURATIONS]
        return cls(idle=values[0], limit=values[1], subagent_idle=values[2], heartbeat=values[3])


@dataclass(frozen=True)
class SessionWatch:
    """What one session is watched with: its limits, its subagents and its two callbacks."""

    limits: SessionLimits
    started: Callable[[int], None]
    heartbeat: Callable[[], None]
    transcripts: Path | None = None
    """The session's subagent transcripts directory (``subagent_transcripts``); None watches none."""


def _probe_events(lines: list[str]) -> tuple[dict[str, JsonValue] | None, dict[str, JsonValue] | None]:
    """Read the latest rate-limit info and the result event a probe's prompt printed.

    Returns:
        The latest ``rate_limit_info`` and the ``result`` event, each None when not printed.

    """
    info: dict[str, JsonValue] | None = None
    result: dict[str, JsonValue] | None = None
    for line in lines:
        try:
            event: object = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        value: dict[str, JsonValue] = json_object(event)
        if value.get("type") == "result":
            result = value
        rate: object = value.get(RATE_LIMIT_INFO_KEY) if value.get("type") == RATE_LIMIT_EVENT_TYPE else None
        if isinstance(rate, dict):
            info = json_object(rate)
    return info, result


_INFO_KEYS: frozenset[str] = RateLimitInfo.__required_keys__ | RateLimitInfo.__optional_keys__
_WINDOW_KEYS: frozenset[str] = UsageWindow.__required_keys__ | UsageWindow.__optional_keys__
_WINDOWS_KEY: str = "unifiedWindows"


def _contract_info(info: dict[str, JsonValue]) -> RateLimitInfo:
    """Keep the keys the contract declares of a CLI rate-limit info, then check it against the contract.

    The CLI adds keys over time; only the declared keys are read, so the others are dropped
    at the top level and inside each usage window before the strict check.

    Returns:
        The rate-limit info holding only its declared keys.

    """
    kept: dict[str, JsonValue] = {key: value for key, value in info.items() if key in _INFO_KEYS}
    windows: JsonValue = kept.get(_WINDOWS_KEY)
    if isinstance(windows, dict):
        kept[_WINDOWS_KEY] = {
            name: {key: value for key, value in window.items() if key in _WINDOW_KEYS}
            if isinstance(window, dict)
            else window
            for name, window in windows.items()
        }
    return check_type(kept, RateLimitInfo)


def _rate_result(info: dict[str, JsonValue]) -> WallProbeResult | None:
    """State a probe result from the latest rate-limit info, when its status says one.

    Returns:
        The allowed or rejected result, or None when the status is neither.

    """
    status: JsonValue = info.get("status")
    if status not in RATE_LIMIT_STATUSES:
        return None
    rejected: bool = account_blocked(info)
    served_note: str = " and usage credits served it" if status == REJECTED_STATUS and not rejected else ""
    result: WallProbeResult = {
        "status": WALL_PROBE_REJECTED if rejected else WALL_PROBE_ALLOWED,
        "rateLimitInfo": _contract_info(info),
        "detail": f"the prompt's latest rate-limit event is {status}{served_note}",
    }
    reset: JsonValue = info.get("resetsAt")
    if isinstance(reset, int | float) and not isinstance(reset, bool):
        result["resetsAt"] = float(reset)
    kind: JsonValue = info.get("rateLimitType")
    if isinstance(kind, str):
        result["rateLimitType"] = kind
    return result


async def _probe_lines(claude: ClaudeSessions, request: SessionRequest) -> tuple[list[str], SessionResult]:
    async with claude.run(request) as session:
        lines: list[str] = [event.line async for event in session.events()]
        return lines, await session.result()


async def wall_probe_result(claude: ClaudeSessions, request: SessionRequest) -> WallProbeResult:
    """Ask the Claude CLI whether the account serves, with one prompt.

    ``request`` is the probe's session (:data:`WALL_PROBE_ARGUMENTS`, :data:`WALL_PROBE_PROMPT`);
    the port saves what it printed to the request's stream file. Its latest rate-limit event
    decides: it is rejected when it is the account wall (``account_blocked``) and allowed
    otherwise, so a rejected plan window that usage credits serve is allowed. With no rate-limit
    event a successful result is allowed. A probe that cannot run, does not finish in
    ``WALL_PROBE_TIMEOUT`` seconds, or prints neither is unavailable.

    Returns:
        The probe's result.

    """
    try:
        async with asyncio.timeout(WALL_PROBE_TIMEOUT):
            lines, ended = await _probe_lines(claude, request)
    except (OSError, TimeoutError) as exc:
        return {"status": WALL_PROBE_UNAVAILABLE, "detail": f"the probe could not run: {type(exc).__name__}: {exc}"}
    info, result = _probe_events(lines)
    stated: WallProbeResult | None = _rate_result(info) if info is not None else None
    if stated is not None:
        return stated
    if result is not None and result.get("subtype") == "success" and not result.get("is_error"):
        return {"status": WALL_PROBE_ALLOWED, "detail": "the prompt succeeded and printed no rate-limit event"}
    said: str = (ended.stderr or "\n".join(lines)).strip()
    return {
        "status": WALL_PROBE_UNAVAILABLE,
        "detail": f"the prompt exited {ended.exit_code} with no rate-limit event and no successful result: {said}",
    }


class _SubagentWatch:
    """Find a subagent that stopped writing while its parent's Agent call is still open.

    A parent waiting on an ``Agent`` call writes nothing to its own stream, so the session idle
    limit cannot see a stalled subagent. The watch keeps the parent's open ``Agent`` calls from
    its stream and, every ``SUBAGENT_CHECK_SECONDS``, the modification time of each open call's
    subagent transcript. A missing transcripts directory, or a call with no transcript, is not
    watched. A subagent's own subagents write into the same directory under calls the parent never
    made, so while any of them (``spawnDepth`` above 1) has written within the limit, no open call
    is stalled.
    """

    def __init__(self, transcripts: Path | None, idle: float) -> None:
        self.transcripts, self.idle = transcripts, idle
        self.open: dict[str, float] = {}
        self.files: dict[str, Path] = {}
        self.nested: set[Path] = set()
        self.checked = time.monotonic()

    def observe(self, event: dict[str, JsonValue]) -> None:
        """Open a call on the parent's ``Agent`` tool use and close it on its tool result."""
        message: JsonValue = event.get("message")
        if event.get("parent_tool_use_id") or not isinstance(message, dict):
            return
        content: JsonValue = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            opens: bool = block.get("type") == "tool_use" and block.get("name") in AGENT_TOOLS
            if event.get("type") == "assistant" and opens:
                self.open[str(block.get("id"))] = time.time()
            elif event.get("type") == "user" and block.get("type") == "tool_result":
                self.open.pop(str(block.get("tool_use_id")), None)

    def _directory(self) -> Path | None:
        if self.transcripts is None or self.transcripts.is_dir():
            return self.transcripts
        session: str = self.transcripts.parent.name
        return next(iter(self.transcripts.parents[2].glob(f"*/{session}/subagents")), None)

    def _map(self, directory: Path) -> None:
        for meta in directory.glob("agent-*.meta.json"):
            try:
                fields: object = json.loads(meta.read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            if not isinstance(fields, dict):
                continue
            transcript: Path = meta.with_name(meta.name.removesuffix(".meta.json") + ".jsonl")
            depth: object = fields.get("spawnDepth")
            if isinstance(depth, int) and depth > 1:
                self.nested.add(transcript)
            elif isinstance(fields.get("toolUseId"), str):
                self.files[str(fields["toolUseId"])] = transcript

    @staticmethod
    def _written(transcript: Path) -> float | None:
        try:
            return transcript.stat().st_mtime
        except OSError:
            return None

    def stalled(self) -> Path | None:
        """Check the open calls' transcripts at most every ``SUBAGENT_CHECK_SECONDS``.

        Returns:
            The transcript of an open call's subagent that has written nothing for the stall
            limit, or None.

        """
        now: float = time.monotonic()
        if not self.open or now - self.checked < SUBAGENT_CHECK_SECONDS:
            return None
        self.checked = now
        directory: Path | None = self._directory()
        if directory is None:
            return None
        self._map(directory)
        wall: float = time.time()
        if any(wall - (self._written(nested) or 0.0) < self.idle for nested in self.nested):
            return None
        for call, opened in self.open.items():
            transcript: Path | None = self.files.get(call)
            written: float | None = self._written(transcript) if transcript is not None else None
            if written is not None and wall - max(written, opened) >= self.idle:
                return transcript
        return None


def _line(line: str, facts: SessionFacts) -> dict[str, JsonValue] | None:
    """Keep a stream line's result event and account-wall rate limit in the facts.

    Returns:
        The line's event, or None when it is not a JSON object.

    """
    try:
        event: object = json.loads(line)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    value: dict[str, JsonValue] = json_object(event)
    if value.get("type") == "result":
        facts["result"] = value
    if value.get("type") == RATE_LIMIT_EVENT_TYPE:
        info: object = value.get(RATE_LIMIT_INFO_KEY)
        if isinstance(info, dict):
            rate: dict[str, JsonValue] = json_object(info)
            if account_blocked(rate):
                facts["rate"] = rate
    return value


class _StreamWatch:
    """Read one session's stream until it ends, the account wall is reached or a limit is passed."""

    def __init__(self, watch: SessionWatch, facts: SessionFacts) -> None:
        self.watch, self.facts = watch, facts
        self.subagents: _SubagentWatch = _SubagentWatch(watch.transcripts, watch.limits.subagent_idle)
        self.beginning = self.last_line = self.last_beat = time.monotonic()
        self.streamed: bool = False

    def _passed(self) -> bool:
        """Check the time, idle and subagent limits, and beat while lines arrive.

        Returns:
            True when a limit ended the session.

        """
        limits: SessionLimits = self.watch.limits
        now: float = time.monotonic()
        if now - self.beginning >= limits.limit or now - self.last_line >= limits.idle:
            self.facts["timeout"] = True
            return True
        stalled: Path | None = self.subagents.stalled()
        if stalled is not None:
            self.facts["timeout"] = True
            self.facts["stalled"] = str(stalled)
            return True
        if now - self.last_beat >= limits.heartbeat:
            if self.streamed:
                self.watch.heartbeat()
            self.streamed = False
            self.last_beat = now
        return False

    def _take(self, event: SessionEvent) -> bool:
        """Read one line.

        Returns:
            True when the line is the account wall.

        """
        self.last_line = time.monotonic()
        self.streamed = True
        parsed: dict[str, JsonValue] | None = _line(event.line, self.facts)
        if parsed is not None:
            self.subagents.observe(parsed)
        return self.facts["rate"] is not None

    async def read(self, session: Session) -> float:
        """Read the stream until it ends, the account wall is reached or a limit is passed.

        Returns:
            The seconds the session still has to exit once its stream ended.

        """
        events: AsyncIterator[SessionEvent] = aiter(session.events())
        pending: asyncio.Future[SessionEvent] = asyncio.ensure_future(anext(events))
        try:
            while not self._passed():
                done, _ = await asyncio.wait({pending}, timeout=TICK_SECONDS)
                if not done:
                    continue
                try:
                    event: SessionEvent = pending.result()
                except StopAsyncIteration:
                    break
                if self._take(event):
                    break
                pending = asyncio.ensure_future(anext(events))
        finally:
            if not pending.done():
                pending.cancel()
                with suppress(asyncio.CancelledError, StopAsyncIteration):
                    await pending
        limits: SessionLimits = self.watch.limits
        return max(0.01, min(limits.limit - (time.monotonic() - self.beginning), limits.idle))


class SessionProcesses:
    """Own a dispatch's live sessions and their cancellation attribution."""

    def __init__(self) -> None:
        """Start with no live session."""
        self._live: set[int] = set()
        self._stopped: bool = False
        self._stop_cause: str = OTHER_CAUSE
        self._stop_resume_at: float | None = None
        self._cancelled: set[int] = set()

    def stop_all(self, *, cause: str = OTHER_CAUSE, resume_at: float | None = None) -> None:
        """Send SIGTERM to every live session's group, keep the first cause, and refuse new sessions.

        Each session's own run escalates to SIGKILL after the grace period.
        """
        if not self._stopped:
            self._stop_cause, self._stop_resume_at = cause, resume_at
        self._stopped = True
        for pid in list(self._live):
            self._cancel(pid)

    def _cancel(self, pid: int) -> None:
        self._cancelled.add(pid)
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGTERM)

    def _refuse_when_stopped(self) -> None:
        if self._stopped:
            stage: str = "session"
            stopped: tuple[str, ...] = ("run sessions have been stopped",)
            raise StepError(stage, self._stop_cause, stopped, resume_at=self._stop_resume_at)

    async def run(self, claude: ClaudeSessions, request: SessionRequest, watch: SessionWatch) -> SessionFacts:
        """Run one session through the port, watched, and always end its process group.

        Returns:
            The session's facts and its cancellation attribution.

        """
        self._refuse_when_stopped()
        async with claude.run(request) as session:
            pid: int = session.pid
            self._live.add(pid)
            try:
                if self._stopped:
                    self._cancel(pid)
                facts: SessionFacts = {"result": None, "rate": None, "timeout": False, "exit": 0, "pid": pid}
                watch.started(pid)
                remaining: float = await _StreamWatch(watch, facts).read(session)
                if facts["rate"] is not None or facts["timeout"]:
                    await session.stop()
                ending: asyncio.Future[SessionResult] = asyncio.ensure_future(session.result())
                done, _ = await asyncio.wait({ending}, timeout=remaining)
                if not done:
                    facts["timeout"] = True
                    await session.stop()
                facts["exit"] = (await ending).exit_code
                if pid in self._cancelled:
                    facts["cancelledCause"] = self._stop_cause
                    facts["cancelledResumeAt"] = self._stop_resume_at
                return facts
            finally:
                self._live.discard(pid)

    @staticmethod
    async def account_wall(claude: ClaudeSessions, request: SessionRequest) -> dict[str, JsonValue] | None:
        """Ask the Claude CLI whether the account is at its usage wall.

        Runs ``wall_probe_result``: its rejected rate-limit info is the wall; any other result
        reports none.

        Returns:
            The rejected rate-limit info, or None when the probe saw no wall.

        """
        result: WallProbeResult = await wall_probe_result(claude, request)
        info: RateLimitInfo | None = result.get("rateLimitInfo")
        if result["status"] != WALL_PROBE_REJECTED or info is None:
            return None
        return json_object(dict(info))
