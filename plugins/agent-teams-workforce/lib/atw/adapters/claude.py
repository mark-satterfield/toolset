"""``ClaudeCli``: the :class:`atw.ports.ClaudeSessions` adapter over headless ``claude -p`` sessions.

A session's ``stream-json`` lines are read from its pipe as an async iterator, so the event loop
never waits on the session; leaving the session's context kills its process group. The whole
stream is written to the request's stream file on a worker thread when the session ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import signal
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from atw.command import STREAM_LIMIT
from atw.ports import SessionEvent, SessionRequest, SessionResult

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Mapping
    from pathlib import Path

CLAUDE: Final = "claude"
STREAM_ARGUMENTS: Final[tuple[str, ...]] = ("-p", "--output-format", "stream-json", "--verbose")
RESULT_TYPE: Final = "result"
RATE_LIMIT_TYPE: Final = "rate_limit_event"
REJECTED: Final = "rejected"
OVERAGE_SERVING: Final[frozenset[str]] = frozenset({"allowed", "allowed_warning"})

_log: Final = logging.getLogger(__name__)


def account_wall(info: Mapping[str, object]) -> bool:
    """Decide whether a rate_limit_info means the account limit stops the session.

    Args:
        info: The event's ``rate_limit_info``.

    Returns:
        True when the status is rejected and purchased usage credits do not serve the request.

    """
    serving: bool = info.get("overageStatus") in OVERAGE_SERVING or info.get("isUsingOverage") is True
    return info.get("status") == REJECTED and not serving


def _resets_at(info: Mapping[str, object]) -> str | None:
    epoch: object = info.get("resetsAt")
    if not isinstance(epoch, int | float):
        return None
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(line: str) -> dict[str, object] | None:
    try:
        document: object = json.loads(line)
    except json.JSONDecodeError:
        return None
    return {str(key): value for key, value in document.items()} if isinstance(document, dict) else None


@dataclass
class _Facts:
    session_id: str = ""
    result_text: str = ""
    cost_usd: float = 0.0
    is_error: bool = True
    rate_limited: bool = False
    resets_at: str | None = None
    lines: list[str] = field(default_factory=list)

    def take(self, line: str) -> str:
        self.lines.append(line)
        document: dict[str, object] | None = _parse(line)
        kind: object = document.get("type") if document is not None else None
        if document is not None and kind == RATE_LIMIT_TYPE:
            self._take_rate_limit(document)
        if document is not None and kind == RESULT_TYPE:
            self._take_result(document)
        return kind if isinstance(kind, str) else ""

    def _take_rate_limit(self, document: Mapping[str, object]) -> None:
        info: object = document.get("rate_limit_info")
        if isinstance(info, dict) and account_wall(info):
            self.rate_limited = True
            self.resets_at = _resets_at(info)

    def _take_result(self, document: Mapping[str, object]) -> None:
        cost: object = document.get("total_cost_usd")
        self.cost_usd = float(cost) if isinstance(cost, int | float) else 0.0
        self.session_id = str(document.get("session_id", ""))
        self.result_text = str(document.get("result", ""))
        self.is_error = document.get("is_error") is True


def _write_stream(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        handle.write("".join(f"{line}\n" for line in lines))


class ClaudeSession:
    """One running ``claude -p`` session."""

    def __init__(self, request: SessionRequest, process: asyncio.subprocess.Process) -> None:
        """Bind the request and its process."""
        self.request: SessionRequest = request
        self.process: asyncio.subprocess.Process = process
        self.facts: _Facts = _Facts()

    async def events(self) -> AsyncIterator[SessionEvent]:
        """Yield each stream line as it arrives, until the session closes its stdout.

        Yields:
            One event per line.

        """
        if self.process.stdout is None:
            return
        async for raw in self.process.stdout:
            line: str = raw.decode(errors="replace").rstrip("\n")
            yield SessionEvent(self.facts.take(line), line)

    async def result(self) -> SessionResult:
        """Drain the stream, wait for the process and write the stream file.

        Returns:
            How the session ended.

        """
        async for _event in self.events():
            pass
        stderr: bytes = await self.process.stderr.read() if self.process.stderr is not None else b""
        code: int = await self.process.wait()
        if code != 0:
            _log.error("claude session for %s exited %d\nstderr:\n%s", self.request.agent, code, stderr.decode())
        if self.request.stream_file is not None:
            await asyncio.get_running_loop().run_in_executor(
                None,
                _write_stream,
                self.request.stream_file,
                list(self.facts.lines),
            )
        _log.info("session %s ended: %s", self.facts.session_id or "-", self.facts.result_text)
        return SessionResult(
            ok=code == 0 and not self.facts.is_error,
            session_id=self.facts.session_id,
            result_text=self.facts.result_text,
            cost_usd=self.facts.cost_usd,
            rate_limited=self.facts.rate_limited,
            resets_at=self.facts.resets_at,
        )

    def kill(self) -> None:
        """Kill the session's process group when it is still running."""
        if self.process.returncode is None:
            with contextlib.suppress(ProcessLookupError):  # it ended between the check and the kill
                os.killpg(self.process.pid, signal.SIGKILL)


@dataclass(frozen=True)
class ClaudeCli:
    """Start headless Claude sessions."""

    executable: str = CLAUDE
    environment: Mapping[str, str] | None = None

    @contextlib.asynccontextmanager
    async def run(self, request: SessionRequest) -> AsyncGenerator[ClaudeSession]:
        """Start a session in its own process group, the prompt on stdin.

        Args:
            request: The session to start.

        Yields:
            The running session; leaving the block kills whatever is left of it.

        """
        argv: list[str] = [self.executable, *STREAM_ARGUMENTS]
        argv += ["--model", request.model] if request.model else []
        argv += list(request.extra_args)
        _log.debug("starting %s for %s in %s", shlex.join(argv), request.agent, request.cwd)
        process: asyncio.subprocess.Process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=request.cwd,
            env=None if self.environment is None else dict(self.environment),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=STREAM_LIMIT,
        )
        if process.stdin is not None:
            process.stdin.write(request.prompt.encode())
            await process.stdin.drain()
            process.stdin.close()
        session: ClaudeSession = ClaudeSession(request, process)
        try:
            yield session
        finally:
            session.kill()
