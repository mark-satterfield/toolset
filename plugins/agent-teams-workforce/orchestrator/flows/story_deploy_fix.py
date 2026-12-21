"""Diagnose deployment failures, then measure and commit the resulting fix, or name who must act.

The fixer works in the deploy fix's own worktree, on its own branch ``deploy-fix/<repository>-<develop
head>-<n>`` cut from ``origin/develop``, which the driver opens and whose pull request into ``develop`` the
driver opens with ``skillspoke-pr`` once the fix is committed. The deploy-failure-fixer diagnoses the
failure and writes every fix outside the CDK app; when its diagnosis names a cause in the CDK app, its
stacks or its constructs (``cdkCause``), cdk-stack-author writes the CDK fix in the same worktree from
that diagnosis and its CloudFormation evidence. Neither agent commits.

The fixer names how the failure is resolved (``resolution``). ``changed``: its files fix it; they are
measured, the test command it names must pass, and they are committed on the fix's branch. ``rerun``: the failure no
longer occurs with no change; the command it ran to show that runs again here and must exit 0, and the
driver deploys again with no agent. Where the approved specification requires what AWS refuses, the
fixer changes the code to what AWS accepts (``changed``) and states the departure; the Story's deploy
records what was built in the architecture. ``outside``: the cause lies outside the repository; the
fixer names its owner (another repository, ``pipeline`` for the pipeline's own check, or ``aws-dev``
for what AWS dev itself holds), and the driver holds or stops the Story with a finding naming it.

A fix that fails its measurement or its commit is handed back to the fixer once within the same
dispatch, with the failure as its feedback (:func:`_attempt_again`). A commit the repository's hooks
reject writes every finding to a file the feedback names; hooks that only fixed files commit again at
once, and hooks that cannot run get the build lane's environment repair before one more commit. When
the second attempt fails too and its hook findings did not shrink, the fix hands back ``fix-stalled``,
and the driver stops the Story with a finding until its inputs change.
"""

from __future__ import annotations

import json
from itertools import starmap
from pathlib import Path
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object, safe_key
from orchestrator.core.journal_registry import Registry
from orchestrator.core.journal_steps import Completion, StepRun, value_artifact
from orchestrator.core.models import RunContext, StepError
from orchestrator.core.plan_contract import STATUS_FAILED, StepId
from orchestrator.flows import build_findings, build_hooks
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
from orchestrator.flows.deploy_support import PLUGIN, SCHEMAS, arguments, execute, handback, recorded

if TYPE_CHECKING:
    from orchestrator.core.io import JsonValue
    from orchestrator.core.journal_run import JournalRunner
    from orchestrator.core.plan_contract import Journal

