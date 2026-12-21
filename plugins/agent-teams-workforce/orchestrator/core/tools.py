"""Deterministic calls with structured failures and one retry boundary."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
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
from atw import command as command_runner
from atw import env
from atw.adapters import bd as bd_adapter
from atw.adapters.bd import BdError
from beads_contract import ContractError
from contracts import JsonInput, JsonObject, json_value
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


async def retry_async[T](action: Callable[[], Coroutine[object, object, T]]) -> T:
    """Retry measured transient errors with three total attempts, waiting on the loop.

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
def env_path(var: env.Var) -> Path:
    """Resolve a required project path.

    Returns:
        The configured absolute path.

    Raises:
        StepError: The required variable is absent.

    """
    value: str | None = env.get(var)
    if value is None:
        stage: str = "input"
        raise StepError(stage, OTHER_CAUSE, (f"{var.value} is required",))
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
    root: Path = env_path(env.Var.ARCH_PATH)
    result: Path = (root / relative).resolve()
    stage: str = "input"
    if not result.is_relative_to(root):
        raise StepError(stage, OTHER_CAUSE, (f"path escapes {env.Var.ARCH_PATH.value}: {relative}",))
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
    async def command(
        self,
        argv: Sequence[str],
        *,
        stage: str,
        cwd: Path | None = None,
        time_limit: float = 120,
        check: bool = True,
    ) -> CommandResult:
        """Run an executable through ``atw.command.run_command`` with a finite time limit and bounded retries.

        Returns:
            The executable result.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(stage, str)) or not (isinstance(cwd, Path) or cwd is None) or not (isinstance(check, bool)):
            argument_error: str = "command: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        _command_arguments(argv, time_limit)
        done: command_runner.CommandResult = await retry_async(lambda: self._attempt(argv, stage, cwd, time_limit))
        return self._finished(argv, stage, done, check=check)

    async def _attempt(
        self,
        argv: Sequence[str],
        stage: str,
        cwd: Path | None,
        time_limit: float,
    ) -> command_runner.CommandResult:
        """Run an executable once; a command killed at its time limit fails with a retryable timeout.

        Returns:
            The command's result, whatever its exit status.

        Raises:
            FileNotFoundError: The executable cannot be resolved.

        """
        resolved: str | None = shutil.which(argv[0]) if argv else None
        if resolved is None:
            message = f"executable not found: {argv[0] if argv else '<empty argv>'}"
            raise FileNotFoundError(message)
        done: command_runner.CommandResult = await command_runner.run_command(
            [resolved, *argv[1:]],
            time_limit=time_limit,
            cwd=cwd,
            ok_codes=frozenset(range(256)),
        )
        if done.timed_out:
            facts: dict[str, JsonInput] = {"argv": list(argv), "timeLimit": time_limit, "stderr": done.stderr}
            raise self.failure(stage, TOOL_TIMEOUT_CAUSE, facts)
        return done

    def _finished(
        self,
        argv: Sequence[str],
        stage: str,
        done: command_runner.CommandResult,
        *,
        check: bool,
    ) -> CommandResult:
        """Record a finished command as a command result; with ``check``, a non-zero exit fails the step.

        Returns:
            The result.

        """
        result: CommandResult = CommandResult(tuple(argv), done.returncode, done.stdout, done.stderr)
        if check and result.exit:
            raise self.failure(stage, OTHER_CAUSE, result.to_json())
        return result

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    async def portfolio(
        self,
        stage: str,
        operation: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Call a statically selected portfolio operation, serialized, on a worker thread.

        The operation is synchronous code that reads and writes files and may run programs, so it
        runs on ``asyncio.to_thread`` and the loop keeps running. It runs under the process's
        portfolio lock, because it may change shared state; a call that only reads goes through
        :meth:`portfolio_read`. The time spent waiting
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

        return await asyncio.to_thread(self._call, stage, repr(operation), serialized)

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
    async def portfolio_read(
        self,
        stage: str,
        operation: Callable[P, R],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Call a read-only portfolio operation on a worker thread, without the portfolio lock.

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
        return await asyncio.to_thread(self._call, stage, repr(operation), partial(operation, *args, **kwargs))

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
    async def git(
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

        async def attempt() -> CommandResult:
            result: CommandResult = await self.command(
                ["git", *args],
                stage=stage,
                cwd=repo,
                time_limit=env.seconds(env.Var.GIT_TIMEOUT),
                check=False,
            )
            if not result.exit:
                return result
            lock: CommandResult = await self.command(
                ["git", "rev-parse", "--git-path", "index.lock"],
                stage=stage,
                cwd=repo,
            )
            if (repo / lock.stdout.strip()).exists():
                raise self.failure(stage, CONTENTION_CAUSE, result.to_json())
            if args and args[0] == "push":
                await self.command(
                    ["git", "fetch", remote],
                    stage=stage,
                    cwd=repo,
                    time_limit=env.seconds(env.Var.GIT_TIMEOUT),
                )
                ancestor: CommandResult = await self.command(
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
                    await self.git(repo, ["pull", "--rebase", "--autostash", remote, branch], stage=stage)
                    raise self.failure(stage, CONTENTION_CAUSE, result.to_json())
                if ancestor.exit:
                    raise self.failure(stage, OTHER_CAUSE, ancestor.to_json())
            raise self.failure(stage, OTHER_CAUSE, result.to_json())

        return await retry_async(attempt)

    async def retried[T](self, stage: str, action: Callable[[], Coroutine[object, object, T]]) -> T:
        """Retry a whole async operation whose body refreshes its inputs before writing.

        For a Story write the body loads beadgraph first, then calls write_story; this avoids retrying
        a create whose first attempt may already have applied. A failure that is not a ``StepError``
        is raised as one; a transient one is retried (:func:`retry_async`).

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
    async def polyrepo(
        self,
        args: Sequence[str],
        *,
        stage: str,
        time_limit: float = 300,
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
        _command_arguments(args, time_limit)
        if not isinstance(stage, str) or not isinstance(retry, bool) or not isinstance(check, bool):
            argument_error: str = "polyrepo: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        script: Path = self.plugin / "skills/polyrepo-repo/scripts/polyrepo.py"
        argv: list[str] = ["uv", "run", str(script), *args, "--json"]
        if retry:
            return await self.command(argv, stage=stage, time_limit=time_limit, check=check)
        return self._finished(argv, stage, await self._attempt(argv, stage, None, time_limit), check=check)
