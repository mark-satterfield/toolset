"""The bounded file lock around the pipeline's blocking-edge write, and the timeouts its callers read."""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from . import portfolio_bootstrap  # ruff: ignore[unused-import] -- sets sys.path

# isort: split
from typeguard import CollectionCheckStrategy, typechecked

from atw import env  # isort: skip - portfolio_bootstrap above puts lib/ on sys.path

#: The characters of a holder's command kept in the lock file.
HOLDER_KEPT = 200


class LockTimeoutError(TimeoutError):
    """A measured lock wait expired, without interpreting a command's stderr."""


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def control_repo() -> Path:
    """Resolve the shared control repository for all lock clients.

    Returns:
        The repository ``ATW_CONTROL_REPO`` names.

    """
    return env.path(env.Var.CONTROL_REPO).expanduser().resolve()


@contextmanager
@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def file_lock(path: Path, wait: float, holder: str | None = None) -> Generator[None]:
    """Acquire an exclusive flock with a bounded wait.

    With ``holder``, the lock file names this process and what it runs (``<pid> <holder>``)
    while the lock is held, so a waiter that times out can name the holder.

    Yields:
        Control while the exclusive lock is held.

    Raises:
        LockTimeoutError: The measured wait limit expires.

    """
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    with path.open("a", encoding="utf-8") as handle:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(str(path)) from exc
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        try:
            if holder is not None:
                handle.truncate(0)
                handle.write(f"{os.getpid()} {' '.join(holder.split())[:HOLDER_KEPT]}\n")
                handle.flush()
            yield
        finally:
            if holder is not None:
                handle.truncate(0)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
