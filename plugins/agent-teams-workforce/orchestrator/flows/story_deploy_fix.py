"""Diagnose deployment failures, then measure and commit the resulting Story changes.

A failed ``integrate`` step leaves a merge or pick in progress in the Story's worktree: the fixer
resolves it in place, and the commit step concludes it with the fix.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final

from step_journal_contract import STATUS_FAILED, StepId
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.models import RunContext, StepError
from orchestrator.flows import build_integration, deploy_integration
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_suite import run_suite
from orchestrator.flows.build_workspace import Workspace, checkpoint, classify_tooling_paths, git_operation
from orchestrator.flows.deploy_support import SCHEMAS, arguments, execute, handback, recorded, use_worktree

if TYPE_CHECKING:
    from step_journal_contract import Journal

    from orchestrator.core.io import JsonValue
    from orchestrator.flows.build_tree import WorktreeLock

AUTHOR: Final = "deploy:fix-author"
VERIFY: Final = "deploy:fix-verify"
COMMIT: Final = "deploy:fix-commit"
INTEGRATE: Final = "integrate"
"""The failed step that puts the integration branch and other Stories' deployed work into the branch."""
RESOLVE: Final = (
    "The failed step merges the integration branch, or work another Story already deployed to AWS, into this "
    "branch, because a deployment without it would remove it. For a conflict, read both sides "
    "(`git show :2:<path>` and `git show :3:<path>`), keep the required behaviour and every resource of both, and "
    "leave no conflict marker; bring in no line of an unfinished Task's commits; "
    "in the regression ledger (.agent-workforce/regression.json and its parts in .agent-workforce/regression/) "
    "keep every requirement, mapping, run and "
    "deployedRuns entry of both. For uv.lock, resolve pyproject.toml first and then run `uv lock` without "
    "upgrading anything. Where hooks rejected the merge commit, fix what they found. Where git refused because of "
    "uncommitted changes, complete them so they can be committed. Do not stage, commit, abort, reset or stash. "
)
ADDRESS: Final = (
    "resourceFailures lists each resource CloudFormation failed, with its reason, from the stack events: "
    "address every entry by its logicalId in resourceFailuresAddressed, with the change that removes its "
    "reason. earlierFixes lists what earlier fixes of this deploy did; none of them made it succeed, so find "
    "why and do not make the same change again. A tooling file (AGENTS.md, CLAUDE.md, .claude/, .code-checks/) "
    "never reaches the deployed branch, so changing one is no fix. "
)
FEEDBACK_SUFFIX: Final = ".fix-feedback.json"


def _author(run: StepRun) -> Completion:
    """Plan a genuine deployment diagnosis session on the Story's own branch.

    Returns:
        Its validated author session as a journal child.

    """
    args = arguments(run.context, "StoryDeployFixArgs")
    feedback: Path = _feedback_path(args)
    earlier: str = (
        "\nYour earlier fix attempt for this failure did not hold; correct it with this feedback:\n"
        + feedback.read_text(encoding="utf-8")
        if feedback.is_file()
        else ""
    )
    request = (
        f"Fix the deployment failure of Story {run.context.bead} in {args['repoPath']}. "
        f"Use only that absolute worktree; branch {args.get('branch', '')}. "
        "Diagnose the supplied output and correct the source. Do not deploy or publish. "
        f"{RESOLVE if json_object(args['failure'])['step'] == INTEGRATE else ''}"
        f"{ADDRESS}"
        "Report cause, changedFiles, resourceFailuresAddressed, testCommand and evidence; the host measures "
        "changes and runs tests.\n" + json.dumps(args["failure"], ensure_ascii=False) + earlier
    )
    return reasoned(
        run,
        "deploy-failure-fixer",
        OutputContract(SCHEMAS / "deploy-fix.schema.json", "deploy fix"),
        request,
    )


def _workspace(run: StepRun, tree: Path) -> Workspace:
    """Read the Story worktree's branch and its repository's integration branch.

    Returns:
        The workspace; an argument that names a branch counts first.

    """
    facts = git_operation(run.tools, run.step["script"], ["facts", "--path", str(tree), "--repo", str(tree)])
    branch, default = (
        check_type(run.context.args.get(name) or facts[name], str) for name in ("branch", "defaultBranch")
    )
    return Workspace(tree, branch, default)


def _changed_paths(status: str) -> list[str]:
    """Read both paths of renames from git's NUL-delimited porcelain output.

    Returns:
        Paths of changed or untracked files, sorted without losing spaces or newlines.

    """
    parts = iter(status.split("\0"))
    paths: set[str] = set()
    for entry in parts:
        prefix, path = entry[:3], entry[3:]
        if not path:
            continue
        paths.add(path)
        if "R" in prefix[:2] or "C" in prefix[:2]:
            paths.add(next(parts, ""))
    return sorted(path for path in paths if path)


