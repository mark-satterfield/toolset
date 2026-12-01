"""Turn missing work that the decided design does not need into corrections of the text that asks for it.

The architect names each exact specification text that asks for the output, and what decides
otherwise. ``correction.specification`` proves each one before anything is written, and no text,
Story or Task is authored for the output. ``correction.apply`` records each text as a
``wrong-spec`` record for the same Tasks before it finishes the first record, so each Task goes
on waiting until the text it builds from is corrected.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import corrections
from orchestrator.core.agents import strict_json
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.models import StepError
from orchestrator.flows.build_sessions import latest
from orchestrator.flows.correction_design import read_decision
from orchestrator.flows.correction_review import settled_text
from orchestrator.flows.correction_state import DECISION, SPECIFICATION, record_file, runs_folder

if TYPE_CHECKING:
    from orchestrator.core.corrections import Correction, WrongSpecNeed
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_steps import StepRun
    from orchestrator.flows.correction_design import Replaced

REPLACED: Final = "replaced texts"
HEADING: Final[re.Pattern[str]] = re.compile(r"#{1,6}\s")


def _section(content: str, heading: str) -> str | None:
    """Read the exact text under a heading.

    Returns:
        The text up to the next heading, or the heading when nothing is under it; None when the
        document does not have the heading.

    """
    lines: list[str] = content.splitlines(keepends=True)
    start: int | None = next((number for number, line in enumerate(lines) if line.strip() == heading.strip()), None)
    if start is None:
        return None
    below: list[str] = lines[start + 1 :]
    end: int = next((number for number, line in enumerate(below) if HEADING.match(line)), len(below))
    return "".join(below[:end]).strip() or heading.strip()


def _need(run: StepRun, record: Correction, row: Replaced, design: dict[str, str]) -> WrongSpecNeed:
    """Describe one text that asks for the output, with the text that decides otherwise.

    Returns:
        The need of its ``wrong-spec`` record.

    Raises:
        StepError: The document that decides otherwise will not have the named heading.

    """
    authority: Path = Path(row["authority"]["path"]).resolve()
    heading: str = row["authority"]["heading"]
    proposed: str | None = design.get(str(authority))
    proof: str | None = _section(authority.read_text(encoding="utf-8") if proposed is None else proposed, heading)
    if proof is None:
        raise StepError(SPECIFICATION, OTHER_CAUSE, (f"{authority} will not have the heading {heading!r}",))
    return {
        "file": str(Path(row["file"]).resolve()),
        "wrongText": row["wrongText"],
        "reason": row["reason"],
        "authority": {"path": str(authority), "heading": heading, "text": proof},
        "matrixIds": record["need"]["matrixIds"],
        "evidence": [str(record_file(run)), check_type(latest(run, DECISION), str)],
    }


def replaced_texts(run: StepRun, record: Correction) -> list[WrongSpecNeed]:
    """Describe every text that asks for an output the decided design does not need.

    Args:
        run: The specification's step.
        record: The record of the missing work.

    Returns:
        One need for each text; empty when the work is still needed, or no design was decided.

    A ``StepError`` from :func:`_need` means: a named heading will not exist.

    """
    decided: JsonValue = latest(run, DECISION)
    if not isinstance(decided, str):
        return []
    rows: list[Replaced] = read_decision(strict_json(Path(decided)))["replacedTexts"]
    design: dict[str, str] = settled_text(run, "design")
    return [_need(run, record, row, design) for row in rows]


def needs_no_work(run: StepRun) -> bool:
    """Tell whether the design decided that a record's missing work is not needed.

    Args:
        run: A step after the specification's.

    Returns:
        True when the specification's step recorded the texts to correct instead.

    """
    return latest(run, REPLACED) is not None


def record_replaced(run: StepRun, record: Correction) -> None:
    """Record each replaced text for every Task the first record lists. Recording it again changes nothing.

    Args:
        run: The apply step, once the design's text is in place.
        record: The record of the missing work.

    """
    needs: list[WrongSpecNeed] = check_type(latest(run, REPLACED) or [], list[corrections.WrongSpecNeed])
    for need in needs:
        for row in record["waiting"]:
            corrections.record_problem(runs_folder(run), corrections.wrong_spec(need), row)
