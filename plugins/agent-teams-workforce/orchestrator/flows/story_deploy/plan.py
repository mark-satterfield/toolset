"""The deploy plan's step kinds and artifacts, failure signatures, fix rounds and their limits; pure.

A failed synth, deploy, verification or deployment test is identified by its signature
(:func:`failure_signature`). Each failure that the Story's own code can fix starts a fix round, a
container step ``deploy:fix-<n>`` that holds the ``deploy:fix`` step and, once the fix is
committed, its pull request and the wait for its merge; the synth that starts the deploy again
follows the round. An attempt runs at most ``MAX_FIXES_PER_ATTEMPT`` fixes, and at most
``SAME_FAILURE_FIXES`` of one signature (:func:`exhausted`); past either, the attempt fails and the
next attempt has the whole allowance again.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from orchestrator.core import pipeline_steps
from orchestrator.core.journal_steps import NewStep
from orchestrator.core.plan_contract import PIPELINE_DEPLOY, StepPlan

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from orchestrator.core.io import JsonValue

KIND_MECHANISM: Final = "deploy:mechanism"
KIND_WORKSPACE: Final = "deploy:workspace"
KIND_SYNTH: Final = "deploy:synth"
KIND_SSM_CHECK: Final = "deploy:ssm-check"
KIND_DEPLOY: Final = "deploy:deploy"
KIND_VERIFY: Final = "deploy:verify"
KIND_FIX: Final = "deploy:fix"
KIND_FIX_PULL_REQUEST: Final = "deploy:fix-pull-request"
KIND_FIX_MERGE_WAIT: Final = "deploy:fix-merge-wait"
KIND_BUILT_VERSION: Final = "deploy:built-version"
KIND_MARK_VERIFIED: Final = "deploy:mark-verified"
KIND_CLOSE: Final = "deploy:close"
FIX_ROUND_PREFIX: Final = "deploy:fix-"
"""The description of a fix round's container, followed by the round's number: its step key ends in it."""

ARTIFACT_MECHANISM: Final = "mechanism"
ARTIFACT_WORKTREE: Final = "worktree"
ARTIFACT_FAILURE: Final = "deployFailure"
ARTIFACT_FAILED_HEAD: Final = "failedHead"
ARTIFACT_ASSEMBLY: Final = "assembly"
ARTIFACT_COMMAND_READS: Final = "commandReads"
ARTIFACT_SSM_PARAMETERS: Final = "ssmParameters"
ARTIFACT_DEPLOY_OUTPUT: Final = "deployOutput"
ARTIFACT_STACKS: Final = "stacks"
ARTIFACT_FIX: Final = "fix"
ARTIFACT_FIX_WORKTREE: Final = "fixWorktree"
ARTIFACT_FIX_BRANCH: Final = "fixBranch"
ARTIFACT_FIX_PULL_REQUEST: Final = "fixPullRequest"
ARTIFACT_FIX_MERGE_COMMIT: Final = "fixMergeCommit"
ARTIFACT_FIX_CLOSED: Final = "fixPullRequestClosed"
ARTIFACT_BUILT: Final = "built"
ARTIFACT_MATRIX_VERIFIED: Final = "matrixVerified"
ARTIFACT_CLOSED: Final = "closed"
ARTIFACT_CLEARED: Final = "clearedOrphans"
"""The names of the orphans and released resources the Story's deploy cleared, each cleared once only."""
PARAM_FAILURE: Final = "failure"
DEPLOY_EXIT_CODE: Final = "exitCode"
DEPLOY_TAIL: Final = "tail"
DEPLOYED_COMMIT: Final = "deployedCommit"

STEP_SYNTH: Final = "synth"
STEP_DEPLOY: Final = "deploy"
STEP_VERIFY: Final = "verify"
STEP_DEPLOYED_TESTS: Final = "deployed-tests"
"""The failure steps of the ``DeployFailure`` contract (``story-deploy-args.schema.json``)."""

