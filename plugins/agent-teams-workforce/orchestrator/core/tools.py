"""Deterministic calls with structured failures and one retry boundary."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed argv, no shell.
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Coroutine, Generator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final, ParamSpec, TextIO, TypeVar

from . import portfolio_bootstrap  # ruff: ignore[unused-import] - Imported for its sys.path setup.

# isort: split
import beadgraph
import portfolio_path  # ruff: ignore[unused-import] - Puts the artifact-handoff contract modules on the path first.
from atw.adapters import bd as bd_adapter
from atw.adapters.bd import BdError
from beads_contract import ContractError
from contracts import JsonInput, JsonObject, json_value
from driver_surface_types import ARCH_PATH_ENV
from hierarchy import HierarchyError
from matrix_contract import MatrixError
from matrixstore import MatrixLockTimeoutError
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type, typechecked

from .handback_contract import (
    BD_TIMEOUT_CAUSE,
    CONTENTION_CAUSE,
    NETWORK_CAUSE,
    OTHER_CAUSE,
    TOOL_TIMEOUT_CAUSE,
)
from .models import RetryExhaustedError, StepError, wait_meter
from .tool_locks import seconds

RETRY_CAUSES: frozenset[str] = frozenset({CONTENTION_CAUSE, BD_TIMEOUT_CAUSE, TOOL_TIMEOUT_CAUSE, NETWORK_CAUSE})
CONTENT_ERRORS: tuple[type[Exception], ...] = (HierarchyError, MatrixError, ContractError, json.JSONDecodeError)
"""Errors a portfolio call raises for the content it was handed, not for a fault in its code.

They fail the item: the failure is raised without them as its cause, so their ``ValueError``
base does not class it as a code defect, and their traceback is kept in the evidence.
"""
_LOG = logging.getLogger(__name__)
_MAX_ATTEMPTS = 3
_PORTFOLIO_LOCK = threading.RLock()
"""Serializes the portfolio operations that may change shared state (tracker, matrix, vault, journals)."""


class _StdoutDiversion:
    """Sends ``sys.stdout`` to ``sys.stderr`` while any thread runs a portfolio operation.

    ``sys.stdout`` is process-global, so the diversion is counted: the first operation to enter
    diverts it and the last to leave restores it. The count's lock is held only to enter and
    leave, never for an operation, so a diverted read does not wait for another thread's write.
    """

    def __init__(self) -> None:
        """Start undiverted."""
        self._lock: threading.Lock = threading.Lock()
        self._depth: int = 0
        self._saved: TextIO | None = None

    @contextlib.contextmanager
    def diverted(self) -> Generator[None]:
        """Divert stdout to stderr for the body.

        Yields:
            Nothing; diagnostics the body prints go to stderr.

        """
        with self._lock:
            if self._depth == 0:
                self._saved = sys.stdout
                sys.stdout = sys.stderr
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if self._depth == 0 and self._saved is not None:
                    sys.stdout = self._saved
                    self._saved = None


_STDOUT: Final = _StdoutDiversion()


def _reported_error(stdout: JsonInput) -> str:
    """Read the error a command reports in its JSON output.

    Returns:
        The ``error``, or the ``errors`` one a line, of a command whose whole output is one JSON object;
        empty when it reports none.

    """
    if not isinstance(stdout, str):
        return ""
    try:
        document: object = json.loads(stdout)
    except json.JSONDecodeError:
        return ""
    if not isinstance(document, dict):
        return ""
    reported: object = document.get("error") or document.get("errors")
    entries: list[object] = reported if isinstance(reported, list) else [reported]
    return "\n".join(entry if isinstance(entry, str) else json.dumps(entry) for entry in entries if entry)


def _failure_summary(facts: Mapping[str, JsonInput]) -> str:
    """State a failure in its tool's own words.

    Args:
        facts: The failure's recorded facts (a command result's ``stderr`` and ``stdout``, or an ``exception``).

    Returns:
        The error a JSON output reports (:func:`_reported_error`), else the lines of the error output,
        else of the output: every non-blank line, in full; empty when the facts hold no text.

    """
    texts: tuple[JsonInput, ...] = (
        _reported_error(facts.get("stdout")),
        *(facts.get(key) for key in ("stderr", "stdout", "exception")),
    )
    for text in texts:
        lines: list[str] = [line.strip() for line in text.splitlines() if line.strip()] if isinstance(text, str) else []
        if lines:
            return "\n".join(lines)
    return ""


P = ParamSpec("P")
R = TypeVar("R")


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def retry_call[T](
    action: Callable[[], T],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Retry measured transient errors with three total attempts.

    Returns:
        The action result.

    Raises:
        StepError: A non-retryable step failure occurred.
        RetryExhaustedError: All transient attempts failed.
        RuntimeError: The retry configuration allowed no attempts.
        TypeError: The action or sleeper is not callable.

    """
    attempt: int
    if not callable(action) or not callable(sleep):
        message: str = "Retry action and sleeper must be callable"
        raise TypeError(message)
    delay: float = 30.0
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return action()
        except StepError as exc:
            if exc.cause not in RETRY_CAUSES:
                raise
            if attempt + 1 == _MAX_ATTEMPTS:
                raise RetryExhaustedError(exc.stage, exc.cause, exc.evidence, resume_at=exc.resume_at) from exc
            _LOG.warning("%s: %s; retry in %ss", exc.stage, exc.cause, delay)
            sleep(delay)
            delay *= 2
    message = "retry attempt loop did not execute"
    raise RuntimeError(message)


