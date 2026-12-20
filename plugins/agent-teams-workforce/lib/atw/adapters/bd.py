"""``BdCli``: the stateless async :class:`atw.ports.Beads` adapter over the ``bd`` command.

Calls are made freely: there is no semaphore, lock or pool in front of any call; beads' atomic
claim is the one exclusion on a bead. A call that fails because the database was busy or the
connection to the server dropped is run again after a backoff that awaits a ``call_later``
future, never a sleep of the thread. A write is retried only when the error proves the write never
reached the server.
"""

from __future__ import annotations

import asyncio
import builtins
import contextvars
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.beads.model import Bead, BeadChange, BeadSpec, Edge
from atw.command import CommandResult, run_command

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

BD: Final = "bd"
READ_COMMANDS: Final[frozenset[str]] = frozenset({"list", "ready", "show", "sql"})
CONTENTION: Final[re.Pattern[str]] = re.compile(
    r"migration lock unavailable|database is locked(?! to writes)|another process holds the exclusive lock|"
    r"serialization failure|try restarting transaction|lock wait timeout exceeded|deadlock found|"
    r"timeout acquiring lock|a maintenance operation is running|workspace gate busy",
    re.IGNORECASE,
)
NEVER_REACHED: Final[re.Pattern[str]] = re.compile(
    r"failed to open database|connection refused|dial tcp[^\n]*i/o timeout",
    re.IGNORECASE,
)
READ_CONNECTION: Final[re.Pattern[str]] = re.compile(
    r"i/o timeout|invalid connection|bad connection|failed to acquire connection|context deadline exceeded|"
    r"context canceled|flushed pending batch commit on shutdown|\A\s*\Z",
    re.IGNORECASE,
)
NEVER_RETRIED: Final[re.Pattern[str]] = re.compile(
    r"write commit result indeterminate|not retried to avoid double-apply",
    re.IGNORECASE,
)
ATTEMPTS: Final = 6
TIMED_OUT: Final = "timed out"
BASE_DELAY: Final = 2.0
DELAY_CAP: Final = 30.0
GUARD_FAILED_EXIT: Final = 13
ALREADY_CLAIMED: Final[re.Pattern[str]] = re.compile(r"already (claimed|assigned)|claimed by", re.IGNORECASE)


class BdError(RuntimeError):
    """A ``bd`` command failed; the message holds its command line, exit code and stderr."""


def retryable(subcommand: str, result: CommandResult) -> bool:
    """Decide whether a failed call may run again.

    Args:
        subcommand: The bd subcommand (``list``, ``update``, ...).
        result: The failed call.

    Returns:
        True when the database was busy, the call never reached the server, or a read lost its connection.

    """
    text: str = result.stderr + result.stdout
    if NEVER_RETRIED.search(text):
        return False
    if CONTENTION.search(text) or NEVER_REACHED.search(text):
        return True
    return subcommand in READ_COMMANDS and (result.timed_out or bool(READ_CONNECTION.search(text)))


async def _backoff(attempt: int) -> None:
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    waited: asyncio.Future[None] = loop.create_future()
    delay: float = min(DELAY_CAP, BASE_DELAY * 2 ** (attempt - 1))
    loop.call_later(delay, waited.set_result, None, context=contextvars.copy_context())
    await waited


