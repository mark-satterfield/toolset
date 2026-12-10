"""Take the build's retired regression steps out of the step journals of every Task not yet closed.

Regression testing belongs to release, not build. A build journal planned before that holds the
regression steps (``build_state.RETIRED_REGRESSION``); each one not done is dropped with the steps
it planned (``journal_run.drop_removed``), and so is a ``build:execution-policy`` step not done that
holds a regression agent's session not done, since its policy is written by another agent now. A
done step stays as the record of what ran. Every changed journal is then validated in one
``atw-step-journal validate`` run.

Run it only while no pipeline is running::

    uv run --no-project --python 3.14 --with 'typeguard>=4.4' --with 'jsonschema>=4.18' \
        python orchestrator/remove_build_regression.py --project <control repository>

It prints one JSON object: the journals changed, the steps dropped from each and the validation.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed bd and validator argv without a shell.
import sys
from pathlib import Path
from typing import Final

from typeguard import check_type

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator.core import step_journal
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_run import drop_removed
from orchestrator.flows.build_state import RETIRED_REGRESSION

# isort: split
# step_journal puts the pipeline-contracts scripts directory on sys.path; the contract import follows it.
from step_journal_contract import STATUS_DONE, Journal, Step, StepId

JOURNALS: Final = Path(".claude") / "workflow-runs" / "step-journals"
"""The step journals' folder under the control repository."""
SUFFIX: Final = ".step-journal.json"
NOT_CLOSED: Final = "open,in_progress,blocked,deferred"
"""The bead statuses of a Task whose work is not complete."""
POLICY_STEP: Final = "build:execution-policy"
REGRESSION_AGENTS: Final = frozenset({"regression-impact-assessor", "regression-coverage-reviewer"})
VALIDATOR: Final = Path(__file__).resolve().parent.parent / "bin" / "atw-step-journal"
BD_SECONDS: Final = 120.0


def open_tasks(project: Path) -> set[str]:
    """Read the ids of every Task bead that is not closed.

    Args:
        project: The control repository, where ``bd`` reads the beads.

    Returns:
        The Task ids.

    Raises:
        RuntimeError: ``bd`` is not installed or failed.

    """
    program: str | None = shutil.which("bd")
    if program is None:
        message: str = "`bd` is not installed"
        raise RuntimeError(message)
    listed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - Resolved executable and fixed argv.
        [program, "list", "--status", NOT_CLOSED, "--type", "task", "--json", "-n", "0", "--brief", "--skip-labels"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
        timeout=BD_SECONDS,
    )
    if listed.returncode != 0:
        message = f"bd list failed in {project}: {listed.stderr.strip()}"
        raise RuntimeError(message)
    issues: list[dict[str, object]] = check_type(json.loads(listed.stdout)["issues"], list[dict[str, object]])
    return {check_type(issue["id"], str) for issue in issues}


def _below(step: Step) -> list[Step]:
    """List every step below a step, depth first.

    Returns:
        Its descendants.

    """
    return [found for child in step["steps"] for found in (child, *_below(child))]


def _stale_policies(journal: Journal) -> list[StepId]:
    """Find each policy step not done that holds a regression agent's session not done.

    Returns:
        The ids of those policy steps.

    """
    return [
        step["id"]
        for step in step_journal.steps_in_order(journal)
        if step.get("script") == POLICY_STEP
        and step["status"] != STATUS_DONE
        and any(child.get("agent") in REGRESSION_AGENTS and child["status"] != STATUS_DONE for child in _below(step))
    ]


def migrate(journal: Journal, registry: Registry) -> list[StepId]:
    """Drop the retired regression steps not done, and the policy steps a regression agent still holds.

    Args:
        journal: The journal; changed in place.
        registry: A registry that names the retired regression steps as removed.

    Returns:
        The ids of the steps dropped.

    """
    dropped: list[StepId] = drop_removed(journal, registry)
    policies: list[StepId] = _stale_policies(journal)
    if policies:
        step_journal.remove_steps(journal, policies, step_journal.timestamp())
    return [*dropped, *policies]


def _needs_change(path: Path) -> bool:
    """Tell whether a journal holds a step the migration drops, without taking its lock.

    Returns:
        True when it holds a retired regression step or a policy step a regression agent holds, not done.

    """
    journal: Journal = step_journal.read_journal(path)
    retired: bool = any(
        step.get("script") in RETIRED_REGRESSION and step["status"] != STATUS_DONE
        for step in step_journal.steps_in_order(journal)
    )
    return retired or bool(_stale_policies(journal))


def validate(paths: list[Path]) -> dict[str, object]:
    """Validate the changed journals in one ``atw-step-journal validate`` run.

    Returns:
        The validator's JSON result, with its exit code.

    """
    if not paths:
        return {"exitCode": 0, "result": "no journal changed"}
    checked = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - Fixed argv.
        [str(VALIDATOR), "validate", *(value for path in paths for value in ("--journal", str(path)))],
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stderr.write(checked.stderr)
    return {"exitCode": checked.returncode, "result": checked.stdout.strip()}


def main() -> int:
    """Migrate the step journals of every Task not closed, then validate the changed ones.

    Returns:
        0 when every changed journal validates, otherwise 1.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="the control repository")
    project: Path = check_type(parser.parse_args().project, Path).resolve()
    registry: Registry = Registry()
    registry.removed(*RETIRED_REGRESSION)
    tasks: set[str] = open_tasks(project)
    folder: Path = project / JOURNALS
    candidates: list[Path] = sorted(
        path for path in folder.glob(f"*{SUFFIX}") if path.name.removesuffix(SUFFIX) in tasks and _needs_change(path)
    )
    changed: dict[str, list[StepId]] = {
        str(path): step_journal.update_journal(path, lambda journal: migrate(journal, registry)) for path in candidates
    }
    checked: dict[str, object] = validate(candidates)
    sys.stdout.write(json.dumps({"changed": changed, "validation": checked}, indent=2) + "\n")
    return 0 if checked["exitCode"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