async def retry_async[T](action: Callable[[], Coroutine[object, object, T]]) -> T:
    """Retry measured transient errors with three total attempts, as :func:`retry_call` does, waiting on the loop.

    Returns:
        The action result.

    Raises:
        StepError: A non-retryable step failure occurred.
        RetryExhaustedError: All transient attempts failed.
        RuntimeError: The retry configuration allowed no attempts.

    """
    delay: float = 30.0
    attempt: int
    for attempt in range(_MAX_ATTEMPTS):
        try:
            return await action()
        except StepError as exc:
            if exc.cause not in RETRY_CAUSES:
                raise
            if attempt + 1 == _MAX_ATTEMPTS:
                raise RetryExhaustedError(exc.stage, exc.cause, exc.evidence, resume_at=exc.resume_at) from exc
            _LOG.warning("%s: %s; retry in %ss", exc.stage, exc.cause, delay)
            await asyncio.sleep(delay)
            delay *= 2
    message: str = "retry attempt loop did not execute"
    raise RuntimeError(message)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def env_path(name: str) -> Path:
    """Resolve a required project path.

    Returns:
        The configured absolute path.

    Raises:
        StepError: The required variable is absent.
        TypeError: The variable name is not a string.

    """
    if not isinstance(name, str):
        message: str = "Environment variable name must be a string"
        raise TypeError(message)
    value: str = os.environ.get(name, "").strip()
    stage: str = "input"
    if not value:
        raise StepError(stage, OTHER_CAUSE, (f"{name} is required",))
    return Path(value).expanduser().resolve()


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def vault_path(relative: str) -> Path:
    """Resolve a path within the configured architecture root.

    Returns:
        The resolved architecture path.

    Raises:
        StepError: The requested path escapes the architecture root.
        TypeError: The relative path is not a string.

    """
    if not isinstance(relative, str):
        message: str = "Vault relative path must be a string"
        raise TypeError(message)
    root: Path = env_path(ARCH_PATH_ENV)
    result: Path = (root / relative).resolve()
    stage: str = "input"
    if not result.is_relative_to(root):
        raise StepError(stage, OTHER_CAUSE, (f"path escapes {ARCH_PATH_ENV}: {relative}",))
    return result


