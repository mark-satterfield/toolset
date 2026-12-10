r"""Add the System tests step to the elaboration journal of every Epic still before its Tasks.

An Epic's elaboration journal is created with its outermost steps (``prd_to_spec.outermost_steps``),
and a journal written before the System tests step existed lacks it. For each elaboration journal
that is not complete, whose Tasks container is not done and that holds no System tests step, this
script adds that step, with its context step, immediately before the Tasks container, handed the
journal's TRD step and its Specs and Stories container; the Tasks container and the done rule are
then handed it too. A journal whose Tasks container is done is left as it is. Every changed journal
is then validated in one ``atw-step-journal validate`` run.

Run it only while no pipeline is running::

    uv run --no-project --python 3.14 --with 'typeguard>=4.4' --with 'jsonschema>=4.18' \
        python orchestrator/add_system_tests_step.py --project <control repository>

It prints one JSON object: the journals changed, the step added to each and the validation.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Final

from typeguard import check_type

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.core import step_journal
from orchestrator.flows.architecture_files import CONFIRM_TRD
from orchestrator.flows.elaboration_files import DONE_RULE_STEP, SPECS_CONTAINER, TASKS_CONTAINER, TESTS_CONTAINER
from orchestrator.flows.prd_to_spec import outermost_steps
from orchestrator.remove_planned_build_steps import JOURNALS, SUFFIX, validate

# isort: split
# step_journal puts the pipeline-contracts scripts directory on sys.path; the contract import follows it.
from step_journal_contract import PIPELINE_ELABORATION, STATUS_DONE, Journal, Step, StepId, StepPlan

TESTS_REF: Final = "tests"


def _outermost(journal: Journal) -> dict[str, Step]:
    """Index the outermost steps the migration reads by their description, or the TRD step by its script.

    Returns:
        The steps, keyed by description; the TRD step under its script key.

    """
    return {step.get("script") or step["description"]: step for step in journal["steps"]}


def needs_step(journal: Journal) -> bool:
    """Tell whether an elaboration journal lacks the System tests step and has not reached its Tasks.

    Returns:
        True when the journal is an elaboration journal that is not complete, holds a Tasks
        container that is not done, a TRD step and a Specs and Stories container, and no System
        tests step.

    """
    held: dict[str, Step] = _outermost(journal)
    tasks: Step | None = held.get(TASKS_CONTAINER)
    return (
        journal["pipeline"] == PIPELINE_ELABORATION
        and not step_journal.is_complete(journal)
        and TESTS_CONTAINER not in held
        and tasks is not None
        and tasks["status"] != STATUS_DONE
        and {CONFIRM_TRD, SPECS_CONTAINER} <= held.keys()
    )


def _tests_plan(trd: StepId, specs: StepId) -> StepPlan:
    """Plan the System tests step as ``outermost_steps`` plans it, its inputs named by step id.

    Returns:
        The plan, with its context step.

    """
    plan: StepPlan = next(step for step in outermost_steps() if step.get("ref") == TESTS_REF)
    named: list[str] = [str(trd), str(specs)]
    children: list[StepPlan] = [{**child, "inputs": named} for child in plan.get("steps", [])]
    return {
        "description": plan["description"],
        "purpose": plan["purpose"],
        "inputs": named,
        "steps": children,
    }


def migrate(journal: Journal) -> list[StepId]:
    """Add the System tests step before the Tasks container and hand it to the steps that read it.

    Args:
        journal: The journal; changed in place.

    Returns:
        The id of the step added; empty when the journal needs none.

    """
    if not needs_step(journal):
        return []
    held: dict[str, Step] = _outermost(journal)
    added: list[Step] = step_journal.add_steps_before(
        journal,
        [_tests_plan(held[CONFIRM_TRD]["id"], held[SPECS_CONTAINER]["id"])],
        step_journal.timestamp(),
        held[TASKS_CONTAINER]["id"],
    )
    tests: StepId = added[0]["id"]
    for reader in (held[TASKS_CONTAINER], held.get(DONE_RULE_STEP)):
        if reader is not None and tests not in reader.get("inputs", []):
            inputs: list[StepId] = list(reader.get("inputs", []))
            after: int = inputs.index(held[SPECS_CONTAINER]["id"]) + 1 if held[SPECS_CONTAINER]["id"] in inputs else 0
            reader["inputs"] = [*inputs[:after], tests, *inputs[after:]]
    return [tests]


def main() -> int:
    """Add the System tests step to every elaboration journal that needs it, then validate them.

    Returns:
        0 when every changed journal validates, otherwise 1.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="the control repository")
    project: Path = check_type(parser.parse_args().project, Path).resolve()
    candidates: list[Path] = sorted(
        path for path in (project / JOURNALS).glob(f"*{SUFFIX}") if needs_step(step_journal.read_journal(path))
    )
    changed: dict[str, list[StepId]] = {str(path): step_journal.update_journal(path, migrate) for path in candidates}
    checked: dict[str, object] = validate(candidates)
    sys.stdout.write(json.dumps({"changed": len(changed), "stepsAdded": changed, "validation": checked}) + "\n")
    return 0 if checked["exitCode"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
