"""Read and write ``run_progress``: the steps of a bead's current flow that are complete."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Protocol

from atw.beads.model import KEY_RUN_PROGRESS, Bead, BeadChange


class BeadUpdates(Protocol):
    """The one call that records progress: every :class:`atw.ports.Beads` has it."""

    async def update(self, bead_id: str, change: BeadChange, *, if_assignee: str | None = None) -> bool:
        """Apply a change; False when ``if_assignee`` no longer held and nothing was written."""
        ...


class ProgressFormatError(ValueError):
    """``run_progress`` holds text that is not a progress record."""


@dataclass(frozen=True)
class Progress:
    """The flow a bead's progress belongs to, and its completed step keys in order."""

    flow: str
    done: tuple[str, ...] = ()

    def with_step(self, step: str) -> Progress:
        """Return the progress with one more completed step.

        Args:
            step: The step key.

        Returns:
            The new progress; unchanged when the step is already done.

        """
        if step in self.done:
            return self
        return Progress(self.flow, (*self.done, step))

    def text(self) -> str:
        """Return the metadata value.

        Returns:
            JSON text ``{"flow": ..., "done": [...]}``.

        """
        return json.dumps({"flow": self.flow, "done": list(self.done)}, separators=(",", ":"))


def parse_progress(text: str) -> Progress | None:
    """Parse a ``run_progress`` value.

    Args:
        text: The value; empty means no progress.

    Returns:
        The progress, or None when the value is empty.

    Raises:
        ProgressFormatError: The value is not a progress record.

    """
    if not text:
        return None
    try:
        document: object = json.loads(text)
    except json.JSONDecodeError as error:
        message: str = f"run_progress is not JSON: {text!r}"
        raise ProgressFormatError(message) from error
    flow: object = document.get("flow") if isinstance(document, dict) else None
    done: object = document.get("done") if isinstance(document, dict) else None
    if not isinstance(flow, str) or not isinstance(done, list) or not all(isinstance(step, str) for step in done):
        message = f"run_progress is not {{flow, done}}: {text!r}"
        raise ProgressFormatError(message)
    return Progress(flow, tuple(str(step) for step in done))


def read_progress(bead: Bead, flow: str) -> Progress:
    """Return the bead's progress in a flow; an empty progress when it has none for that flow.

    Args:
        bead: The bead.
        flow: The flow the item process runs.

    Returns:
        The progress.

    """
    recorded: Progress | None = parse_progress(bead.meta(KEY_RUN_PROGRESS))
    if recorded is None or recorded.flow != flow:
        return Progress(flow)
    return recorded


async def write_progress(beads: BeadUpdates, bead_id: str, progress: Progress) -> None:
    """Write ``run_progress`` in one ``bd update``.

    Args:
        beads: The beads port.
        bead_id: The bead.
        progress: The progress to record.

    """
    await beads.update(bead_id, BeadChange(set_metadata={KEY_RUN_PROGRESS: progress.text()}))