@dataclass(frozen=True)
class CommandResult:
    """An executable's factual result; stderr never determines its cause."""

    argv: tuple[str, ...]
    exit: int
    stdout: str
    stderr: str

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def __post_init__(self) -> None:
        """Validate every constructed field, including nested collection entries.

        Raises:
            TypeError: A field violates its declared type.

        """
        if not isinstance(self.argv, tuple) or any(not isinstance(argument, str) for argument in self.argv):
            message: str = "Command arguments must be a tuple of strings"
            raise TypeError(message)
        if not isinstance(self.exit, int) or not isinstance(self.stdout, str) or not isinstance(self.stderr, str):
            message = "Command exit and output fields violate their declared types"
            raise TypeError(message)
        check_type(self.argv, tuple[str, ...], collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        check_type(self.exit, int, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        check_type(self.stdout, str, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        check_type(self.stderr, str, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def to_json(self) -> JsonObject:
        """Preserve command evidence as its exact JSON fields.

        Returns:
            The argument vector, exit code and captured output.

        """
        return {"argv": json_value(self.argv), "exit": self.exit, "stdout": self.stdout, "stderr": self.stderr}


@dataclass(frozen=True)
class DeploymentTarget:
    """Repository, explicit AWS profile and target environment for a deployment command."""

    repository: Path
    profile: str
    environment: str

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def __post_init__(self) -> None:
        """Validate every constructed field, including nested collection entries.

        Raises:
            TypeError: A field violates its declared type.

        """
        if not isinstance(self.repository, Path) or not isinstance(self.profile, str):
            message: str = "Deployment target requires a repository Path and profile string"
            raise TypeError(message)
        if not isinstance(self.environment, str) or not self.environment.strip():
            missing: str = "Deployment target requires a non-empty environment name"
            raise TypeError(missing)
        check_type(self.repository, Path, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
        check_type(self.profile, str, collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)


def _command_arguments(arguments: Sequence[str], timeout: float) -> None:
    """Validate argv and a finite timeout consistently before wrapper expansion.

    Raises:
        TypeError: Arguments are not a sequence of strings or timeout is not numeric.
        ValueError: The timeout is not positive and finite.

    """
    if not isinstance(arguments, Sequence) or isinstance(arguments, (str, bytes)):
        message: str = "Command arguments must be a sequence of strings, not a string"
        raise TypeError(message)
    if any(not isinstance(argument, str) for argument in arguments):
        message = "Every command argument must be a string"
        raise TypeError(message)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        message = "Command timeout must be numeric, not boolean"
        raise TypeError(message)
    if not 0 < timeout < float("inf"):
        message = "Command timeout must be positive and finite"
        raise ValueError(message)


def _content_error(exc: Exception) -> bool:
    """Tell whether an exception reports the content a portfolio call was handed.

    Returns:
        True for one of :data:`CONTENT_ERRORS`, or an exception raised ``from`` one: its step
        failure is raised ``from None``, so it is an item failure, not a code defect.

    """
    current: BaseException | None = exc
    while current is not None:
        if isinstance(current, CONTENT_ERRORS):
            return True
        current = current.__cause__
    return False


def _bd_cause(message: str) -> str:
    """Classify a `bd` call that failed through every retry of the adapter.

    Returns:
        ``contention`` when the server stayed busy, ``bd-timeout`` when the call timed out or never
        reached the server, else ``other``.

    """
    if bd_adapter.CONTENTION.search(message):
        return CONTENTION_CAUSE
    if bd_adapter.TIMED_OUT in message or bd_adapter.NEVER_REACHED.search(message):
        return BD_TIMEOUT_CAUSE
    return OTHER_CAUSE


class Tools:
    """One run's deterministic tool boundary and private operation evidence directory."""

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def __init__(self, evidence: Path) -> None:
        """Bind the evidence directory for deterministic operation failures.

        Raises:
            TypeError: The evidence directory is not a Path.

        """
        if not isinstance(evidence, Path):
            message: str = "Tool evidence directory must be a Path"
            raise TypeError(message)
        self.evidence: Path = evidence
        self.plugin: Path = Path(__file__).resolve().parents[2]
        self._commands_lock: threading.Lock = threading.Lock()
        self._commands: dict[int, subprocess.Popen[str]] = {}
        self._commands_stopped: bool = False

    @staticmethod
    def _kill_command(process: subprocess.Popen[str]) -> None:
        """Kill only the process group created for this owned deterministic command."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)

    def stop_all(self) -> None:
        """Cancel owned deterministic commands and prevent further launches in this dispatch.

        Their executing threads drain and reap the children before returning.
        """
        with self._commands_lock:
            self._commands_stopped = True
            for process in self._commands.values():
                self._kill_command(process)

    def _spawn_command(self, argv: Sequence[str], cwd: Path | None) -> subprocess.Popen[str]:
        """Launch and register one owned POSIX session atomically with cancellation.

        Returns:
            The registered process whose group belongs to this tool boundary.

        Raises:
            OSError: Process-group cleanup is unavailable on the host.
            InterruptedError: The dispatch already cancelled its commands.

        """
        if os.name != "posix":
            message = "Deterministic commands require POSIX process-group cleanup"
            raise OSError(message)
        with self._commands_lock:
            if self._commands_stopped:
                message = "Deterministic commands were cancelled"
                raise InterruptedError(message)
            process: subprocess.Popen[str] = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - Resolved argv; no shell.
                argv,
                cwd=cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            self._commands[process.pid] = process
        return process

    def _ensure_running(self) -> None:
        """Refuse to report a cancelled command as successful.

        Raises:
            InterruptedError: The dispatch cancelled its commands.

        """
        with self._commands_lock:
            stopped = self._commands_stopped
        if stopped:
            message = "Deterministic commands were cancelled"
            raise InterruptedError(message)

    def _execute_command(
        self,
        argv: Sequence[str],
        cwd: Path | None,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Capture an owned command and reap its entire group on timeout or interruption.

        Returns:
            Its captured output and exit status.

        """
        process = self._spawn_command(argv, cwd)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            self._ensure_running()
            return subprocess.CompletedProcess(list(argv), process.wait(), stdout, stderr)
        except BaseException:
            self._kill_command(process)
            process.communicate()
            raise
        finally:
            with self._commands_lock:
                self._commands.pop(process.pid, None)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def failure(self, stage: str, cause: str, facts: Mapping[str, JsonInput]) -> StepError:
        """Persist evidence off stdout and return the structured step failure.

        Returns:
            The failure whose message states the tool's own words (``_failure_summary``) and whose
            last evidence item is its evidence file.

        Raises:
            TypeError: Identifiers or evidence violate the declared contract.

        """
        if not isinstance(stage, str) or not isinstance(cause, str) or not isinstance(facts, Mapping):
            message: str = "Failure evidence requires string identifiers and a JSON mapping"
            raise TypeError(message)
        self.evidence.mkdir(parents=True, exist_ok=True)
        path: Path = self.evidence / f"tool-{uuid.uuid4().hex}.json"
        descriptor: int = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(json_value(facts), handle, ensure_ascii=False)
        summary: str = _failure_summary(facts)
        return StepError(stage, cause, (summary, str(path)) if summary else (str(path),))

    def _raised(self, stage: str, exc: Exception, facts: Mapping[str, JsonInput]) -> StepError:
        """Turn an exception a portfolio call raised into the step failure that records it.

        A matrix lock held by another process is contention; a beads graph error keeps its cause; a
        `bd` call that failed through every retry is classified by :func:`_bd_cause`.

        Returns:
            The failure, its evidence holding the facts and the exception's traceback.

        """
        cause: str = OTHER_CAUSE
        if isinstance(exc, MatrixLockTimeoutError):
            cause = CONTENTION_CAUSE
        elif isinstance(exc, beadgraph.GraphError):
            cause = exc.cause
        elif isinstance(exc, BdError):
            cause = _bd_cause(str(exc))
        return self.failure(stage, cause, {**facts, "traceback": traceback.format_exc()})

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def command(
        self,
        argv: Sequence[str],
        *,
        stage: str,
        cwd: Path | None = None,
        timeout: float = 120,
        check: bool = True,
    ) -> CommandResult:
        """Run an executable with a finite timeout and bounded transient retries.

        Returns:
            The executable result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(stage, str)) or not (isinstance(cwd, Path) or cwd is None) or not (isinstance(check, bool)):
            argument_error: str = "command: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        _command_arguments(argv, timeout)
        done: subprocess.CompletedProcess[str] = retry_call(lambda: self._attempt(argv, stage, cwd, timeout))
        return self._finished(argv, stage, done, check=check)

    def _attempt(
        self,
        argv: Sequence[str],
        stage: str,
        cwd: Path | None,
        timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        """Run an executable once.

        Returns:
            The completed process, whatever its exit status.

        Raises:
            FileNotFoundError: The executable cannot be resolved.
            InterruptedError: The dispatch cancelled its commands.

        """
        resolved: str | None = shutil.which(argv[0]) if argv else None
        if resolved is None:
            message = f"executable not found: {argv[0] if argv else '<empty argv>'}"
            raise FileNotFoundError(message)
        try:
            return self._execute_command([resolved, *argv[1:]], cwd, timeout)
        except InterruptedError:
            raise
        except subprocess.TimeoutExpired as exc:
            raise self.failure(stage, TOOL_TIMEOUT_CAUSE, {"argv": list(argv), "exception": repr(exc)}) from exc
        except ConnectionError as exc:
            raise self.failure(stage, NETWORK_CAUSE, {"argv": list(argv), "exception": repr(exc)}) from exc
        except OSError as exc:
            raise self.failure(stage, OTHER_CAUSE, {"argv": list(argv), "exception": repr(exc)}) from exc

    def _finished(
        self,
        argv: Sequence[str],
        stage: str,
        done: subprocess.CompletedProcess[str],
        *,
        check: bool,
    ) -> CommandResult:
        """Record a completed process as a command result; with ``check``, a non-zero exit fails the step.

        Returns:
            The result.

        """
        result: CommandResult = CommandResult(tuple(argv), done.returncode, done.stdout, done.stderr)
        if check and result.exit:
            raise self.failure(stage, OTHER_CAUSE, result.to_json())
        return result

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def portfolio(
        self,
        stage: str,
        operation: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Call a statically selected portfolio operation with its actual signature, serialized.

        The operation runs under the process's portfolio lock, because it may change shared
        state; a call that only reads goes through :meth:`portfolio_read`. The time spent waiting
        for the lock is recorded in the work directory's wait metrics (the directory that holds
        this boundary's evidence directory).

        Returns:
            The actual producer result with its statically declared return type preserved.

        Raises:
            TypeError: The dispatch arguments have invalid types.

        """
        if not isinstance(stage, str) or not callable(operation):
            message: str = "Portfolio dispatch requires a string stage and a callable operation"
            raise TypeError(message)

        def serialized() -> R:
            asked: float = time.monotonic()
            with _PORTFOLIO_LOCK:
                wait_meter(self.evidence.parent).waited("portfolio-lock", time.monotonic() - asked)
                return operation(*args, **kwargs)

        return self._call(stage, repr(operation), serialized)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    async def beads(
        self,
        stage: str,
        operation: Callable[P, Coroutine[object, object, R]],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Await a beads operation over the async port, with its failure classified as :meth:`portfolio` classifies it.

        No lock is taken: ``bd`` serializes its own writes, and a write that refreshes its inputs first
        is retried whole through :meth:`retried`.

        Returns:
            The operation's result.

        Raises:
            StepError: The operation failed; content failures carry no code-defect cause.
            TypeCheckError: A runtime contract failed.

        """
        try:
            return await operation(*args, **kwargs)
        except StepError, TypeCheckError:
            raise
        except Exception as exc:
            failure: StepError = self._raised(stage, exc, {"operation": repr(operation)})
            if _content_error(exc):
                raise failure from None
            raise failure from exc

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def portfolio_read(
        self,
        stage: str,
        operation: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Call a read-only portfolio operation and return its value, without the portfolio lock.

        For an operation that only reads (a tracker or matrix file read, or a computation over
        values it is handed) and changes no shared state; anything that may write goes through
        :meth:`portfolio`. Failures are classified as :meth:`portfolio` classifies them.

        Returns:
            The operation's result.

        Raises:
            TypeError: The dispatch arguments have invalid types.

        """
        if not isinstance(stage, str) or not callable(operation):
            message: str = "Portfolio read requires a string stage and a callable operation"
            raise TypeError(message)
        return self._call(stage, repr(operation), partial(operation, *args, **kwargs))

    def _call[T](self, stage: str, operation: str, call: Callable[[], T]) -> T:
        """Run a portfolio call with its diagnostics on stderr and its failure classified.

        ``operation`` describes the operation in the failure's evidence.

        Returns:
            The call's result.

        Raises:
            StepError: The operation failed; content failures carry no code-defect cause.
            TypeCheckError: A runtime contract failed.

        """
        try:
            with _STDOUT.diverted():
                return call()
        except StepError, TypeCheckError:
            raise
        except Exception as exc:
            failure: StepError = self._raised(stage, exc, {"operation": operation})
            if _content_error(exc):
                raise failure from None
            raise failure from exc

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def git(
        self,
        repo: Path,
        args: list[str],
        *,
        stage: str,
        branch: str = "main",
        remote: str = "origin",
    ) -> CommandResult:
        """Retry index contention and structurally verified push divergence.

        Returns:
            The successful Git command result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if (
            not (isinstance(repo, Path))
            or not (isinstance(args, list))
            or not (isinstance(stage, str))
            or not (isinstance(branch, str))
            or not (isinstance(remote, str))
        ):
            argument_error: str = "git: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)

        def attempt() -> CommandResult:
            result: CommandResult = self.command(
                ["git", *args],
                stage=stage,
                cwd=repo,
                timeout=seconds("ATW_GIT_TIMEOUT", 120),
                check=False,
            )
            if not result.exit:
                return result
            lock: CommandResult = self.command(
                ["git", "rev-parse", "--git-path", "index.lock"],
                stage=stage,
                cwd=repo,
            )
            if (repo / lock.stdout.strip()).exists():
                raise self.failure(stage, CONTENTION_CAUSE, result.to_json())
            if args and args[0] == "push":
                self.command(
                    ["git", "fetch", remote],
                    stage=stage,
                    cwd=repo,
                    timeout=seconds("ATW_GIT_TIMEOUT", 120),
                )
                ancestor: CommandResult = self.command(
                    [
                        "git",
                        "merge-base",
                        "--is-ancestor",
                        f"{remote}/{branch}",
                        "HEAD",
                    ],
                    stage=stage,
                    cwd=repo,
                    check=False,
                )
                if ancestor.exit == 1:
                    self.git(repo, ["pull", "--rebase", "--autostash", remote, branch], stage=stage)
                    raise self.failure(stage, CONTENTION_CAUSE, result.to_json())
                if ancestor.exit:
                    raise self.failure(stage, OTHER_CAUSE, ancestor.to_json())
            raise self.failure(stage, OTHER_CAUSE, result.to_json())

        return retry_call(attempt)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def operation[T](self, stage: str, action: Callable[[], T]) -> T:
        """Retry a whole operation whose body refreshes its inputs before writing.

        For a Story write the body loads beadgraph first, then calls write_story;
        this avoids retrying a create whose first attempt may already have applied.

        Returns:
            The successful operation result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(stage, str)) or not (callable(action)):
            argument_error: str = "operation: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)

        def attempt() -> T:
            try:
                return action()
            except StepError, TypeCheckError:
                raise
            except Exception as exc:
                failure: StepError = self._raised(stage, exc, {})
                if _content_error(exc):
                    raise failure from None
                raise failure from exc

        return retry_call(attempt)

    async def retried[T](self, stage: str, action: Callable[[], Coroutine[object, object, T]]) -> T:
        """Retry a whole async operation whose body refreshes its inputs before writing, as :meth:`operation` does.

        A failure that is not a ``StepError`` is raised as one; a transient one is retried (:func:`retry_async`).

        Returns:
            The successful operation result.

        """

        async def attempt() -> T:
            try:
                return await action()
            except StepError, TypeCheckError:
                raise
            except Exception as exc:
                failure: StepError = self._raised(stage, exc, {})
                if _content_error(exc):
                    raise failure from None
                raise failure from exc

        return await retry_async(attempt)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def polyrepo(
        self,
        args: Sequence[str],
        *,
        stage: str,
        timeout: float = 300,
        retry: bool = True,
        check: bool = True,
    ) -> CommandResult:
        """Run the configured plugin's repository CLI directly.

        With ``retry`` False it runs once, with no transient retry: for a command whose first
        attempt may have made something a second attempt would find.

        Returns:
            The repository CLI result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        _command_arguments(args, timeout)
        if not isinstance(stage, str) or not isinstance(retry, bool) or not isinstance(check, bool):
            argument_error: str = "polyrepo: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        script: Path = self.plugin / "skills/polyrepo-repo/scripts/polyrepo.py"
        argv: list[str] = ["uv", "run", str(script), *args, "--json"]
        if retry:
            return self.command(argv, stage=stage, timeout=timeout, check=check)
        return self._finished(argv, stage, self._attempt(argv, stage, None, timeout), check=check)

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def cdk(
        self,
        subcommand: str,
        args: Sequence[str],
        *,
        target: DeploymentTarget,
        stage: str,
        timeout: float = 300,
    ) -> CommandResult:
        """Keep the AWS profile explicit and immediately after the subcommand, then the target environment.

        Returns:
            The CDK command result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if (
            not (isinstance(subcommand, str))
            or not isinstance(target, DeploymentTarget)
            or not (isinstance(stage, str))
        ):
            argument_error: str = "cdk: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        _command_arguments(args, timeout)
        return self.command(
            ["cdk", subcommand, "--profile", target.profile, "--context", f"env={target.environment}", *args],
            cwd=target.repository,
            stage=stage,
            timeout=timeout,
        )