AUTHOR: Final = "deploy:fix-author"
CDK: Final = "deploy:fix-cdk"
CDK_AUTHOR: Final = "cdk-stack-author"
VERIFY: Final = "deploy:fix-verify"
COMMIT: Final = "deploy:fix-commit"
RETRIED: Final = frozenset({VERIFY, COMMIT})
"""The steps whose failure is handed back to the fixer once within the same dispatch."""
STALLED: Final = "fix-stalled"
"""The stage of a fix whose second attempt in a dispatch failed too, with no fewer hook findings."""
DEPLOYED_TESTS: Final = "deployed-tests"
"""The failed step whose deployment validation tests (``task test:deployment``) failed after a deploy succeeded."""
CHANGED: Final = "changed"
RERUN: Final = "rerun"
OUTSIDE: Final = "outside"
AWS_DEV: Final = "aws-dev"
"""The owner of a cause that AWS dev itself holds, which no repository's code removes."""
PIPELINE: Final = "pipeline"
"""The owner of a check the pipeline provides that rejects what AWS accepts."""
TEST_TAIL: Final = 40
"""How many of the last lines of a failed command's output a failure carries."""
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
    "never reaches develop through a deploy fix, so changing one is no fix. "
)
CDK_SPLIT: Final = (
    "When the cause, or part of it, lies in the CDK app, its stacks or its constructs, write no CDK code: set "
    "cdkCause true, resolution changed, and give cdkDiagnosis and cloudFormationEvidence; cdk-stack-author then "
    "writes the CDK fix in this worktree. Fix everything else yourself (Lambda packaging, application code, a "
    "test the fix proves wrong, a checker finding) and list in resourceFailuresAddressed only the entries your "
    "own change addresses. Otherwise set cdkCause false. "
)
RESOLUTIONS: Final = (
    "Report resolution. changed: the files you changed fix it, and your testCommand passes. rerun: the failure "
    "no longer occurs with no change; give rerunEvidence, the one command you ran from the tree root that shows "
    "it and its exit status, which the host runs again and requires to exit 0. Where the approved specification or "
    "design requires what AWS refuses, change the code to what AWS accepts and state the departure in notes. "
    "outside: the cause "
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
    """Plan a genuine deployment diagnosis session in the deploy fix's own worktree.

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
        f"Fix the deployment failure Story {run.context.bead}'s deploy met in {args['repoPath']}: the deploy "
        "fix's own worktree, of the Story's repository or of a repository whose stacks the Story's stacks read, "
        "on its own branch cut from that repository's develop. "
        f"Use only that absolute worktree; branch {args.get('branch', '')}. "
        "Diagnose the supplied output and correct the source. Do not deploy, publish, push or open a pull request. "
        f"{TESTED if step == DEPLOYED_TESTS else ''}"
        f"{ADDRESS}{CDK_SPLIT}{RESOLUTIONS}"
        "Report cause, resolution, cdkCause, changedFiles, resourceFailuresAddressed, testCommand and evidence; "
        "the host measures changes and runs tests.\n" + json.dumps(args["failure"], ensure_ascii=False) + earlier
    )
    return reasoned(
        run,
        "deploy-failure-fixer",
        OutputContract(SCHEMAS / "deploy-fix.schema.json", "deploy fix"),
        request,
    )


def _cdk_cause(run: StepRun) -> bool:
    """Tell whether the fixer's diagnosis names a cause in the CDK app, its stacks or its constructs.

    Returns:
        The fixer's ``cdkCause``.

    """
    return latest(run, "cdkCause") is True


def _cdk(run: StepRun) -> Completion:
    """Start cdk-stack-author for the CDK fix when the diagnosis names a CDK cause.

    Returns:
        Its validated session as a journal child; nothing when the cause is not in the CDK app.

    """
    if not _cdk_cause(run):
        return Completion(artifacts=())
    args = arguments(run.context, "StoryDeployFixArgs")
    request = (
        f"Write the CDK fix of the deployment failure Story {run.context.bead}'s deploy met in {args['repoPath']}: "
        "the deploy fix's own worktree, cut from develop. "
        f"Use only that absolute worktree; branch {args.get('branch', '')}. The deploy-failure-fixer diagnosed a "
        "cause in the CDK app, its stacks or its constructs and fixed everything else. Change the CDK app, its "
        "stacks and its constructs so the cause is removed, with the smallest change that removes it. Every name "
        "and decision stays as the stacks, the Task, its spec or the matrix give it, unless AWS refuses what it "
        "requires: then change the code to what AWS accepts and state each departure in notes. You may read the "
        "failed stacks with aws___run_script, read-only, in AWS dev only: never a call that creates, updates or "
        "deletes anything. Do not deploy, destroy, publish, commit, push or open a pull request, and change no "
        "test: name each test the fix proves wrong in testIssues. Address each resourceFailures entry the "
        "diagnosis assigns to the CDK in cdkResourceFailuresAddressed, by its logicalId. Name in cdkTestCommand "
        "the command that runs the synth assertion tests; the host runs it.\n"
        f"Diagnosis: {latest(run, 'cdkDiagnosis')}\n"
        f"CloudFormation evidence: {latest(run, 'cloudFormationEvidence')}\n"
        + json.dumps(args["failure"], ensure_ascii=False)
    )
    return reasoned(
        run,
        CDK_AUTHOR,
        OutputContract(SCHEMAS / "deploy-cdk-fix.schema.json", "deploy CDK fix"),
        request,
    )


async def _workspace(run: StepRun, tree: Path) -> Workspace:
    """Read the deploy fix worktree's branch and its repository's integration branch.

    Returns:
        The workspace; an argument that names a branch counts first.

    """
    facts = await git_operation(run.tools, run.step["script"], ["facts", "--path", str(tree), "--repo", str(tree)])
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
        ``changed``, ``rerun`` or ``outside``.

    """
    return check_type(latest(run, "resolution") or CHANGED, str)


def _tail(result: SuiteResult) -> str:
    return "\n".join(f"{result.stdout}\n{result.stderr}".strip().splitlines()[-TEST_TAIL:])


def _cause(run: StepRun) -> JsonValue:
    return latest(run, "cause") or latest(run, "fixCause") or ""


async def _verify(run: StepRun) -> Completion:
    """Act on the fixer's resolution: measure and test its change, rerun its command, or name who must act.

    Returns:
        The resolution, the cause, and what the resolution produced: the changed paths, test command and
        test verdict; the rerun command; or the owner. A resolution whose
        evidence does not hold raises the ``StepError`` of the function that checks it.

    """
    tree = Path(check_type(run.context.args["repoPath"], str))
    resolution: str = _resolution(run)
    shared: tuple[JsonValue, ...] = (resolution, _cause(run))
    if resolution == RERUN:
        return await _rerun(run, tree, shared)
    if resolution == OUTSIDE:
        return _resolved(shared, ("fixOwner", check_type(latest(run, "owner") or "", str)))
    return await _changed(run, tree, shared)


def _resolved(shared: tuple[JsonValue, ...], *rest: tuple[str, JsonValue]) -> Completion:
    resolution, cause = shared
    return Completion(
        artifacts=(
            value_artifact("fixResolution", resolution),
            value_artifact("fixCause", cause),
            *starmap(value_artifact, rest),
        ),
    )


async def _rerun(run: StepRun, tree: Path, shared: tuple[JsonValue, ...]) -> Completion:
    """Run the command the fixer says shows the failure no longer occurs.

    Returns:
        The resolution and the command, which exited 0.

    Raises:
        StepError: The command failed, so the failure still occurs.

    """
    evidence: dict[str, JsonValue] = json_object(latest(run, "rerunEvidence"))
    command: str = check_type(evidence["command"], str)
    result: SuiteResult = await run_suite(run.tools, tree, command, run.context.work / "deploy-fix-rerun.json", VERIFY)
    if result.exit_code != 0:
        stated: str = f"the rerun command `{command}` exited {result.exit_code}, so the failure still occurs"
        raise StepError(VERIFY, OTHER_CAUSE, (stated, str(result.evidence), _tail(result)))
    return _resolved(shared, ("fixRerun", {"command": command, "exitCode": result.exit_code}))


async def _changed(run: StepRun, tree: Path, shared: tuple[JsonValue, ...]) -> Completion:
    """Measure the fix's change and run the test commands the fixer and cdk-stack-author name.

    Returns:
        The actual changed paths, the test command and its passing verdict.

    Raises:
        StepError: The fix changed no file, left a failed resource unaddressed, proved a test wrong that
            the CDK fix names, or its tests failed.

    """
    msg: str = "no-change"
    status = await run.tools.git(tree, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], stage=VERIFY)
    changed: list[JsonValue] = list(_changed_paths(status.stdout))
    if not changed:
        raise StepError(msg, OTHER_CAUSE, ("deployment fixer reported resolution changed and changed no file",))
    if not (await classify_tooling_paths(run.tools, tree)).product:
        raise StepError(
            VERIFY,
            OTHER_CAUSE,
            (
                "the fix changes only tooling files, which the fix's commit never carries; fix the deploy itself",
                *map(str, changed),
            ),
        )
    unaddressed: list[str] = _unaddressed(run)
    if unaddressed:
        raise StepError(VERIFY, OTHER_CAUSE, ("address each failed resource by its logicalId", *unaddressed))
    cdk: bool = _cdk_cause(run)
    issues: list[str] = check_type(latest(run, "testIssues") or [], list[str]) if cdk else []
    if issues:
        wrong: str = "the CDK fix proves these tests wrong; correct each to assert what the fixed template must contain"
        raise StepError(VERIFY, OTHER_CAUSE, (wrong, *issues))
    commands: tuple[str, ...] = (
        check_type(latest(run, "testCommand") or "", str).strip(),
        check_type(latest(run, "cdkTestCommand") or "", str).strip() if cdk else "",
    )
    test: str = " && ".join(dict.fromkeys(command for command in commands if command))
    if test:
        result = await run_suite(run.tools, tree, test, run.context.work / "deploy-fix-tests.json", VERIFY)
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
    """Name each failed resource of the failure that neither the fixer nor the CDK fix addresses.

    Returns:
        ``<logicalId> (<stack>): <reason>`` for each.

    """
    failure: dict[str, JsonValue] = json_object(run.context.args["failure"])
    rows: list[object] = check_type(failure.get("resourceFailures", []), list)
    names: tuple[str, ...] = ("resourceFailuresAddressed",)
    if _cdk_cause(run):
        names = (*names, "cdkResourceFailuresAddressed")
    addressed: set[str] = {
        str(json_object(entry).get("logicalId"))
        for name in names
        for entry in check_type(latest(run, name) or [], list)
    }
    return [
        f"{row['logicalId']} ({row['stack']}): {row['reason']}"
        for row in map(json_object, rows)
        if row.get("logicalId") not in addressed
    ]


