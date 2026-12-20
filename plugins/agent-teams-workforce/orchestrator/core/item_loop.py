"""The item process's one event loop, reached from step code that still runs on a worker thread.

``run.py`` binds the loop the flow runs on. A step whose code is still synchronous runs on a worker
thread (``asyncio.to_thread``); when it needs a port, which is async, it hands the coroutine to
:func:`wait`, which runs it on the item's loop and blocks the worker thread until it ends. Code that
is itself a coroutine awaits the port directly and never calls :func:`wait`.
"""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Coroutine

_bound: list[tuple[asyncio.AbstractEventLoop, int]] = []


def bind(loop: asyncio.AbstractEventLoop) -> None:
    """Name the loop the item's flow runs on, from the thread that runs it.

    Args:
        loop: The running loop.

    """
    _bound[:] = [(loop, threading.get_ident())]


def wait[T](operation: Coroutine[object, object, T]) -> T:
    """Run a coroutine on the item's loop from a worker thread, and return its result.

    In a process with no bound loop (a command run by hand), the coroutine runs on a loop of its own.

    Args:
        operation: The coroutine.

    Returns:
        What the coroutine returned.

    Raises:
        RuntimeError: Called on the loop's own thread, where the caller must await instead.

    """
    if not _bound:
        return asyncio.run(operation)
    loop, owner = _bound[0]
    if threading.get_ident() == owner:
        operation.close()
        message: str = "item_loop.wait called on the event loop's thread; await the coroutine instead"
        raise RuntimeError(message)
    return asyncio.run_coroutine_threadsafe(operation, loop).result()