INTEGRATION_BRANCH: Final = "develop"
WORKTREES_DIRNAME: Final = ".worktrees"
DEPLOY_CHECKOUT_PREFIX: Final = "deploy-"
FIX_BRANCH_PREFIX: Final = "deploy-fix"
HEAD_SHOWN: Final = 12
MAX_FIXES_PER_ATTEMPT: Final = 6
SAME_FAILURE_FIXES: Final = 2
EARLIER_FIXES_HELD: Final = 10
"""How many of the newest earlier fixes a fixer is told about."""
FIX_SIGNATURE: Final = "signature"
FIX_CAUSE: Final = "cause"
FIX_DELETED_STACKS: Final = "deletedStacks"
FIX_DELETED_ORPHANS: Final = "deletedOrphans"

_VARYING: Final = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ][\d:.]+Z?|\b[0-9a-f]{7,64}\b|\b(?:si|atw|session|run|da|ex|wf)[-_][\w.-]*\d[\w.-]*|\d+",
)
"""What differs between two reports of the same failure: times, commit and run identifiers, counts."""
_EXCEPTION_LINE: Final = re.compile(r"^[\w.]*(?:Error|Exception)\b")


@dataclass(frozen=True)
class Mechanism:
    """Whether the Story's repository deploys to AWS, and with which commands when it has no root CDK app."""

    deploys: bool
    reason: str
    commands: tuple[str, ...] = ()

    @classmethod
    def of(cls, value: JsonValue) -> Mechanism | None:
        """Read the ``mechanism`` artifact.

        Returns:
            The mechanism; None when the value is not one.

        """
        if not isinstance(value, dict):
            return None
        commands: JsonValue = value.get("commands")
        return cls(
            deploys=value.get("deploys") is True,
            reason=str(value.get("reason") or ""),
            commands=tuple(item for item in commands if isinstance(item, str)) if isinstance(commands, list) else (),
        )


@dataclass(frozen=True)
class FixBranch:
    """The branch and worktree of one deploy fix: ``deploy-fix/<repository>-<develop head>-<n>``.

    The fix is made on such a branch, cut from the develop commit the deploy failed from, in a
    worktree of its own, and lands through a pull request of its own into develop.
    """

    repo: Path
    head: str
    number: int

    @property
    def name(self) -> str:
        """Name the fix after its repository, the develop head it starts from, and its number."""
        return f"{self.repo.name}-{self.head[:HEAD_SHOWN]}-{self.number}"

    @property
    def branch(self) -> str:
        """Name the branch that holds the fix."""
        return f"{FIX_BRANCH_PREFIX}/{self.name}"

    @property
    def tree(self) -> Path:
        """Name the worktree that holds the fix."""
        return self.repo / WORKTREES_DIRNAME / f"{FIX_BRANCH_PREFIX}-{self.name}"

    @classmethod
    def recorded(cls, repo: Path, branch: str) -> FixBranch | None:
        """Read the fix a recorded branch name names.

        Returns:
            The fix; None when the branch is not a deploy fix branch of the repository.

        """
        name: str = branch.removeprefix(f"{FIX_BRANCH_PREFIX}/").removeprefix(f"{repo.name}-")
        head, _, number = name.rpartition("-")
        if not head or not number.isdigit():
            return None
        fix: FixBranch = cls(repo, head, int(number))
        return fix if fix.branch == branch else None


def step(kind: str, params: Mapping[str, JsonValue] | None = None) -> NewStep:
    """Build one deploy step from its definition in ``pipeline-steps.json``.

    Returns:
        The step with its parameters.

    """
    return NewStep(pipeline_steps.step_plan(PIPELINE_DEPLOY, kind), dict(params) if params else None)