async def _committed(run: StepRun, tree: Path) -> str:
    """Commit the fix through the repository's hooks.

    Returns:
        The commit id.

    """
    cause = check_type(latest(run, "fixCause") or "deployment failure", str)
    return await checkpoint(
        run.tools,
        await _workspace(run, tree),
        f"fix the deploy of Story {run.context.bead}: {cause[:160]}",
    )


async def _commit(run: StepRun) -> Completion:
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
        commit: str = await _committed(run, tree)
    except HookAutoFixedError:
        commit = await _committed(run, tree)
    except HookUnrunnableError:
        await build_hooks.run_repair(run, hooks=True, tree=tree)
        commit = await _committed(run, tree)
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


async def _executed(context: RunContext, args: dict[str, JsonValue], registry: Registry) -> JournalRunner:
    """Run the fix, and hand a failed measurement or commit back to the fixer once within this dispatch.

    Returns:
        The runner after every child step succeeded.

    Raises:
        StepError: The fix failed outside the measurement and the commit; or both attempts failed, as the
            second attempt's failure when its hook findings shrank, else as ``fix-stalled`` with both.

    """
    try:
        return await execute(context, args, "deploy:fix", registry)
    except StepError as first:
        if _failed_at(args) not in RETRIED or not _attempt_again(args):
            raise
        try:
            return await execute(context, args, "deploy:fix", registry)
        except StepError as second:
            if _shrank(first, second):
                raise
            raise StepError(STALLED, OTHER_CAUSE, (str(first), str(second))) from second


async def run(context: RunContext) -> dict[str, JsonValue]:
    """Run the existing deploy-fix child plan through the Python journal runner.

    Returns:
        The driver's fix result, preserving its resolution, cause, changes, tests, commit and owner fields.

    """
    args = arguments(context, "StoryDeployFixArgs")
    _attempt_again(args)
    registry = Registry()
    registry.script_step(AUTHOR)(_author)
    registry.script_step(CDK)(_cdk)
    registry.script_step(VERIFY)(_verify)
    registry.script_step(COMMIT)(_commit)
    attach(registry, PLUGIN)
    runner = await _executed(context, args, registry)
    results = recorded(
        runner,
        ("fixResolution", "fixCause", "fixChangedFiles", "fixTestsPassed", "fixCommit", "fixOwner"),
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
    )
