"""Diagnose deployment failures, then measure and commit the resulting Story changes, or record who must act.

A failed ``integrate`` step leaves a merge or pick in progress in the Story's worktree: the fixer
resolves it in place, and the commit step concludes it with the fix.

The fixer names how the failure is resolved (``resolution``). ``changed``: its files fix it; they are
measured, the test command it names must pass, and they are committed. ``rerun``: the failure no
longer occurs with no change; the command it ran to show that runs again here and must exit 0, and the
driver deploys again with no agent. ``design``: the approved specification requires what AWS refuses;
its text is recorded as a ``wrong-spec`` correction (``deploy_corrections``) and the Story waits for
it. ``outside``: another repository must change, recorded as a ``missing-work`` correction for that
repository that the Story waits for; or AWS dev itself holds what blocks the deploy (owner
``aws-dev``), which the driver's recovery does not clear, and the Story stops with a finding naming it.

A fix that fails its measurement or its commit is handed back to the fixer once within the same
dispatch, with the failure as its feedback (:func:`_attempt_again`). A commit the repository's hooks
reject writes every finding to a file the feedback names; hooks that only fixed files commit again at
once, and hooks that cannot run get the build lane's environment repair before one more commit. When
the second attempt fails too and its hook findings did not shrink, the fix hands back ``fix-stalled``,
and the driver stops the Story with a finding until its inputs change.
"""

from __future__ import annotations

import json
import re
from itertools import starmap
from pathlib import Path
from typing import TYPE_CHECKING, Final

import beadgraph
from step_journal_contract import STATUS_FAILED, StepId
from typeguard import check_type

from orchestrator.core import corrections, step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object, safe_key, write_json
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import build_findings, build_hooks, build_integration, deploy_corrections, deploy_integration
from orchestrator.flows.build_sessions import OutputContract, attach, latest, reasoned
from orchestrator.flows.build_suite import SuiteResult, run_suite
from orchestrator.flows.build_workspace import (
    HookAutoFixedError,
    HookRejectionError,
    HookUnrunnableError,
    Workspace,
    checkpoint,
    classify_tooling_paths,
    git_operation,
)
from orchestrator.flows.deploy_support import PLUGIN, SCHEMAS, arguments, execute, handback, recorded, use_worktree

if TYPE_CHECKING:
    from step_journal_contract import Journal

    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_run import JournalRunner
    from orchestrator.flows.build_tree import WorktreeLock

AUTHOR: Final = "deploy:fix-author"
VERIFY: Final = "deploy:fix-verify"
COMMIT: Final = "deploy:fix-commit"
RETRIED: Final = frozenset({VERIFY, COMMIT})
"""The steps whose failure is handed back to the fixer once within the same dispatch."""
STALLED: Final = "fix-stalled"
"""The stage of a fix whose second attempt in a dispatch failed too, with no fewer hook findings."""
INTEGRATE: Final = "integrate"
"""The failed step that puts the integration branch and other Stories' deployed work into the branch."""
DEPLOYED_TESTS: Final = "deployed-tests"
"""The failed step whose deployment validation tests (``task test:deployment``) failed after a deploy succeeded."""
CHANGED: Final = "changed"
RERUN: Final = "rerun"
DESIGN: Final = "design"
OUTSIDE: Final = "outside"
AWS_DEV: Final = "aws-dev"
"""The owner of a cause that AWS dev itself holds, which no repository's code removes."""
PIPELINE: Final = "pipeline"
"""The owner of a check the pipeline provides that rejects what AWS accepts."""
UNRECORDED_OWNERS: Final = frozenset({AWS_DEV, PIPELINE})
"""Owners the driver holds or stops the Story for itself, with no correction record."""
TEST_TAIL: Final = 40
"""How many of the last lines of a failed command's output a failure carries."""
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
TESTED: Final = (
    "The deploy succeeded; the repository's deployment validation tests (`task test:deployment`) failed against "
    "AWS dev. Read the deployed.json the output names as its evidence. Fix the code or, where the test is wrong, "
    "the test. Your testCommand runs the unit tests of the code you changed; the redeploy runs "
    "`task test:deployment` again. "
)
ADDRESS: Final = (
    "resourceFailures lists each resource CloudFormation failed, with its reason, from the stack events: "
    "address every entry by its logicalId in resourceFailuresAddressed, with the change that removes its "
    "reason. earlierFixes lists what earlier fixes of this deploy did; none of them made it succeed, so find "
    "why and do not make the same change again. A tooling file (AGENTS.md, CLAUDE.md, .claude/, .code-checks/) "
    "never reaches the deployed branch, so changing one is no fix. "
)
RESOLUTIONS: Final = (
    "Report resolution. changed: the files you changed fix it, and your testCommand passes. rerun: the failure "
    "no longer occurs with no change; give rerunEvidence, the one command you ran from the tree root that shows "
    "it and its exit status, which the host runs again and requires to exit 0. design: the approved specification "
    "or design requires what AWS refuses; change no file and give specCorrection (the document's absolute path, "
    "its exact current text, the text that would let a deployable stack meet it, and why). outside: the cause "
    "lies outside this repository; change no file and give owner, the repository whose code must change, or "
    "aws-dev when the account itself holds what blocks the deploy and no repository's code removes it. "
)
FEEDBACK_SUFFIX: Final = ".fix-feedback.json"
FIX_FOLDER: Final = "deploy-fix"