@dataclass(frozen=True)
class BdCli:
    """The real Beads adapter: every method one ``bd`` call (or one per retry)."""

    cwd: Path | None = None

    async def _once(self, argv: Sequence[str], ok_codes: frozenset[int], stdin: bytes | None) -> CommandResult:
        return await run_command(
            argv,
            time_limit=env.seconds(env.Var.BD_TIMEOUT),
            cwd=self.cwd,
            ok_codes=ok_codes,
            stdin=stdin,
        )

    async def _run(
        self,
        arguments: Sequence[str],
        *,
        ok_codes: frozenset[int] = frozenset({0}),
        stdin: bytes | None = None,
    ) -> CommandResult:
        argv: list[str] = [BD, *arguments]
        result: CommandResult = await self._once(argv, ok_codes, stdin)
        for attempt in range(1, ATTEMPTS):
            if result.returncode in ok_codes or not retryable(arguments[0], result):
                break
            await _backoff(attempt)
            result = await self._once(argv, ok_codes, stdin)
        if result.returncode not in ok_codes or result.timed_out:
            ended: str = TIMED_OUT if result.timed_out else f"exited {result.returncode}"
            message: str = f"{' '.join(argv)} {ended}: {result.stderr.strip()}"
            raise BdError(message)
        return result

    async def _beads(self, arguments: Sequence[str]) -> builtins.list[Bead]:
        result: CommandResult = await self._run(arguments)
        parsed: object = json.loads(result.stdout or "[]")
        items: builtins.list[object] = parsed if isinstance(parsed, builtins.list) else [parsed]
        return [Bead.from_json(item) for item in items]

    async def ready(
        self,
        *,
        type: str,  # ruff: ignore[builtin-parameter-shadowing] - bd's own flag name
        parent: str | None = None,
        labels: Sequence[str] = (),
        exclude_labels: Sequence[str] = (),
    ) -> builtins.list[Bead]:
        """List the ready beads (``bd ready``) matching the filters, unlimited.

        Returns:
            The beads.

        """
        arguments: builtins.list[str] = ["ready", "--type", type, "--limit", "0", "--json"]
        arguments += ["--parent", parent] if parent else []
        arguments += [part for label in labels for part in ("--label", label)]
        arguments += [part for label in exclude_labels for part in ("--exclude-label", label)]
        return await self._beads(arguments)

    async def list(  # ruff: ignore[too-many-parameters] - one keyword per bd filter
        self,
        *,
        type: str | None = None,  # ruff: ignore[builtin-parameter-shadowing] - bd's own flag name
        status: str | None = None,
        parent: str | None = None,
        labels: Sequence[str] = (),
        exclude_labels: Sequence[str] = (),
        has_metadata_key: str | None = None,
        metadata_fields: Mapping[str, str] | None = None,
        ids: Sequence[str] = (),
        include_closed: bool = False,
        brief: bool = False,
    ) -> builtins.list[Bead]:
        """List the beads (``bd list``) matching the filters, unlimited.

        Returns:
            The beads.

        """
        arguments: builtins.list[str] = ["list", "--limit", "0", "--json"]
        arguments += ["--id", ",".join(ids)] if ids else []
        arguments += ["--all"] if include_closed else []
        arguments += ["--brief"] if brief else []
        arguments += ["--type", type] if type else []
        arguments += ["--status", status] if status else []
        arguments += ["--parent", parent] if parent else []
        arguments += ["--has-metadata-key", has_metadata_key] if has_metadata_key else []
        arguments += [part for label in labels for part in ("--label", label)]
        arguments += [part for label in exclude_labels for part in ("--exclude-label", label)]
        fields: Mapping[str, str] = metadata_fields or {}
        arguments += [part for key, value in fields.items() for part in ("--metadata-field", f"{key}={value}")]
        return await self._beads(arguments)

    async def sql(self, query: str) -> builtins.list[Mapping[str, object]]:
        """Run one read-only SQL query (``bd sql --readonly --json``).

        Returns:
            The rows.

        Raises:
            BdError: bd printed something other than a list of rows.

        """
        result: CommandResult = await self._run(["sql", "--readonly", "--json", query])
        rows: object = json.loads(result.stdout or "[]")
        if not isinstance(rows, builtins.list):
            message: str = f"bd sql {query!r} printed no list of rows"
            raise BdError(message)
        objects: builtins.list[dict[object, object]] = [row for row in rows if isinstance(row, dict)]
        if len(objects) != len(rows):
            message = f"bd sql {query!r} printed a row that is not an object"
            raise BdError(message)
        return [{str(key): value for key, value in row.items()} for row in objects]

    async def show(self, bead_id: str) -> Bead:
        """Read one bead.

        Returns:
            The bead.

        Raises:
            BdError: bd printed no bead.

        """
        beads: builtins.list[Bead] = await self._beads(["show", bead_id, "--json"])
        if not beads:
            message: str = f"bd show {bead_id} printed no bead"
            raise BdError(message)
        return beads[0]

    async def create(self, spec: BeadSpec) -> Bead:
        """Create one bead with ``bd create``; a child never inherits its parent's labels.

        Returns:
            The created bead.

        """
        arguments: builtins.list[str] = ["create", "--type", spec.kind, "--title", spec.title, "--json"]
        arguments += ["--description", spec.description]
        arguments += ["--parent", spec.parent, "--no-inherit-labels"] if spec.parent else []
        arguments += ["--labels", ",".join(spec.labels)] if spec.labels else []
        arguments += ["--metadata", json.dumps(dict(spec.metadata))] if spec.metadata else []
        arguments += ["--acceptance", spec.acceptance] if spec.acceptance else []
        arguments += ["--notes", spec.notes] if spec.notes else []
        return (await self._beads(arguments))[0]

    async def claim(self, bead_id: str, *, actor: str) -> bool:
        """Claim a bead atomically for the actor (``bd update --claim --actor``).

        Returns:
            True when claimed; False when another actor holds it.

        Raises:
            BdError: The claim failed for another reason than another actor holding the bead.

        """
        try:
            await self._run(["update", bead_id, "--claim", "--actor", actor, "--json"])
        except BdError as error:
            if ALREADY_CLAIMED.search(str(error)):
                return False
            raise
        return True

    async def update(self, bead_id: str, change: BeadChange, *, if_assignee: str | None = None) -> bool:
        """Apply a change in one ``bd update``.

        Returns:
            True when written; False when the ``--if-assignee`` guard no longer held.

        """
        arguments: builtins.list[str] = ["update", bead_id, *change.arguments(), "--json"]
        arguments += ["--if-assignee", if_assignee] if if_assignee is not None else []
        result: CommandResult = await self._run(arguments, ok_codes=frozenset({0, GUARD_FAILED_EXIT}))
        return result.returncode == 0

    async def comment(self, bead_id: str, text: str) -> None:
        """Add a comment (``bd comments add``)."""
        await self._run(["comments", "add", bead_id, text])

    async def add_edges(self, edges: Sequence[Edge]) -> None:
        """Add dependency edges in one ``bd dep add --file`` transaction.

        The per-edge check is skipped; bd still checks the whole graph once before it commits and
        refuses the transaction when an edge closes a cycle.
        """
        if not edges:
            return
        lines: str = "".join(
            json.dumps({"from": edge.from_id, "to": edge.to_id, "type": edge.type}) + "\n" for edge in edges
        )
        await self._run(["dep", "add", "--file", "-", "--no-cycle-check"], stdin=lines.encode())

    async def remove_edges(self, edges: Sequence[Edge]) -> None:
        """Remove dependency edges in one ``bd batch`` transaction."""
        if not edges:
            return
        lines: str = "".join(f"dep remove {edge.from_id} {edge.to_id}\n" for edge in edges)
        await self._run(["batch"], stdin=lines.encode())

    async def delete(self, bead_id: str) -> None:
        """Delete a bead (``bd delete --force``)."""
        await self._run(["delete", bead_id, "--force"])

    async def dolt_commit(self) -> None:
        """Commit the pending writes (``bd dolt commit``)."""
        await self._run(["dolt", "commit"])

    async def dolt_push(self) -> None:
        """Push to the remote (``bd dolt push``)."""
        await self._run(["dolt", "push"])
