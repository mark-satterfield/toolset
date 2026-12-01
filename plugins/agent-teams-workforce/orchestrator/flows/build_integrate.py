"""The build steps that put a Task's own work and its finished producers' work into its worktree.

``build:integrate`` runs under the worktree's lock. It parks another Task's uncommitted work,
brings in each finished producer of the Task's repository (``build_integration.bring_in``) and
then puts the Task's own uncommitted work back. Producers are brought in before the Task's first
baseline, where a wait ends, and at each safe point (:func:`before`), which is also where a
dependency added to a started Task takes effect. A step planned only to put the Task's own work
back leaves the rest of the tree alone, so a review of it stands.

Nothing is brought in, and the Task waits for the open Tasks (``build_waits``), while it has an
open blocker, while a producer's work shares a commit with an open Task's work, or while the work
it needs is an open Task's and no dependency says so.

A conflict no rule settles stops in place: the step records it and hands it to one
``code-refactoring-specialist`` session. ``build:integrate-finish`` checks the result, concludes
the operation and continues with what is left. A resolution that holds unfinished work is
corrected once. When it still does, or the specialist names the unfinished Task the change cannot
work without, the missing dependency is recorded for the elaboration lane (``corrections``), the
attempt is kept under a ref and leaves the tree, and the Task waits for that Task. A conflict left
unresolved for any other reason holds the Task until its worktree changes, with everything kept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, NoReturn

from orchestrator.core import portfolio_bootstrap  # ruff: ignore[unused-import] - Install shared contract paths.

# isort: split
import beadgraph
from step_journal_contract import BeadId
from typeguard import check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import JsonValue, json_object
from orchestrator.core.journal_steps import Completion, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.step_findings import record_for_run
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import build_hooks, build_integration, build_packages, build_tree, build_waits
from orchestrator.flows.build_sessions import OutputContract, accepted_steps, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, artifact_document, new_step, workspace_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from step_journal_contract import ValueArtifact

    from orchestrator.core.journal_steps import NewStep
    from orchestrator.core.tools import Tools
    from orchestrator.flows.build_integration import Commit, Integrated, Producer, UnfinishedLine
    from orchestrator.flows.build_workspace import Workspace

STAGE: Final = build_integration.STAGE
FINISH_STAGE: Final = "build:integrate-finish"
RESUME: Final = "resume"
"""The parameter that names the step to run again once its conflict is concluded."""
CONFLICT: Final = "integrationConflict"
INTEGRATED: Final = "producersIntegrated"
WORK: Final = "integrationWork"
UNFINISHED: Final = "unfinishedLines"
"""The picked commit whose resolution held unfinished work and was given back once."""
LEFT: Final = "integrationLeft"
"""The commit whose integration was left to wait for missing work, and the ref that keeps its product work."""
RESOLVER: Final = "code-refactoring-specialist"
RESOLUTION: Final = OutputContract(CONTRACTS / "build-integration.schema.json", WORK)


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
    home: str = build_packages.repository_of(graph, graph.beads[task])
    return [bead for bead in ordered.values() if home and build_packages.repository_of(graph, bead) == home]


def story_done(graph: beadgraph.Graph, story: str, is_closed: Callable[[str], bool]) -> bool:
    """Tell whether every Task of a Story is closed.

    Args:
        graph: The tracker graph.
        story: The Story.
        is_closed: Whether a Task counts as closed.

    Returns:
        True when it is.

    """
    return all(is_closed(bead.id) for bead in graph.of_kind("task") if bead.parent == story)


def _closed(run: StepRun, graph: beadgraph.Graph) -> Callable[[str], bool]:
    """Judge which Tasks' work may be brought in: every closed Task's, and this Task's own.

    Returns:
        Whether a Task counts as closed.

    """
    return lambda task: task == str(run.bead) or (task in graph.beads and graph.beads[task].closed)


def _found(run: StepRun, tree: Path, base: str, bead: beadgraph.Bead) -> str | None:
    """Find a closed Task's commit: the recorded one, else the newest its Story's branch attributes to it.

    Returns:
        The commit, or None.

    """
    recorded: str | None = commit_of(run.tools, tree, run.journal_path.parent, bead.id)
    if recorded is not None:
        return recorded
    return build_integration.attributed_commit(run.tools, tree, bead.id, bead.parent or "", base)


def _integrated(run: StepRun) -> dict[str, set[str]]:
    """Read what the Task's accepted steps already brought in.

    Returns:
        Each producer Task and the commits of it that were brought in.

    """
    found: dict[str, set[str]] = {}
    rows: list[JsonValue] = [
        row
        for step in accepted_steps(run)
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == INTEGRATED
        for row in check_type(artifact["value"], list[JsonValue])
    ]
    for row in rows:
        values: dict[str, JsonValue] = json_object(row)
        found.setdefault(str(values["task"]), set()).add(str(values["commit"]))
    return found


def _blocking(run: StepRun, graph: beadgraph.Graph) -> dict[str, str]:
    """Name the open Tasks this Task waits for before anything is brought in.

    Returns:
        Each open Task it depends on, or needs by a recorded missing dependency, and why.

    """
    runs: Path = run.journal_path.parent.parent
    reasons: dict[str, str] = dict.fromkeys(graph.beads[str(run.bead)].blockers, "it blocks this Task")
    reasons.update(dict.fromkeys(corrections.needed(runs, str(run.bead)), "its work is needed, with no dependency yet"))
    return {
        task: reason
        for task, reason in reasons.items()
        if task in graph.beads and graph.beads[task].kind == "task" and not graph.beads[task].closed
    }


def _producers(
    run: StepRun,
    graph: beadgraph.Graph,
    consumer: build_integration.Consumer,
    *,
    released: bool,
) -> tuple[list[Producer], list[str]]:
    """Find the commit of each finished producer.

    Returns:
        The producers with a commit, in dependency order, with the Task itself last when it is
        being released; and the producer Tasks with none.

    """
    own: list[beadgraph.Bead] = [graph.beads[str(run.bead)]] if released else []
    beads: list[beadgraph.Bead] = [*closed_producers(graph, str(run.bead)), *own]
    commits: dict[str, str | None] = {bead.id: _found(run, consumer.tree, consumer.base, bead) for bead in beads}
    found: list[Producer] = [
        build_integration.Producer(
            bead.id,
            bead.parent or "",
            commit,
            story_done(graph, bead.parent or "", consumer.is_closed),
        )
        for bead in beads
        if (commit := commits[bead.id]) is not None
    ]
    return found, [task for task, commit in commits.items() if commit is None]


def _wait_if_needed(
    run: StepRun,
    graph: beadgraph.Graph,
    consumer: build_integration.Consumer,
    found: Sequence[Producer],
) -> None:
    """Wait for the open Tasks whose work the consumer needs, before anything is brought in."""
    reasons: dict[str, str] = _blocking(run, graph)
    for producer in found:
        for task in build_integration.shared_with(run.tools, consumer, producer):
            reasons.setdefault(task, f"its unfinished work shares a commit with the work of {producer.task}")
    if reasons:
        build_waits.wait_for(run, graph, reasons)


def _without_commit(run: StepRun, consumer: build_integration.Consumer, tasks: Sequence[str]) -> list[JsonValue]:
    """Use the integration branch for producers with no commit, and record each one once as a finding.

    Such a Task was closed without a build, or only its merged work is left. It holds nothing.

    Returns:
        One row per producer.

    """
    if not tasks:
        return []
    onto: str = f"origin/{consumer.base}"
    build_integration.merge(run.tools, consumer.tree, onto, f"{consumer.subject} {onto}")
    known: dict[str, set[str]] = _integrated(run)
    for task in tasks:
        if task not in known:
            record_for_run(
                run,
                str(run.bead),
                kind="prerequisite-carried",
                detail=f"producer Task {task} is closed and no commit of its work is found; {onto} is used",
                evidence=(task,),
            )
    merged, head = (
        run.tools.git(consumer.tree, ["rev-parse", name], stage=STAGE).stdout.strip() for name in (onto, "HEAD")
    )
    return [
        _row(build_integration.Integrated(task=task, commit=merged, method="develop", tasks=(), head=head))
        for task in tasks
    ]


def bring_in(run: StepRun, workspace: Workspace, *, released: bool = False) -> list[JsonValue]:
    """Bring in every finished producer, or wait for the open Tasks the consumer needs.

    Args:
        run: The step.
        workspace: The worktree, with no uncommitted product work and no merge or pick in progress.
        released: Whether the Task is being released, so its own commit is brought in too.

    Returns:
        One row per producer.

    ``TaskHeldError`` propagates with nothing changed. ``IntegrationConflictError`` and
    ``HookRejectionError`` propagate with the operation in progress.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(
        STAGE,
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    run.tools.git(workspace.tree, ["fetch", "origin"], stage=STAGE)
    consumer: build_integration.Consumer = _consumer(run, workspace, graph)
    found, none = _producers(run, graph, consumer, released=released)
    _wait_if_needed(run, graph, consumer, found)
    rows: list[JsonValue] = _without_commit(run, consumer, none)
    ordered: list[Producer] = _left_last(run, workspace.tree, found)
    return [*rows, *(_row(build_integration.bring_in(run.tools, consumer, producer)) for producer in ordered)]


def _consumer(run: StepRun, workspace: Workspace, graph: beadgraph.Graph) -> build_integration.Consumer:
    return build_integration.Consumer(
        str(run.bead),
        f"feat(build): {run.bead} integrates",
        workspace.tree,
        workspace.default_branch,
        _closed(run, graph),
    )


def _outstanding(run: StepRun) -> bool:
    """Tell whether the Task needs work it does not have yet.

    Returns:
        True when an open Task it needs, a finished producer that was never brought in, or a
        package behind its proved version stands.

    """
    workspace: Workspace = workspace_of(run)
    graph: beadgraph.Graph = run.tools.portfolio_read(STAGE, beadgraph.load, control_repo())
    if _blocking(run, graph):
        return True
    found, none = _producers(run, graph, _consumer(run, workspace, graph), released=False)
    known: dict[str, set[str]] = _integrated(run)
    missing: bool = any(
        producer.commit not in known.get(producer.task, set())
        and not build_tree.is_ancestor(run.tools, workspace.tree, producer.commit, "HEAD")
        for producer in found
    )
    if missing or any(task not in known for task in none):
        return True
    return bool(build_packages.behind(run.tools, workspace.tree, build_packages.releases(run)))


def before(run: StepRun, *then: NewStep) -> Completion | None:
    """Plan ``build:integrate`` at a safe point when the Task needs work it does not have yet.

    A safe point is a step after which the suite, and any review of the tree, runs again. A
    dependency added to a started Task takes effect at its next one, and no Task commits without
    the work of every Task it depends on.

    Args:
        run: The step at the safe point.
        then: The steps that follow the integration, beginning with the one that runs again.

    Returns:
        The integration and those steps, or None when nothing is outstanding.

    """
    if not _outstanding(run):
        return None
    params: dict[str, JsonValue] = {"again": run.step["script"]}
    integration: NewStep = new_step(STAGE, "Bring in the work this Task depends on", params)
    return Completion(add=(StepGroup((integration, *then)),))


def _row(done: Integrated) -> JsonValue:
    return {
        "task": done.task,
        "commit": done.commit,
        "method": done.method,
        "tasks": list(done.tasks),
        "head": done.head,
    }


def _brings_producers(run: StepRun) -> bool:
    """Tell whether ``build:integrate`` brings producers in, or only puts the Task's own work back.

    Returns:
        True before the first baseline and where a wait ended.

    """
    return latest(run, "baseline") is None or "again" in run.params()


def left_out(
    tools: Tools,
    graph: beadgraph.Graph,
    tree: Path,
    base: str,
    is_closed: Callable[[str], bool],
) -> list[Commit]:
    """List the unfinished commits the pick in progress leaves out.

    A commit that names no Task is finished when every Task of the picked commit's Story is closed.

    Args:
        tools: The command boundary.
        graph: The tracker graph.
        tree: The worktree.
        base: The integration branch's name.
        is_closed: Whether a Task counts as closed.

    Returns:
        The commits; empty when no pick is in progress.

    """
    source: str | None = build_integration.picking(tools, tree)
    if source is None:
        return []
    message: str = tools.git(tree, ["log", "-1", "--format=%B", source], stage=FINISH_STAGE).stdout
    stories: set[str] = {
        graph.beads[task].parent or "" for task in build_integration.attributed(message) if task in graph.beads
    }
    done: bool = all(story_done(graph, story, is_closed) for story in stories)

    def is_finished(commit: Commit) -> bool:
        return all(is_closed(task) for task in commit.tasks) if commit.tasks else done

    return build_integration.left_out(tools, tree, base, is_finished)


def _left_out(run: StepRun, tree: Path, base: str) -> tuple[beadgraph.Graph, list[Commit]]:
    """List the unfinished commits the pick in progress leaves out, by the tracker as it is now.

    Returns:
        The tracker graph and the commits.

    """
    graph: beadgraph.Graph = run.tools.portfolio_read(
        STAGE,
        beadgraph.load,
        control_repo(),
        with_description=True,
    )
    return graph, left_out(run.tools, graph, tree, base, _closed(run, graph))


def _resuming(run: StepRun) -> dict[str, JsonValue]:
    """Name the step a conflict interrupted, which runs again with its parameters once it is concluded.

    Returns:
        The parameters of ``build:integrate-finish``.

    """
    return {RESUME: run.step["script"], **run.params()}


def conflict(run: StepRun, what: str, paths: list[str]) -> Completion:
    """Hand one conflict to the resolving specialist.

    Args:
        run: The step whose operation conflicts; it runs again, with its parameters, once the conflict is concluded.
        what: The operation.
        paths: The conflicting paths.

    Returns:
        The conflict, the specialist's session and the step that checks and concludes it.

    """
    workspace: Workspace = workspace_of(run)
    _, unfinished = _left_out(run, workspace.tree, workspace.default_branch)
    tasks: list[str] = sorted({task for commit in unfinished for task in commit.tasks})
    limit: str = (
        f". The unfinished work of {', '.join(tasks)} stays out: bring in no code of it, also where the other side's "
        "file holds it. Name one of these Tasks in needs only when the finished change cannot work without its code"
        if tasks
        else ""
    )
    recorded: ValueArtifact = value_artifact(CONFLICT, {"operation": what, "paths": [*paths]})
    planned: Completion = reasoned(
        run,
        RESOLVER,
        RESOLUTION,
        f"Resolve the git conflict in the worktree: {what}, in {', '.join(paths)}. Read both sides "
        "(`git show :2:<path>` and `git show :3:<path>`) and keep the required behaviour of both. Edit only the "
        "conflicting files and leave no conflict marker. In .agent-workforce/regression.json keep every entry of "
        "both. For uv.lock, resolve pyproject.toml first and then run `uv lock` without upgrading anything that "
        f"neither side upgraded. Do not stage, commit, abort, reset or stash{limit}",
        followups=(new_step(FINISH_STAGE, "Check the resolved conflict and continue", _resuming(run)),),
    )
    return Completion(artifacts=(recorded, *planned.artifacts), add=planned.add)


def _needs(run: StepRun, graph: beadgraph.Graph, source: str, reasons: Mapping[str, str]) -> NoReturn:
    """Record the missing dependencies, keep the attempt under a ref, and wait for the unfinished Tasks.

    The pick is left: once those Tasks close, their work arrives with the producer's.

    Args:
        run: The step.
        graph: The tracker graph.
        source: The commit whose pick needs unfinished work.
        reasons: Each unfinished Task, and what the finished change needs of it.

    """
    tree: Path = workspace_of(run).tree
    bead: beadgraph.Bead = graph.beads[str(run.bead)]
    build_integration.stage_unmerged(run.tools, tree)
    ref: str = build_tree.set_aside(run.tools, tree, bead.id, f"picking {source} needs {', '.join(reasons)}")
    run.tools.git(tree, ["update-ref", "-d", build_integration.PICK_HEAD], stage=FINISH_STAGE)
    evidence: str = str(latest(run, WORK) or run.journal_path)
    for task, reason in reasons.items():
        detail: str = f"{bead.id} needs the work of {task} ({reason}), and no dependency says so"
        need: corrections.Need = {
            "output": reason,
            "requiredStage": "built",
            "matrixIds": [],
            "repository": build_packages.repository_of(graph, bead),
            "statement": detail,
            "evidence": [evidence],
        }
        key: corrections.EdgeKey = {"consumer": bead.id, "producer": task}
        row: corrections.Waiting = corrections.waiting(bead.id, bead.parent or "", evidence, blocking=True)
        record: Path = corrections.record_problem(
            run.journal_path.parent.parent,
            corrections.edge(key, need),
            row,
        )
        kept: tuple[str, ...] = (str(record), source, *([ref] if ref else []))
        record_for_run(run, bead.id, kind="prerequisite-carried", detail=detail, evidence=kept)
    build_waits.wait_for(run, graph, reasons)


def _stated(run: StepRun, unfinished: Sequence[Commit]) -> dict[str, str]:
    """Read the unfinished Tasks the specialist says the change cannot work without.

    Returns:
        Each such Task the pick leaves out, and the reason; empty before any session of this conflict.

    """
    if not unfinished or latest(run, WORK) is None:
        return {}
    open_tasks: set[str] = {task for commit in unfinished for task in commit.tasks}
    rows: list[dict[str, str]] = check_type(artifact_document(run, WORK)["needs"], list[dict[str, str]])
    return {row["task"]: row["reason"] for row in rows if row["task"] in open_tasks}


def _refused(run: StepRun, found: Sequence[UnfinishedLine]) -> Completion:
    """Give a resolution that holds unfinished work back to its specialist once.

    Returns:
        The picked commit, the session and the check again.

    """
    source: str = str(build_integration.picking(run.tools, workspace_of(run).tree))
    lines: str = "; ".join(f"{line.path}: `{line.text}` ({', '.join(line.tasks) or 'names no Task'})" for line in found)
    planned: Completion = reasoned(
        run,
        RESOLVER,
        RESOLUTION,
        f"Your resolution of the pick of {source} brings in unfinished work. Take these lines out, keep the required "
        "behaviour of the finished change, and leave no conflict marker. Name a Task in needs only when the finished "
        f"change cannot work without its code. Do not stage, commit, abort, reset or stash. The lines: {lines}",
        followups=(new_step(FINISH_STAGE, "Check the corrected resolution and continue", _resuming(run)),),
    )
    return Completion(artifacts=(value_artifact(UNFINISHED, source), *planned.artifacts), add=planned.add)


def conclude(run: StepRun, workspace: Workspace) -> Completion | None:
    """Conclude the merge or pick in progress, when one is, with finished work only.

    Args:
        run: The step.
        workspace: The worktree; its other product work is parked.

    Returns:
        The correction of a resolution that holds unfinished work, or None when nothing is in progress any more.

    ``TaskWaitsError`` propagates when the change needs an open Task's work. ``HookRejectionError``
    propagates with the operation in progress.

    """
    tree: Path = workspace.tree
    if not build_integration.in_progress(run.tools, tree):
        return None
    graph, unfinished = _left_out(run, tree, workspace.default_branch)
    source: str | None = build_integration.picking(run.tools, tree)
    stated: dict[str, str] = _stated(run, unfinished)
    if source is not None and stated:
        _needs(run, graph, source, stated)
    marked: list[str] = build_integration.unresolved(run.tools, tree)
    if marked:
        _hold(run, marked)
    found: list[UnfinishedLine] = build_integration.unfinished_lines(run.tools, tree, unfinished)
    if source is not None and found:
        return _held_lines(run, graph, source, found)
    build_integration.resolve(run.tools, tree)
    return None


def _held_lines(
    run: StepRun,
    graph: beadgraph.Graph,
    source: str,
    found: Sequence[UnfinishedLine],
) -> Completion:
    """Correct a resolution that holds unfinished work once, then wait for the Tasks whose work it holds.

    Returns:
        The correction.

    """
    if latest(run, UNFINISHED) != source:
        return _refused(run, found)
    is_closed: Callable[[str], bool] = _closed(run, graph)
    reasons: dict[str, str] = {
        task: f"its code in {line.path}" for line in found for task in line.tasks if not is_closed(task)
    }
    if not reasons:
        _hold(run, sorted({line.path for line in found}))
    _needs(run, graph, source, reasons)


def _settled(run: StepRun, workspace: Workspace) -> list[JsonValue]:
    """Bring the producers into a tree whose uncommitted work is parked.

    Returns:
        One row per producer; empty when this step only puts the Task's own work back.

    """
    tree: Path = workspace.tree
    if not _brings_producers(run):
        return []
    build_tree.park(run.tools, tree, build_tree.owners(run.tools, tree) or (str(run.bead),))
    build_tree.record_owners(run.tools, tree, [])
    return bring_in(run, workspace)


def integrate(run: StepRun) -> Completion:
    """Put the finished producers' work and the Task's own uncommitted work into its worktree.

    Args:
        run: The ``build:integrate`` step.

    Returns:
        What each producer brought in, or a conflict and the work that resolves it.

    ``HookRejectionError`` propagates with the operation in progress.

    """
    workspace: Workspace = workspace_of(run)
    tree: Path = workspace.tree
    task: str = str(run.bead)
    pending: list[str] = build_tree.unmerged(run.tools, tree)
    if pending:
        return conflict(run, "an operation already in progress", pending)
    own: str = f"the uncommitted work of {task} over the commits made since"
    restoring: bool = task in build_tree.owners(run.tools, tree)
    left: list[str] = build_tree.enter(run.tools, workspace, task) if restoring else []
    if left:
        return conflict(run, own, left)
    try:
        corrected: Completion | None = conclude(run, workspace)
        if corrected is not None:
            return corrected
        rows: list[JsonValue] = _settled(run, workspace)
    except build_integration.IntegrationConflictError as stopped:
        return conflict(run, str(stopped), list(stopped.paths))
    conflicts: list[str] = build_tree.enter(run.tools, workspace, task)
    return conflict(run, own, conflicts) if conflicts else _recorded(run, rows)


def _recorded(run: StepRun, rows: list[JsonValue]) -> Completion:
    """Record what was brought in, and plan the package upgrade that goes with it.

    Returns:
        The rows, with the proved packages when the step brings producers in.

    """
    planned: Completion = build_packages.planned(run) if _brings_producers(run) else Completion()
    return Completion(artifacts=(value_artifact(INTEGRATED, rows), *planned.artifacts), add=planned.add)


def leave(run: StepRun) -> tuple[ValueArtifact, ...]:
    """Leave the merge or pick in progress, with its product work kept under a ref, so other work can come in.

    Args:
        run: The step after which the Task waits for that work.

    Returns:
        The commit whose integration was left, which :func:`bring_in` then takes last; empty when
        nothing is in progress.

    """
    tree: Path = workspace_of(run).tree
    source: str | None = build_integration.operation(run.tools, tree)
    if source is None:
        return ()
    ref: str = build_tree.set_aside(run.tools, tree, str(run.bead), f"integrating {source} waits for missing work")
    build_integration.leave(run.tools, tree)
    return (value_artifact(LEFT, {"commit": source, "ref": ref}),)


def _left_last(run: StepRun, tree: Path, found: Sequence[Producer]) -> list[Producer]:
    """Order the producers so that the work the Task waited for comes before the integration it left.

    Returns:
        The producers in their order, with those that hold the commit of that integration last.

    """
    left: JsonValue = latest(run, LEFT)
    if left is None:
        return list(found)
    commit: str = str(json_object(left)["commit"])
    return sorted(found, key=lambda producer: build_tree.is_ancestor(run.tools, tree, commit, producer.commit))


def _hold(run: StepRun, paths: list[str]) -> NoReturn:
    """Hold the Task whose conflict is still unresolved; the operation and every file stay as they are."""
    headline: str = (
        f"{run.bead} is stopped until its worktree changes: the conflict in {', '.join(paths)} is unresolved"
    )
    build_hooks.hold(run, "prerequisite-carried", StepError(FINISH_STAGE, OTHER_CAUSE, tuple(paths)), headline)


def finish(run: StepRun) -> Completion:
    """Check a resolved conflict, conclude its operation, and continue with what is left to integrate.

    Args:
        run: The ``build:integrate-finish`` step.

    Returns:
        The step whose operation conflicted, which continues, or the correction of a resolution
        that holds unfinished work.

    ``HookRejectionError`` propagates with the operation in progress.

    """
    workspace: Workspace = workspace_of(run)
    corrected: Completion | None = conclude(run, workspace)
    if corrected is not None:
        return corrected
    left: list[str] = build_integration.unresolved(run.tools, workspace.tree)
    if left:
        _hold(run, left)
    build_integration.stage_unmerged(run.tools, workspace.tree)
    params: dict[str, JsonValue] = dict(run.params())
    resumed: str = check_type(params.pop(RESUME, STAGE), str)
    again = new_step(resumed, "Continue with what is left to integrate", params)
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