def _verify(run: StepRun) -> Completion:
    """Measure changes and run the explicitly declared regression command directly.

    Returns:
        The actual changed paths, cause, test command and test exit verdict.

    Raises:
        StepError: The fixer changed no file, left a conflict unresolved, or brought unfinished work in.

    """
    tree = Path(check_type(run.context.args["repoPath"], str))
    msg: str = "no-change"
    unresolved: list[str] = build_integration.unresolved(run.tools, tree)
    if unresolved:
        raise StepError(msg, OTHER_CAUSE, ("the conflict is still unresolved in", *unresolved))
    if build_integration.picking(run.tools, tree) is not None:
        base: str = _workspace(run, tree).default_branch
        found: list[str] = [
            f"{line.path}: {line.text} ({', '.join(line.tasks) or 'names no Task'})"
            for line in deploy_integration.unfinished_lines(run.tools, tree, base)
        ]
        if found:
            raise StepError(VERIFY, OTHER_CAUSE, ("the resolution brings in unfinished work; take it out", *found))
    status = run.tools.git(tree, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], stage=VERIFY)
    changed: list[JsonValue] = list(_changed_paths(status.stdout))
    if not changed:
        raise StepError(msg, OTHER_CAUSE, ("deployment fixer changed no file",))
    if not classify_tooling_paths(run.tools, tree).product:
        raise StepError(
            VERIFY,
            OTHER_CAUSE,
            (
                "the fix changes only tooling files, which no Story commit carries; fix the deploy itself",
                *map(str, changed),
            ),
        )
    unaddressed: list[str] = _unaddressed(run)
    if unaddressed:
        raise StepError(VERIFY, OTHER_CAUSE, ("address each failed resource by its logicalId", *unaddressed))
    test = check_type(latest(run, "testCommand") or latest(run, "fixTestCommand") or "", str).strip()
    passed = False
    if test:
        result = run_suite(run.tools, tree, test, run.context.work / "deploy-fix-tests.json", VERIFY)
        passed = result.exit_code == 0
    return Completion(
        artifacts=(
            value_artifact("fixCause", latest(run, "cause") or latest(run, "fixCause") or ""),
            value_artifact("fixTestCommand", test),
            value_artifact("fixChangedFiles", changed),
            value_artifact("fixTestsPassed", passed),
        ),
    )


def _unaddressed(run: StepRun) -> list[str]:
    """Name each failed resource of the failure the fixer's resourceFailuresAddressed does not.

    Returns:
        ``<logicalId> (<stack>): <reason>`` for each.

    """
    failure: dict[str, JsonValue] = json_object(run.context.args["failure"])
    rows: list[object] = check_type(failure.get("resourceFailures", []), list)
    addressed: set[str] = {
        str(json_object(entry).get("logicalId"))
        for entry in check_type(latest(run, "resourceFailuresAddressed") or [], list)
    }
    return [
        f"{row['logicalId']} ({row['stack']}): {row['reason']}"
        for row in map(json_object, rows)
        if row.get("logicalId") not in addressed
    ]


def _commit(run: StepRun) -> Completion:
    """Conclude an operation in progress with the fix, or commit the fix, through the repository's normal hooks.

    Returns:
        The independently read commit id.

    """
    tree = Path(check_type(run.context.args["repoPath"], str))
    if build_integration.in_progress(run.tools, tree):
        build_integration.resolve(run.tools, tree)
    cause = check_type(latest(run, "fixCause") or "deployment failure", str)
    message = f"fix the deploy of Story {run.context.bead}: {cause[:160]}"
    commit = checkpoint(run.tools, _workspace(run, tree), message)
    return Completion(artifacts=(value_artifact("fixCommit", commit),))


def _feedback_path(args: dict[str, JsonValue]) -> Path:
    """Name the file that holds the feedback of a fix step's failed attempt, beside the Story's journal.

    Returns:
        ``<journal>.<fix step id>.fix-feedback.json``.

    """
    reference: dict[str, JsonValue] = json_object(args["journal"])
    journal: Path = Path(check_type(reference["path"], str))
    return journal.with_name(f"{journal.name}.{check_type(reference['step'], str)}{FEEDBACK_SUFFIX}")


def _attempt_again(args: dict[str, JsonValue]) -> None:
    """Set a fix attempt that failed back to its fixer, with the failure as the fixer's feedback.

    When a step of the fix step's attempt failed (the fixer changed nothing, the tests or the commit
    failed), the driver dispatches the fix again only once its inputs changed. The attempt then
    starts again at the fixer: the failures are written as its feedback and the fixer, the
    measurement and the commit are set back to planned (``step_journal.invalidate_from``). The
    fixer's session reuses its accepted output when its inputs, feedback included, are unchanged.
    """
    reference: dict[str, JsonValue] = json_object(args["journal"])
    path: Path = Path(check_type(reference["path"], str))
    parent: StepId = StepId(check_type(reference["step"], str))

    def change(journal: Journal) -> str:
        children = step_journal.find_step(journal, parent)["steps"]
        failed: list[str] = [
            f"{child.get('script', '')}: {child.get('failure', '')}"
            for child in children
            if child["status"] == STATUS_FAILED
        ]
        author = next((child for child in children if child.get("script") == AUTHOR), None)
        if not failed or author is None:
            return ""
        step_journal.invalidate_from(journal, author["id"], step_journal.timestamp(), within=parent)
        return "\n".join(failed)

    feedback: str = step_journal.update_journal(path, change)
    if feedback:
        _feedback_path(args).write_text(feedback, encoding="utf-8")


def run(context: RunContext) -> dict[str, JsonValue]:
    """Run the existing deploy-fix child plan through the Python journal runner.

    Returns:
        The driver's fix result, preserving its cause, changes, tests and commit fields.

    """
    args = arguments(context, "StoryDeployFixArgs")
    lock: WorktreeLock = use_worktree(context, args)
    _attempt_again(args)
    registry = Registry()
    registry.script_step(AUTHOR)(_author)
    registry.script_step(VERIFY)(_verify)
    registry.script_step(COMMIT)(_commit)
    runner = execute(context, args, "deploy:fix", registry)
    lock.release()
    results = recorded(runner, ("fixCause", "fixChangedFiles", "fixTestsPassed", "fixCommit"))
    return handback(
        context,
        "fixed",
        f"Story {context.bead}: deployment fix measured and committed",
        cause=results.get("fixCause"),
        changedFiles=results.get("fixChangedFiles", []),
        testsPassed=results.get("fixTestsPassed", False),
        commit=results.get("fixCommit"),
    )
