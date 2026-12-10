r"""Bring the step journals of every Task not yet closed to the build that owns its steps.

A Task's journal records only the steps that ran and the steps a result added at run time; the
build adds each up-front step as its run reaches it (``pipeline_steps.plan_next``). A journal
written before that holds up-front steps planned in advance. For each build journal of a Task
that is not closed this script takes out, with the steps below them:

- each step not done whose kind the build no longer has (``pipeline_steps.retired_steps``);
- each ``build:execution-policy`` step not done that holds a regression agent's session not
  done, since its policy is written by another agent now;
- each up-front step that never started: an outermost step of a kind of the build's up-front
  plan that no step records planning, is planned, and has no outermost step after it that
  started. An up-front step set back to run again has a started step after it and stays.

Every step that started or is done stays. Every changed journal is then validated in one
``atw-step-journal validate`` run.

Run it only while no pipeline is running::

    uv run --no-project --python 3.14 --with 'typeguard>=4.4' --with 'jsonschema>=4.18' \
        python orchestrator/remove_planned_build_steps.py --project <control repository>

It prints one JSON object: the journals changed, the steps taken out of each and the validation.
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

from orchestrator.core import pipeline_steps, step_journal

# isort: split
# step_journal puts the pipeline-contracts scripts directory on sys.path; the contract import follows it.
from step_journal_contract import PIPELINE_BUILD, STATUS_DONE, STATUS_PLANNED, Journal, StepId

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
        and any(
            below.get("agent") in REGRESSION_AGENTS and below["status"] != STATUS_DONE
            for below in step_journal.steps_in_order_from(step)
        )
    ]


def _unstarted_upfront(journal: Journal) -> list[StepId]:
    """Find each up-front step that never started.

    Returns:
        The ids of the outermost planned steps of an up-front kind that no step records planning
        and that no started outermost step follows.

    """
    order: tuple[str, ...] = pipeline_steps.definition(PIPELINE_BUILD).plan
    planned: set[StepId] = {
        named for step in step_journal.steps_in_order(journal) for named in step_journal.planned_by(step)
    }
    started: list[int] = [place for place, step in enumerate(journal["steps"]) if step["status"] != STATUS_PLANNED]
    last_started: int = started[-1] if started else -1
    return [
        step["id"]
        for place, step in enumerate(journal["steps"])
        if place > last_started and step.get("script") in order and step["id"] not in planned
    ]


def removals(journal: Journal) -> list[StepId]:
    """Name every step the migration takes out of a build journal.

    Args:
        journal: A build journal.

    Returns:
        The retired steps not done, the policy steps a regression agent still holds and the
        up-front steps that never started; empty for a journal of another pipeline.

    """
    if journal["pipeline"] != PIPELINE_BUILD:
        return []
    named: list[StepId] = [
        *pipeline_steps.retired_steps(journal),
        *_stale_policies(journal),
        *_unstarted_upfront(journal),
    ]
    return list(dict.fromkeys(named))


def migrate(journal: Journal) -> list[StepId]:
    """Take out of a build journal every step :func:`removals` names, with the steps below them.

    Args:
        journal: The journal; changed in place.

    Returns:
        The ids of the steps taken out, those below them included.

    """
    named: list[StepId] = removals(journal)
    if not named:
        return []
    return step_journal.remove_steps(journal, named, step_journal.timestamp())["removed"]


def _needs_change(path: Path) -> bool:
    """Tell whether a journal holds a step the migration takes out, without taking its lock.

    Returns:
        True when it does.

    """
    return bool(removals(step_journal.read_journal(path)))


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
    """Migrate the build journals of every Task not closed, then validate the changed ones.

    Returns:
        0 when every changed journal validates, otherwise 1.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="the control repository")
    project: Path = check_type(parser.parse_args().project, Path).resolve()
    tasks: set[str] = open_tasks(project)
    folder: Path = project / JOURNALS
    candidates: list[Path] = sorted(
        path for path in folder.glob(f"*{SUFFIX}") if path.name.removesuffix(SUFFIX) in tasks and _needs_change(path)
    )
    changed: dict[str, int] = {str(path): len(step_journal.update_journal(path, migrate)) for path in candidates}
    checked: dict[str, object] = validate(candidates)
    sys.stdout.write(json.dumps({"changed": len(changed), "stepsRemoved": changed, "validation": checked}) + "\n")
    return 0 if checked["exitCode"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
