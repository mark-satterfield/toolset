"""The build steps that put a Task's own work and its finished producers' work into its worktree.

``build:integrate`` runs under the worktree's lock. It parks another Task's uncommitted work,
brings in each finished producer of the Task's repository (``build_integration.bring_in``) and
then puts the Task's own uncommitted work back. Producers are brought in before the Task's first
baseline, and where a build resumes after it waited for a producer; a step planned only to put
the Task's own work back leaves the rest of the tree alone, so a review of it stands.

A conflict stops in place: the step records it and hands it to one ``code-refactoring-specialist``
session; ``build:integrate-finish`` checks the result, concludes the operation and continues with
what is left. A conflict that session leaves unresolved holds the Task until its worktree
changes, with everything kept.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, NoReturn

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from bead_metadata import KEY_REPO_PATH
from step_journal_contract import BeadId
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import build_hooks, build_integration, build_tree
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, new_step, workspace_of
from orchestrator.flows.build_workspace import HookRejectionError, Workspace

if TYPE_CHECKING:
    from pathlib import Path

    from step_journal_contract import ValueArtifact

    from orchestrator.core.tools import Tools
    from orchestrator.flows.build_integration import Integrated, Producer

STAGE: Final = build_integration.STAGE
FINISH_STAGE: Final = "build:integrate-finish"
CONFLICT: Final = "integrationConflict"
INTEGRATED: Final = "producersIntegrated"
RESOLVER: Final = "code-refactoring-specialist"
MARKER: Final = re.compile(rb"^(<{7} |>{7} |\|{7} )", re.MULTILINE)


def _journal_commit(directory: Path, task: str) -> str | None:
    """Read the last commit a Task's journal records as its build's result.

    Returns:
        The commit, or None when its journal records none.

    """
    path: Path = step_journal.journal_path(directory, BeadId(task))
    if not path.is_file():
        return None
    recorded: list[str] = [
        check_type(artifact["value"], str)
        for step in step_journal.steps_in_order(step_journal.read_journal(path))
        if step["status"] == "done"
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == "commit"
    ]
    return recorded[-1] if recorded else None


def commit_of(tools: Tools, tree: Path, directory: Path, task: str) -> str | None:
    """Find the commit that holds a closed Task's work.

    Returns:
        The commit its ref keeps, else the one its journal records when the object still exists.

    """
    held: str | None = build_integration.kept(tools, tree, task)
    if held is not None:
        return held
    recorded: str | None = _journal_commit(directory, task)
    if recorded is None:
        return None
    found = tools.command(["git", "cat-file", "-e", f"{recorded}^{{commit}}"], stage=STAGE, cwd=tree, check=False)
    return None if found.exit else recorded


def closed_producers(graph: beadgraph.Graph, task: str) -> list[beadgraph.Bead]:
    """Order the closed Tasks of a Task's repository that it depends on, directly or through others.

    Args:
        graph: The tracker graph.
        task: The dependent Task.

    Returns:
        The producers, each after the ones it depends on.

    """
    ordered: dict[str, beadgraph.Bead] = {}

    def visit(bead: beadgraph.Bead, seen: frozenset[str]) -> None:
        for blocker in (graph.beads.get(found) for found in sorted(bead.blockers)):
            if blocker is None or not blocker.closed or blocker.id in seen or blocker.id in ordered:
                continue
            visit(blocker, seen | {blocker.id})
            ordered[blocker.id] = blocker

    visit(graph.beads[task], frozenset({task}))
    home: str = _repository(graph, graph.beads[task])
    return [bead for bead in ordered.values() if home and _repository(graph, bead) == home]


def _repository(graph: beadgraph.Graph, bead: beadgraph.Bead) -> str:
    story: beadgraph.Bead | None = graph.beads.get(bead.parent or "")
    return "" if story is None else story.metadata.get(KEY_REPO_PATH, "")


def _story_done(graph: beadgraph.Graph, story: str) -> bool:
    return all(bead.closed for bead in graph.of_kind("task") if bead.parent == story)


def _producers(run: StepRun, graph: beadgraph.Graph, tree: Path) -> list[Producer]:
    """Find the commit of each finished producer, and record the ones that have none.

    A producer with no commit (closed without a build) has nothing to bring in and holds nothing;
    it is a ``prerequisite-carried`` finding, and the integration branch may still hold its work.

    Returns:
        The producers with a commit, in dependency order.

    """
    found: list[Producer] = []
    for bead in closed_producers(graph, str(run.bead)):
        commit: str | None = commit_of(run.tools, tree, run.journal_path.parent, bead.id)
        if commit is None:
            record_for_run(
                run,
                str(run.bead),
                kind="prerequisite-carried",
                detail=f"producer Task {bead.id} is closed and no commit of its work is recorded",
                evidence=(bead.id,),
            )
            continue
        story: str = bead.parent or ""
        found.append(build_integration.Producer(bead.id, story, commit, _story_done(graph, story)))
    return found


def _row(done: Integrated) -> JsonValue:
    return {
        "task": done.task,
        "commit": done.commit,
        "method": done.method,
        "tasks": list(done.tasks),
        "head": done.head,
    }


def _bring_in(run: StepRun, workspace: Workspace) -> list[JsonValue]:
    """Bring in every finished producer.

    Returns:
        One row per producer.

    """
    tree: Path = workspace.tree
    graph: beadgraph.Graph = run.tools.portfolio_read(STAGE, beadgraph.load, control_repo())

    def is_closed(task: str) -> bool:
        return task in graph.beads and graph.beads[task].closed

    run.tools.git(tree, ["fetch", "origin"], stage=STAGE)
    consumer = build_integration.Consumer(str(run.bead), tree, workspace.default_branch, is_closed)
    return [
        _row(build_integration.bring_in(run.tools, consumer, producer)) for producer in _producers(run, graph, tree)
    ]


def _settled(run: StepRun, workspace: Workspace) -> list[JsonValue]:
    """Conclude an operation in progress, then bring the producers into a tree whose uncommitted work is parked.

    Returns:
        One row per producer; empty when this step only puts the Task's own work back.

    """
    tree: Path = workspace.tree
    if build_integration.in_progress(run.tools, tree):
        build_integration.conclude(run.tools, tree)
    if latest(run, "baseline") is not None and "again" not in run.params():
        return []
    build_tree.park(run.tools, tree, build_tree.owners(run.tools, tree) or (str(run.bead),))
    build_tree.record_owners(run.tools, tree, [])
    return _bring_in(run, workspace)


def _conflict(run: StepRun, what: str, paths: list[str]) -> Completion:
    """Hand one conflict to the resolving specialist.

    Returns:
        The conflict, the specialist's session and the step that checks and concludes it.

    """
    recorded: ValueArtifact = value_artifact(CONFLICT, {"operation": what, "paths": [*paths]})
    planned: Completion = reasoned(
        run,
        RESOLVER,
        OutputContract(CONTRACTS / "build-implementation.schema.json", "integrationWork"),
        f"Resolve the git conflict in the worktree: {what}, in {', '.join(paths)}. Read both sides "
        "(`git show :2:<path>` and `git show :3:<path>`) and keep the required behaviour of both. Edit only the "
        "conflicting files and leave no conflict marker. For uv.lock, resolve pyproject.toml first and then run "
        "`uv lock` without upgrading anything. Do not stage, commit, abort, reset or stash",
        followups=(new_step(FINISH_STAGE, "Check the resolved conflict and continue", dict(run.params())),),
    )
    return Completion(artifacts=(recorded, *planned.artifacts), add=planned.add)


def integrate(run: StepRun) -> Completion:
    """Put the finished producers' work and the Task's own uncommitted work into its worktree.

    Args:
        run: The ``build:integrate`` step.

    Returns:
        What each producer brought in, or a conflict and the work that resolves it.

    """
    workspace: Workspace = workspace_of(run)
    tree: Path = workspace.tree
    task: str = str(run.bead)
    pending: list[str] = build_tree.unmerged(run.tools, tree)
    if pending:
        return _conflict(run, "an operation already in progress", pending)
    restoring: bool = task in build_tree.owners(run.tools, tree)
    unfinished: list[str] = build_tree.enter(run.tools, workspace, task) if restoring else []
    if unfinished:
        return _conflict(run, f"the uncommitted work of {task} over the commits made since", unfinished)
    try:
        rows: list[JsonValue] = _settled(run, workspace)
    except build_integration.IntegrationConflictError as conflict:
        return _conflict(run, str(conflict), list(conflict.paths))
    except HookRejectionError as rejection:
        return build_hooks.correction(run, rejection)
    conflicts: list[str] = build_tree.enter(run.tools, workspace, task)
    if conflicts:
        return _conflict(run, f"the uncommitted work of {task} over the commits made since", conflicts)
    return Completion(artifacts=(value_artifact(INTEGRATED, rows),))


def _unresolved(run: StepRun, tree: Path, paths: list[str]) -> list[str]:
    """Name the conflicting paths that still hold a conflict marker.

    Returns:
        The paths.

    """
    del run
    return [path for path in paths if (tree / path).is_file() and MARKER.search((tree / path).read_bytes())]


def _hold(run: StepRun, paths: list[str]) -> NoReturn:
    """Hold the Task whose conflict is still unresolved; the operation and every file stay as they are.

    Raises:
        CommitHeldError: Always.

    """
    headline: str = (
        f"{run.bead} is stopped until its Story worktree changes: the conflict in {', '.join(paths)} is unresolved"
    )
    record_for_run(run, str(run.bead), kind="prerequisite-carried", detail=headline, evidence=tuple(paths))
    raise build_hooks.CommitHeldError(headline, StepError(FINISH_STAGE, OTHER_CAUSE, (headline,)))


def finish(run: StepRun) -> Completion:
    """Check a resolved conflict, conclude its operation, and continue with what is left to integrate.

    Args:
        run: The ``build:integrate-finish`` step.

    Returns:
        The ``build:integrate`` step that continues.

    """
    tree: Path = workspace_of(run).tree
    paths: list[str] = check_type(json_object(latest(run, CONFLICT))["paths"], list[str])
    marked: list[str] = _unresolved(run, tree, paths)
    if marked:
        _hold(run, marked)
    still: list[str] = build_tree.unmerged(run.tools, tree)
    if still:
        run.tools.git(tree, ["add", "--all", "--", *[f":(literal){path}" for path in still]], stage=FINISH_STAGE)
    if build_integration.in_progress(run.tools, tree):
        try:
            build_integration.conclude(run.tools, tree)
        except HookRejectionError as rejection:
            return build_hooks.correction(run, rejection)
    again = new_step(STAGE, "Continue with what is left to integrate", dict(run.params()))
    return Completion(add=(StepGroup((again,)),))


def needed(tools: Tools, tree: Path, task: str) -> bool:
    """Tell whether a Task must run ``build:integrate`` before its next step uses the worktree.

    Uncommitted work no Task owns becomes the Task's here.

    Args:
        tools: The command boundary.
        tree: The worktree, whose lock the caller holds.
        task: The Task.

    Returns:
        True when an operation or a conflict stands, another Task owns the uncommitted work, or
        the Task's own work is parked.

    """
    if build_integration.in_progress(tools, tree) or build_tree.unmerged(tools, tree):
        return True
    if build_tree.parked_ref(tools, tree, task) is not None:
        return True
    current: tuple[str, ...] = build_tree.owners(tools, tree)
    if not current:
        build_tree.record_owners(tools, tree, [task])
        return False
    return task not in current


HANDLERS: Final = {STAGE: integrate, FINISH_STAGE: finish}
"""The build script keys this module handles."""
