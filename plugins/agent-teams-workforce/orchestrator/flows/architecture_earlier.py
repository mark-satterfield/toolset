"""The step that recorded files an earlier form of the pipeline produced for a PRD's architecture.

An Epic whose architecture work was under way when the pipeline took its present form may have, under
the Architecture container of its journal, done steps that hold the files that earlier form wrote: a
survey, round plans, specialists' results, draft documents. The architect is not handed those files:
they are unapproved copies and summaries of the architecture from a pipeline that no longer runs, and
the matrix and the arc42 documents are the architect's sources.

Such a step has a script key, so the runner has code for it. That code runs only when the owner asks
for a start at or before the step, which resets it: it then records nothing, because nothing writes
those files again.
"""

from __future__ import annotations

from orchestrator.core.journal_registry import script_step
from orchestrator.core.journal_steps import Completion, StepRun
from orchestrator.flows.architecture_files import EARLIER_WORK


@script_step(EARLIER_WORK)
def earlier_work(_run: StepRun) -> Completion:
    """Run a step that recorded earlier work after it was reset.

    Returns:
        A completion with no artifact: no step of the pipeline writes those files again.

    """
    return Completion()
