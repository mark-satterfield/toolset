"""The item process: ``run.py <flow> --bead <id> --handback <path>``, one flow, one handback.

The SDLC process starts it for each claimed bead. Everything the flow needs besides the flow and
the bead comes from the bead and the ``ATW_*`` environment (``core/item_args.py``). Records go
through ``atw.log``, which writes them as the item process's events under the SDLC process.
SIGTERM (or SIGINT) cancels the flow, stops its child processes and writes the handback ``again``
with cause ``shutdown``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Final

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.core.io import work_directory
from orchestrator.core.item_args import KEYS, item_arguments
from orchestrator.core.item_outcome import clean_up, from_exception, from_result
from orchestrator.core.models import RunContext
from orchestrator.flows.prd_to_spec import run as elaborate
from orchestrator.flows.task_to_deploy import run as build_task

from atw import env  # isort: skip - the orchestrator package import above puts lib/ and the skill scripts on sys.path
from atw.adapters.bd import BdCli  # isort: skip
from atw.contracts import Handback, write_handback  # isort: skip
from atw.log import setup_item_logging  # isort: skip
from composites_contract import PRD_TO_SPEC, TASK_TO_DEPLOY  # isort: skip

if TYPE_CHECKING:
    from collections.abc import Callable

    from orchestrator.core.io import JsonValue

FLOWS: Final[dict[str, Callable[[RunContext], dict[str, JsonValue]]]] = {
    PRD_TO_SPEC: elaborate,
    TASK_TO_DEPLOY: build_task,
}
STOP_SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)
_LOGGER: logging.Logger = logging.getLogger(__name__)


def parser() -> argparse.ArgumentParser:
    """Build the item process's command-line parser.

    Returns:
        The parser for the flow, the bead and the handback path.

    """
    result: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    result.add_argument("flow", choices=sorted(FLOWS))
    result.add_argument("--bead", required=True)
    result.add_argument("--handback", required=True, type=Path)
    return result


async def _context(flow: str, bead: str) -> RunContext:
    control: Path = env.path(env.Var.CONTROL_REPO)
    work: Path = work_directory(control, bead)
    args: dict[str, JsonValue] = await item_arguments(BdCli(cwd=control), flow, bead, work)
    run_id: JsonValue = args[KEYS.KEY_EXECUTION_ID]
    return RunContext(bead, flow, args, work, str(run_id))


async def _run_flow(context: RunContext) -> Handback:
    """Run the synchronous flow on a worker thread until it ends or the process is told to stop.

    Returns:
        The flow's handback; ``again`` with cause ``shutdown`` when a stop signal cancelled it.

    """
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="flow")
    try:
        result: dict[str, JsonValue] = await loop.run_in_executor(executor, FLOWS[context.flow], context)
    except asyncio.CancelledError:
        _LOGGER.warning("stopped by a signal during %s", context.stage)
        clean_up(context)
        return Handback(outcome="again", stage=context.stage, cause="shutdown", message="stopped by a signal")
    except Exception as error:
        _LOGGER.exception("the flow failed during %s", context.stage)
        clean_up(context)
        return from_exception(context, error)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return from_result(result)


async def run_item(flow: str, bead: str) -> Handback:
    """Build the run context from the bead and the environment, then run the flow.

    A stop signal cancels this coroutine's task; the flow's own thread is left to end once its
    child processes are stopped.

    Args:
        flow: The flow.
        bead: The bead it works on.

    Returns:
        The handback to write.

    """
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    task: asyncio.Task[Handback] | None = asyncio.current_task()
    if task is not None:
        for number in STOP_SIGNALS:
            loop.add_signal_handler(number, task.cancel)
    try:
        context: RunContext = await _context(flow, bead)
    except asyncio.CancelledError:
        return Handback(outcome="again", stage="input", cause="shutdown", message="stopped by a signal")
    except Exception as error:
        _LOGGER.exception("the arguments of %s for %s could not be built", bead, flow)
        return from_exception(None, error)
    return await _run_flow(context)


def main(argv: list[str] | None = None) -> int:
    """Run the selected flow and write its handback.

    Args:
        argv: Command-line arguments; None reads ``sys.argv``.

    Returns:
        Zero once the handback is written.

    """
    options: argparse.Namespace = parser().parse_args(argv)
    setup_item_logging()
    handback: Handback = asyncio.run(run_item(str(options.flow), str(options.bead)))
    write_handback(Path(options.handback), handback)
    _LOGGER.info("handback %s written to %s", handback.outcome, options.handback)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