class FixFindingsError(StepError):
    """The repository's commit hooks rejected the fix; every finding is in the findings file."""

    def __init__(self, findings: Path, found: tuple[build_findings.Finding, ...]) -> None:
        """Name the findings file and keep the findings' keys, so a second attempt can be compared."""
        super().__init__(
            COMMIT,
            OTHER_CAUSE,
            (
                f"the repository's commit hooks rejected the fix; fix every finding in {findings}",
                build_findings.listing(found),
            ),
        )
        self.keys: list[str] = build_findings.keys(found)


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
    step: JsonValue = json_object(args["failure"])["step"]
    request = (
        f"Fix the deployment failure Story {run.context.bead}'s deploy met in {args['repoPath']}: the Story's "
        "worktree, or the worktree of a repository whose stacks the Story's stacks read, on a fix branch cut from "
        "its develop. "
        f"Use only that absolute worktree; branch {args.get('branch', '')}. "
        "Diagnose the supplied output and correct the source. Do not deploy or publish. "
        f"{RESOLVE if step == INTEGRATE else ''}"
        f"{TESTED if step == DEPLOYED_TESTS else ''}"
        f"{ADDRESS}{RESOLUTIONS}"
        "Report cause, resolution, changedFiles, resourceFailuresAddressed, testCommand and evidence; the host "
        "measures changes and runs tests.\n" + json.dumps(args["failure"], ensure_ascii=False) + earlier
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


def _resolution(run: StepRun) -> str:
    """Read how the fixer resolved the failure.

    Returns:
        ``changed``, ``rerun``, ``design`` or ``outside``.

    """
    return check_type(latest(run, "resolution") or CHANGED, str)


def _tail(result: SuiteResult) -> str:
    return "\n".join(f"{result.stdout}\n{result.stderr}".strip().splitlines()[-TEST_TAIL:])


def _cause(run: StepRun) -> JsonValue:
    return latest(run, "cause") or latest(run, "fixCause") or ""


def _verify(run: StepRun) -> Completion:
    """Act on the fixer's resolution: measure and test its change, rerun its command, or record who must act.

    Returns:
        The resolution, the cause, and what the resolution produced: the changed paths, test command and
        test verdict; the rerun command; or the correction record and the owner. A resolution whose
        evidence does not hold raises the ``StepError`` of the function that checks it.

    """
    tree = Path(check_type(run.context.args["repoPath"], str))
    resolution: str = _resolution(run)
    shared: tuple[JsonValue, ...] = (resolution, _cause(run))
    if resolution == RERUN:
        return _rerun(run, tree, shared)
    if resolution in {DESIGN, OUTSIDE}:
        return _elsewhere(run, resolution, shared)
    return _changed(run, tree, shared)


def _resolved(shared: tuple[JsonValue, ...], *rest: tuple[str, JsonValue]) -> Completion:
    resolution, cause = shared
    return Completion(
        artifacts=(
            value_artifact("fixResolution", resolution),
            value_artifact("fixCause", cause),
            *starmap(value_artifact, rest),
        ),
    )


def _rerun(run: StepRun, tree: Path, shared: tuple[JsonValue, ...]) -> Completion:
    """Run the command the fixer says shows the failure no longer occurs.

    Returns:
        The resolution and the command, which exited 0.

    Raises:
        StepError: The command failed, so the failure still occurs.

    """
    evidence: dict[str, JsonValue] = json_object(latest(run, "rerunEvidence"))
    command: str = check_type(evidence["command"], str)
    result: SuiteResult = run_suite(run.tools, tree, command, run.context.work / "deploy-fix-rerun.json", VERIFY)
    if result.exit_code != 0:
        stated: str = f"the rerun command `{command}` exited {result.exit_code}, so the failure still occurs"
        raise StepError(VERIFY, OTHER_CAUSE, (stated, str(result.evidence), _tail(result)))
    return _resolved(shared, ("fixRerun", {"command": command, "exitCode": result.exit_code}))


def _failure_file(run: StepRun) -> Path:
    """Write the failure the fixer worked from, as the evidence of a correction record.

    Returns:
        The file.

    """
    path: Path = run.context.work / FIX_FOLDER / f"{safe_key(str(run.step['id']))}-failure.json"
    write_json(path, run.context.args["failure"])
    return path


def _elsewhere(run: StepRun, resolution: str, shared: tuple[JsonValue, ...]) -> Completion:
    """Record what the fixer found must change outside the Story's code, for the Story to wait on.

    Returns:
        The resolution, the owner and the correction record; no record for owner ``aws-dev`` or ``pipeline``.

    Raises:
        StepError: The record cannot be written; the fixer gets the reason as feedback.

    """
    story: str = str(run.bead)
    failure: Path = _failure_file(run)
    owner: str = check_type(latest(run, "owner") or "", str) if resolution == OUTSIDE else ""
    if owner in UNRECORDED_OWNERS:
        return _resolved(shared, ("fixOwner", owner))
    graph: beadgraph.Graph = run.tools.portfolio_read(VERIFY, beadgraph.load, control_repo())
    try:
        problem: corrections.Problem = (
            _design_problem(run, failure) if resolution == DESIGN else _outside_problem(run, owner, failure)
        )
        record: Path = deploy_corrections.record(graph, story, problem, str(failure))
    except deploy_corrections.DeployCorrectionError as error:
        raise StepError(VERIFY, OTHER_CAUSE, (f"the {resolution} resolution cannot be recorded", str(error))) from error
    return _resolved(shared, ("fixOwner", owner), ("fixCorrection", str(record)))


def _design_problem(run: StepRun, failure: Path) -> corrections.Problem:
    """State the specification text the fixer found no deployable stack can meet.

    Returns:
        The ``wrong-spec`` problem, whose authority is the failure and the fixer's reason.

    """
    correction: dict[str, JsonValue] = json_object(latest(run, "specCorrection"))
    reason: str = check_type(correction["reason"], str)
    heading: str = f"# The deploy of Story {run.bead} fails in AWS dev"
    authority: Path = failure.with_name(f"{failure.stem}-authority.md")
    authority.write_text(f"{heading}\n\n{_cause(run)}\n\n{reason}\n", encoding="utf-8")
    entry: dict[str, JsonValue] = {
        "file": correction["file"],
        "wrongText": correction["currentText"],
        "reason": f"{reason} Proposed text: {correction['proposedText']}",
        "authority": {"path": str(authority), "heading": heading, "text": reason},
    }
    return deploy_corrections.wrong(entry, [str(failure), str(authority)])


def _outside_problem(run: StepRun, owner: str, failure: Path) -> corrections.Problem:
    """State the work another repository must do before the Story's deploy can succeed.

    Returns:
        The ``missing-work`` problem of that repository, one per repository and Story.

    """
    story: str = str(run.bead)
    tree: str = Path(check_type(run.context.args["repoPath"], str)).name
    statement: str = (
        f"The deploy of Story {story} ({tree}) to AWS dev fails, and its deploy fixer found the cause in {owner}: "
        f"{_cause(run)}. The work is the change in {owner} that removes it; the Story deploys again once it is done"
    )
    output: str = f"the change in {owner} that lets Story {story} deploy"
    key: str = "-".join(re.findall(r"[a-z0-9]+", f"story-deploy-{story}".lower()))
    return deploy_corrections.missing(owner, key, output, statement, [str(failure)])


def _changed(run: StepRun, tree: Path, shared: tuple[JsonValue, ...]) -> Completion:
    """Measure the fixer's change and run the test command it names.

    Returns:
        The actual changed paths, the test command and its passing verdict.

    Raises:
        StepError: The fixer changed no file, left a conflict unresolved, brought unfinished work in, left a
            failed resource unaddressed, or its tests failed.

    """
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
        raise StepError(msg, OTHER_CAUSE, ("deployment fixer reported resolution changed and changed no file",))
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
    if test:
        result = run_suite(run.tools, tree, test, run.context.work / "deploy-fix-tests.json", VERIFY)
        if result.exit_code != 0:
            stated: str = f"the test command `{test}` exited {result.exit_code}; the fix must pass it"
            raise StepError(VERIFY, OTHER_CAUSE, (stated, str(result.evidence), _tail(result)))
    return _resolved(
        shared,
        ("fixTestCommand", test),
        ("fixChangedFiles", changed),
        ("fixTestsPassed", bool(test)),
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


def _committed(run: StepRun, tree: Path) -> str:
    """Conclude an operation in progress with the fix, or commit the fix, through the repository's hooks.

    Returns:
        The commit id.

    """
    if build_integration.in_progress(run.tools, tree):
        build_integration.resolve(run.tools, tree)
    cause = check_type(latest(run, "fixCause") or "deployment failure", str)
    return checkpoint(run.tools, _workspace(run, tree), f"fix the deploy of Story {run.context.bead}: {cause[:160]}")


def _commit(run: StepRun) -> Completion:
    """Commit a changed fix; a fix of any other resolution has nothing to commit.

    Hooks that only fixed files commit again at once, with their fixes staged. Hooks that cannot run get
    the build lane's repair of their environment (``build_hooks.run_repair``) and one more commit. Hooks
    that report findings write every finding to a file, which the failure names for the fixer.

    Returns:
        The independently read commit id; nothing when the resolution is not ``changed``.

    Raises:
        FixFindingsError: The hooks reported findings.

    """
    if _resolution(run) != CHANGED:
        return Completion(artifacts=())
    tree = Path(check_type(run.context.args["repoPath"], str))
    try:
        commit: str = _committed(run, tree)
    except HookAutoFixedError:
        commit = _committed(run, tree)
    except HookUnrunnableError:
        build_hooks.run_repair(run, hooks=True, tree=tree)
        commit = _committed(run, tree)
    except HookRejectionError as rejection:
        evidence: str = rejection.evidence[-1]
        found: tuple[build_findings.Finding, ...] = build_findings.parse_hooks(
            build_findings.output_of(Path(evidence)),
        )
        path: Path = run.context.work / FIX_FOLDER / f"{safe_key(str(run.step['id']))}-hook-findings.json"
        raise FixFindingsError(build_findings.write(path, found, evidence), found) from rejection
    return Completion(artifacts=(value_artifact("fixCommit", commit),))


def _feedback_path(args: dict[str, JsonValue]) -> Path:
    """Name the file that holds the feedback of a fix step's failed attempt, beside the Story's journal.

    Returns:
        ``<journal>.<fix step id>.fix-feedback.json``.

    """
    reference: dict[str, JsonValue] = json_object(args["journal"])
    journal: Path = Path(check_type(reference["path"], str))
    return journal.with_name(f"{journal.name}.{check_type(reference['step'], str)}{FEEDBACK_SUFFIX}")


def _attempt_again(args: dict[str, JsonValue]) -> bool:
    """Set a fix attempt that failed back to its fixer, with the failure as the fixer's feedback.

    When a step of the fix step's attempt failed (the fixer changed nothing, the tests or the commit
    failed), the attempt starts again at the fixer: the failures are written as its feedback and the
    fixer, the measurement and the commit are set back to planned (``step_journal.invalidate_from``).
    The fixer's session reuses its accepted output when its inputs, feedback included, are unchanged.

    Returns:
        True when a failed attempt was set back.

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
    return bool(feedback)


def _failed_at(args: dict[str, JsonValue]) -> str | None:
    """Name the child step of the fix that failed last.

    Returns:
        Its script; None when none failed.

    """
    reference: dict[str, JsonValue] = json_object(args["journal"])
    journal: Journal = step_journal.read_journal(Path(check_type(reference["path"], str)))
    children = step_journal.find_step(journal, StepId(check_type(reference["step"], str)))["steps"]
    failed: list[str] = [str(child.get("script", "")) for child in children if child["status"] == STATUS_FAILED]
    return failed[-1] if failed else None


def _shrank(first: StepError, second: StepError) -> bool:
    """Tell whether the second attempt made progress on the hooks' findings.

    Returns:
        True when both attempts were rejected by the hooks and the second left fewer findings.

    """
    return (
        isinstance(first, FixFindingsError)
        and isinstance(second, FixFindingsError)
        and build_findings.shrank(first.keys, second.keys)
    )


def _executed(context: RunContext, args: dict[str, JsonValue], registry: Registry) -> JournalRunner:
    """Run the fix, and hand a failed measurement or commit back to the fixer once within this dispatch.

    Returns:
        The runner after every child step succeeded.

    Raises:
        StepError: The fix failed outside the measurement and the commit; or both attempts failed, as the
            second attempt's failure when its hook findings shrank, else as ``fix-stalled`` with both.

    """
    try:
        return execute(context, args, "deploy:fix", registry)
    except StepError as first:
        if _failed_at(args) not in RETRIED or not _attempt_again(args):
            raise
        try:
            return execute(context, args, "deploy:fix", registry)
        except StepError as second:
            if _shrank(first, second):
                raise
            raise StepError(STALLED, OTHER_CAUSE, (str(first), str(second))) from second


def run(context: RunContext) -> dict[str, JsonValue]:
    """Run the existing deploy-fix child plan through the Python journal runner.

    Returns:
        The driver's fix result, preserving its resolution, cause, changes, tests, commit and correction fields.

    """
    args = arguments(context, "StoryDeployFixArgs")
    lock: WorktreeLock = use_worktree(context, args)
    _attempt_again(args)
    registry = Registry()
    registry.script_step(AUTHOR)(_author)
    registry.script_step(VERIFY)(_verify)
    registry.script_step(COMMIT)(_commit)
    attach(registry, PLUGIN)
    runner = _executed(context, args, registry)
    lock.release()
    results = recorded(
        runner,
        ("fixResolution", "fixCause", "fixChangedFiles", "fixTestsPassed", "fixCommit", "fixOwner", "fixCorrection"),
    )
    return handback(
        context,
        "fixed",
        f"Story {context.bead}: deployment fix resolved as {results.get('fixResolution', CHANGED)}",
        resolution=results.get("fixResolution", CHANGED),
        cause=results.get("fixCause"),
        changedFiles=results.get("fixChangedFiles", []),
        testsPassed=results.get("fixTestsPassed", False),
        commit=results.get("fixCommit"),
        owner=results.get("fixOwner"),
        correction=results.get("fixCorrection"),
    )