def fix_round(number: int, failure: Mapping[str, JsonValue]) -> NewStep:
    """Build fix round ``number``: the container ``deploy:fix-<number>`` holding its ``deploy:fix`` step.

    Returns:
        The container with its first child.

    """
    container: StepPlan = {
        "description": f"{FIX_ROUND_PREFIX}{number}",
        "purpose": "Fix the failed deploy, land the fix on develop through its own pull request, then deploy again",
    }
    return NewStep(container, children=(step(KIND_FIX, {PARAM_FAILURE: dict(failure)}),))


def first_error(output: str) -> str:
    """Name the first error line of a failed step's output.

    Returns:
        The first line that names an error or exception, else the first line that is not blank.

    """
    lines: list[str] = [line.strip() for line in output.splitlines() if line.strip()]
    named: str | None = next(
        (line for line in lines if "error" in line.lower() or _EXCEPTION_LINE.match(line)),
        None,
    )
    return named or (lines[0] if lines else "no output")


def failure_signature(failure: Mapping[str, JsonValue]) -> str:
    """Identify a recorded ``deployFailure`` without what varies between reports of it.

    Returns:
        The failure step, then the sorted ``logicalId: reason`` pairs of its failed resources, else its
        first error; times, identifiers and counts are removed from the reasons and the error.

    """
    rows: JsonValue = failure.get("resourceFailures")
    pairs: list[str] = sorted({
        f"{row.get('logicalId')}: {_steady(str(row.get('reason')))}"
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
    })
    output: JsonValue = failure.get("output")
    stated: str = "; ".join(pairs) or _steady(first_error(output if isinstance(output, str) else ""))
    return f"{failure.get('step')}|{stated}"


def _steady(text: str) -> str:
    """Remove what varies between two reports of the same failure.

    Returns:
        The text with times, identifiers and counts as ``<value>`` and its spacing made single.

    """
    return " ".join(_VARYING.sub("<value>", text).split())


def _changed(fix: Mapping[str, JsonValue]) -> list[str]:
    changed: JsonValue = fix.get("changedFiles") or fix.get(FIX_DELETED_STACKS)
    return [str(item) for item in changed] if isinstance(changed, list) else []


def identical(fix: Mapping[str, JsonValue]) -> str:
    """Tell the next fixer that a fix of this attempt targeted this same failure and its cause was wrong.

    Returns:
        One line for ``earlierFixes``.

    """
    files: str = ", ".join(_changed(fix)) or "no file"
    return (
        f'the fix whose cause was "{fix.get("cause")}" changed {files} for this same failure and it failed '
        "identically; its cause was wrong"
    )


def earlier_fixes(fixes: Sequence[Mapping[str, JsonValue]]) -> list[str]:
    """Describe what the Story's earlier fixes did, newest last.

    Returns:
        One line per fix (its cause, and the files it changed), each once, at most ``EARLIER_FIXES_HELD``.

    """
    lines: list[str] = []
    for fix in fixes:
        changed: list[str] = _changed(fix)
        line: str = f"{fix.get('cause')}" + (f" (changed: {', '.join(changed)})" if changed else "")
        if line not in lines:
            lines.append(line)
    return lines[-EARLIER_FIXES_HELD:]


def exhausted(signature: str, attempt_fixes: Sequence[Mapping[str, JsonValue]]) -> str | None:
    """Tell whether this attempt may not run another fix for a failure.

    Args:
        signature: The failure's signature.
        attempt_fixes: The ``fix`` records of the fixes this attempt completed, oldest first.

    Returns:
        Why no fix runs; None when the fix runs.

    """
    same: int = sum(fix.get(FIX_SIGNATURE) == signature for fix in attempt_fixes)
    if same >= SAME_FAILURE_FIXES:
        return f"{same} fixes of this attempt targeted this same failure and it failed identically after each"
    if len(attempt_fixes) >= MAX_FIXES_PER_ATTEMPT:
        return f"this attempt ran its {len(attempt_fixes)} fixes on a chain of distinct failures"
    return None
