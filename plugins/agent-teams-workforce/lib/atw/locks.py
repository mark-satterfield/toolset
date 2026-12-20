"""The plugin's three file locks, none on beads, all in ``$ATW_STATE_DIR``.

They serialise item processes' writes to the matrix file, GitHub repository creation, and one
Story's architecture correction. Each is an async context manager: the ``flock`` wait is a blocking
call, so it runs on ``loop.run_in_executor`` and the event loop keeps running while it waits.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import time
from typing import TYPE_CHECKING, Final

from atw import env

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

MATRIX_LOCK: Final = "matrix.lock"
BUILT_VERSION_LOCK: Final = "built-version.lock"
REPO_CREATE_PREFIX: Final = "repo-create-"
LOCK_SUFFIX: Final = ".lock"
RETRY_INTERVAL: Final = 0.5


class LockTimeoutError(TimeoutError):
    """Another process held the lock for the whole wait."""


def _acquire(path: Path, wait: float) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor: int = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline: float = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(descriptor)
                message: str = f"{path} was held by another process for {wait:.0f}s"
                raise LockTimeoutError(message) from None
            time.sleep(RETRY_INTERVAL)  # on the executor's worker thread, never the event loop
            continue
        return descriptor


def _release(descriptor: int) -> None:
    fcntl.flock(descriptor, fcntl.LOCK_UN)
    os.close(descriptor)


@contextlib.asynccontextmanager
async def file_lock(path: Path, wait: float) -> AsyncGenerator[None]:
    """Hold an exclusive flock on a file, waiting on a worker thread.

    Args:
        path: The lock file; created when missing and left in place.
        wait: Seconds to wait for another holder.

    Yields:
        Nothing; the lock is held inside the block.

    Raises:
        ValueError: ``wait`` is not positive.

    """
    if wait <= 0:
        message: str = f"lock wait must be positive, got {wait}"
        raise ValueError(message)
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    descriptor: int = await loop.run_in_executor(None, _acquire, path, wait)
    try:
        yield
    finally:
        _release(descriptor)


def matrix_lock() -> contextlib.AbstractAsyncContextManager[None]:
    """Return the lock around a write of the matrix file (wait ``ATW_ARCH_LOCK_WAIT``).

    Returns:
        The lock's context manager.

    """
    return file_lock(env.path(env.Var.STATE_DIR) / MATRIX_LOCK, env.seconds(env.Var.ARCH_LOCK_WAIT))


def repo_create_lock(name: str) -> contextlib.AbstractAsyncContextManager[None]:
    """Return the lock around the creation of one GitHub repository (wait ``ATW_REPO_CREATE_TIMEOUT``).

    Args:
        name: The repository's name; the lock is per name, case-folded.

    Returns:
        The lock's context manager.

    """
    path: Path = env.path(env.Var.STATE_DIR) / f"{REPO_CREATE_PREFIX}{name.casefold()}{LOCK_SUFFIX}"
    return file_lock(path, env.seconds(env.Var.REPO_CREATE_TIMEOUT))


def built_version_lock() -> contextlib.AbstractAsyncContextManager[None]:
    """Return the lock around a Story's architecture correction (wait ``ATW_BUILT_VERSION_LOCK_WAIT``).

    Returns:
        The lock's context manager.

    """
    return file_lock(env.path(env.Var.STATE_DIR) / BUILT_VERSION_LOCK, env.seconds(env.Var.BUILT_VERSION_LOCK_WAIT))
