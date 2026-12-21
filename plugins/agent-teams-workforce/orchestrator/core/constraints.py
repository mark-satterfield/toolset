"""One standing section 2 snapshot shared by overlapping reasoning sessions.

The guard's own work (the ``flock`` wait, the snapshot, the check and the restore) is blocking and
runs on a worker thread; the session it guards runs on the item's loop between the two.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    import contracts

    from orchestrator.core.tools import CommandResult

import hashlib
import json
import os
import shutil
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import archstate
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type, typechecked

from .handback_contract import CONTENTION_CAUSE, OTHER_CAUSE
from .io import JsonValue, json_object, write_json
from .models import StepError
from .tools import Tools

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.locks import LockTimeoutError, file_lock  # isort: skip - the orchestrator package puts lib/ on sys.path

SECTION2_GUARD: Final = "section2-guard"
"""The folder, in ``ATW_STATE_DIR``, of the guard that keeps agents from writing section 2."""


class ConstraintsWrittenError(StepError):
    """A guarded session wrote the owner's architecture constraints; the write was restored."""


class Section2Guard:
    """Detect changes to owner-managed architecture constraints during sessions."""

    @typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
    def __init__(self, arch: Path, tools: Tools, stop: Callable[[], None]) -> None:
        """Bind the shared snapshot location and the session-stop callback.

        Raises:
            TypeError: An argument violates the declared input contract.

        """
        if not (isinstance(arch, Path)) or not (isinstance(tools, Tools)) or not (callable(stop)):
            argument_error: str = "__init__: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        self.arch: Path = arch.resolve()
        self.tools: Tools = tools
        self.stop: Callable[[], None] = stop
        key: str = hashlib.sha256(str(self.arch).encode()).hexdigest()[:16]
        self.root: Path = env.path(env.Var.STATE_DIR) / SECTION2_GUARD / key
        self.live: Path = self.root / "live"
        self.live.mkdir(parents=True, exist_ok=True)

    async def _git(self, *args: str) -> str:
        return (
            await self.tools.command(
                ["git", "-C", str(self.arch), *args],
                stage="constraints-written",
            )
        ).stdout.strip()

    async def _take(self) -> dict[str, JsonValue]:
        stage: str = "constraints-written"
        value: dict[str, JsonValue] = json_object(
            await self.tools.portfolio(
                "constraints-written",
                archstate.snapshot_constraints,
                str(self.arch),
                keep=True,
            ),
        )
        if value.get("error") or value.get("gitError"):
            raise self.tools.failure(stage, OTHER_CAUSE, value)
        value["head"] = await self._git("rev-parse", "HEAD")
        kept: Path = self.root / "kept"
        if await asyncio.to_thread(kept.exists):
            shutil.rmtree(kept)
        shutil.move(check_type(value["kept"], str), kept)
        value["kept"] = str(kept)
        write_json(self.root / "snapshot.json", value)
        return value

    def _prune(self) -> None:
        path: Path
        for path in self.live.iterdir():
            data: dict[str, JsonValue] = json_object(json.loads(path.read_text(encoding="utf-8")))
            try:
                os.kill(check_type(data["pid"], int), 0)
            except ProcessLookupError:
                path.unlink()

    async def _check(self) -> None:
        stage: str = "constraints-written"
        saved: dict[str, JsonValue] = json_object(json.loads((self.root / "snapshot.json").read_text(encoding="utf-8")))
        now: dict[str, JsonValue] = json_object(
            await self.tools.portfolio("constraints-written", archstate.snapshot_constraints, str(self.arch)),
        )
        if now.get("error") or now.get("gitError"):
            raise self.tools.failure(stage, OTHER_CAUSE, now)
        if all(saved.get(key) == now.get(key) for key in ("digest", "exists", "gitStatus")):
            return
        head: str = await self._git("rev-parse", "HEAD")
        folder: str = str(self.arch / "arc42/02-architecture-constraints")
        commits: str = await self._git(
            "log",
            "--format=%B%x00",
            f"{saved['head']}..{head}",
            "--",
            folder,
        )
        ancestor: CommandResult = await self.tools.command(
            [
                "git",
                "-C",
                str(self.arch),
                "merge-base",
                "--is-ancestor",
                check_type(saved["head"], str),
                head,
            ],
            stage="constraints-written",
            check=False,
        )
        if (
            not now["gitStatus"]
            and head != saved["head"]
            and ancestor.exit == 0
            and commits
            and not any(line.startswith("Pipeline-Run:") for line in commits.splitlines())
        ):
            await self._take()
            return
        changed: Path = self.root / ("changed-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
        source: Path = Path(check_type(now["folder"], str))
        if await asyncio.to_thread(source.exists):
            shutil.copytree(source, changed)
        else:
            (await asyncio.to_thread(changed.mkdir))
        sessions: dict[str, dict[str, JsonValue]] = {
            p.name: json_object(json.loads(p.read_text(encoding="utf-8"))) for p in self.live.iterdir()
        }
        result: contracts.ConstraintRestore | contracts.FileError = await self.tools.portfolio(
            "constraints-written",
            archstate.restore_constraints,
            str(self.arch),
            check_type(saved["kept"], str),
        )
        restore: dict[str, JsonValue]
        if "error" in result:
            error: object = result.get("error")
            if not isinstance(error, str):
                message: str = "Constraint restore error must be a string"
                raise TypeError(message)
            restore = {"error": error}
        else:
            restore = {
                "folder": result["folder"],
                "written": list(result["written"]),
                "deleted": list(result["deleted"]),
                "summary": dict(result["summary"]),
            }
        if (
            not saved["exists"]
            and (await asyncio.to_thread(source.exists))
            and not any(await asyncio.to_thread(source.iterdir))
        ):
            (await asyncio.to_thread(source.rmdir))
        raise ConstraintsWrittenError(
            stage,
            OTHER_CAUSE,
            self.tools.failure(
                stage,
                OTHER_CAUSE,
                {"changedCopy": str(changed), "sessions": sessions, "restore": restore},
            ).evidence,
        )

    @asynccontextmanager
    async def session(self, session_id: str) -> AsyncGenerator[None]:
        """Guard one session against writes to the owner's constraints.

        Yields:
            Control while the session is registered with the shared guard.

        Raises:
            TypeError: An argument violates the declared input contract.
            ConstraintsWrittenError: The session wrote the constraints; the write was restored
                and every session of the dispatch stopped.

        """
        if not (isinstance(session_id, str)):
            argument_error: str = "session: arguments do not satisfy the declared input contract"
            raise TypeError(argument_error)
        marker: Path = self.live / session_id
        wait: float = env.seconds(env.Var.ARCH_LOCK_WAIT)
        await self._guarded(self._register, marker, wait)
        try:
            yield
        finally:
            try:
                await self._guarded(self._finish, marker, wait)
            except ConstraintsWrittenError:
                self.stop()
                raise

    async def _guarded(
        self,
        operation: Callable[[Path, float], Coroutine[object, object, None]],
        marker: Path,
        wait: float,
    ) -> None:
        """Run one operation of the guard, its failures as ``StepError``.

        Raises:
            StepError: A lock wait timed out (``contention``) or the operation failed.
            TypeCheckError: A runtime contract failed.

        """
        stage: str = "constraints-written"
        try:
            await operation(marker, wait)
        except LockTimeoutError as exc:
            raise StepError(stage, CONTENTION_CAUSE, (str(exc),)) from exc
        except StepError, TypeCheckError:
            raise
        except Exception as exc:
            raise self.tools.failure(stage, OTHER_CAUSE, {"error": repr(exc)}) from exc

    async def _register(self, marker: Path, wait: float) -> None:
        async with file_lock(self.root / "guard.lock", wait):
            self._prune()
            if not any(self.live.iterdir()):
                await self._take()
            write_json(marker, {"pid": os.getpid()})

    async def _finish(self, marker: Path, wait: float) -> None:
        async with file_lock(self.root / "guard.lock", wait):
            try:
                await self._check()
            finally:
                (await asyncio.to_thread(marker.unlink, missing_ok=True))
