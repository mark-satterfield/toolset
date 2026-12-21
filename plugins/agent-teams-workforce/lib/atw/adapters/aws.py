"""``AwsCli``: the :class:`atw.ports.Aws` adapter over the AWS CLI.

It reads stacks, SSM parameters and exports, and makes the deletions a deploy's stack recovery
needs: a stack, a resource no stack owns (``ORPHAN_KINDS``), and a stack's current resource whose
replacement CloudFormation cannot create while it stands (``RELEASE_KINDS``).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.command import CommandResult, run_command
from atw.ports import ChangeSetRejection, StackEvent, StackState

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

AWS: Final = "aws"
STACK_MISSING: Final[re.Pattern[str]] = re.compile(r"does not exist", re.IGNORECASE)
NOT_FOUND: Final[re.Pattern[str]] = re.compile(r"ResourceNotFoundException|ParameterNotFound|NonExistentQueue")
SSM_BATCH: Final = 10
DELETE_SECONDS: Final = 3600.0
POLL_SECONDS: Final = 10.0
SQS_NAME_REUSE_SECONDS: Final = 60.0
"""Amazon SQS refuses a queue of a deleted queue's name for 60 seconds after the deletion."""
CHANGE_SET_FAILED: Final = "FAILED"
VALIDATION_ERROR: Final = "VALIDATION_ERROR"
RESOLVER_ASSOCIATION: Final = "AWS::Route53Resolver::ResolverQueryLoggingConfigAssociation"

SQS_QUEUE: Final = "AWS::SQS::Queue"
ORPHAN_DELETES: Final[dict[str, tuple[str, ...]]] = {
    SQS_QUEUE: ("sqs", "delete-queue", "--queue-url"),
    "AWS::DynamoDB::Table": ("dynamodb", "delete-table", "--table-name"),
    "AWS::Logs::LogGroup": ("logs", "delete-log-group", "--log-group-name"),
    "AWS::SSM::Parameter": ("ssm", "delete-parameter", "--name"),
    "AWS::Lambda::Function": ("lambda", "delete-function", "--function-name"),
}
"""How each resource type :meth:`AwsCli.delete_orphan` deletes is deleted, by its physical id."""
ORPHAN_SETTLES: Final[dict[str, tuple[str, ...]]] = {
    "AWS::DynamoDB::Table": ("dynamodb", "wait", "table-not-exists", "--table-name"),
}
"""The waiter that holds a deletion until AWS has finished it, where the deletion returns earlier."""


class AwsError(RuntimeError):
    """An AWS CLI call failed."""


def _first_stack(document: object) -> dict[str, object]:
    """Read the one stack ``describe-stacks`` returned.

    Returns:
        Its record; empty when there is none.

    """
    stacks: object = document.get("Stacks", []) if isinstance(document, dict) else []
    first: object = stacks[0] if isinstance(stacks, list) and stacks else {}
    return {str(key): value for key, value in first.items()} if isinstance(first, dict) else {}


def _rows(document: object, key: str) -> list[dict[str, object]]:
    """Read the list of objects a response holds under a key.

    Returns:
        Its objects; empty when the response holds none.

    """
    rows: object = document.get(key, []) if isinstance(document, dict) else []
    return [
        {str(name): value for name, value in row.items()}
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
    ]


def _event(row: Mapping[str, object]) -> StackEvent:
    """Read one ``describe-stack-events`` row.

    Returns:
        The event.

    """
    return StackEvent(
        logical_id=str(row.get("LogicalResourceId") or ""),
        resource_type=str(row.get("ResourceType") or ""),
        status=str(row.get("ResourceStatus") or ""),
        reason=str(row.get("ResourceStatusReason") or ""),
    )


async def _aws(  # ruff: ignore[too-many-parameters] - every keyword is one documented control of the call
    executable: str,
    arguments: Sequence[str],
    *,
    profile: str,
    missing: re.Pattern[str] | None = None,
    region: str | None = None,
    time_limit: float | None = None,
) -> object | None:
    """Run one AWS CLI call and parse its JSON answer.

    Args:
        executable: The AWS CLI.
        arguments: The service, the operation and its arguments.
        profile: The AWS profile, placed after the operation.
        missing: What the CLI's error says when the thing asked for does not exist; None when that is a failure.
        region: The region; the profile's own when None.
        time_limit: Seconds before the call is killed; ``ATW_GIT_TIMEOUT`` when None.

    Returns:
        The parsed answer; empty for a call that prints nothing; None when ``missing`` matched the error.

    Raises:
        AwsError: The call failed.

    """
    argv: list[str] = [executable, *arguments, "--profile", profile, *(["--region", region] if region else [])]
    argv += ["--output", "json"]
    result: CommandResult = await run_command(
        argv,
        time_limit=time_limit or env.seconds(env.Var.GIT_TIMEOUT),
        ok_codes=frozenset({0, 254, 255}) if missing is not None else frozenset({0}),
    )
    if missing is not None and result.returncode != 0 and missing.search(result.stderr):
        return None
    if result.returncode != 0:
        message: str = f"{' '.join(argv)} exited {result.returncode}: {result.stderr.strip()}"
        raise AwsError(message)
    parsed: object = json.loads(result.stdout or "{}")
    return parsed


@dataclass(frozen=True)
class AwsCli:
    """Read stacks, SSM parameters and exports; delete what a deploy's stack recovery clears."""

    executable: str = AWS

    async def stack_tags(self, stack: str, *, profile: str, region: str | None = None) -> Mapping[str, str] | None:
        """Read a stack's tags.

        Returns:
            Tag key to value, or None when the stack does not exist.

        """
        arguments: list[str] = ["cloudformation", "describe-stacks", "--stack-name", stack]
        document: object | None = await _aws(
            self.executable,
            arguments,
            profile=profile,
            missing=STACK_MISSING,
            region=region,
        )
        if not isinstance(document, dict):
            return None
        tags: object = _first_stack(document).get("Tags", [])
        return {
            str(tag["Key"]): str(tag["Value"])
            for tag in (tags if isinstance(tags, list) else [])
            if isinstance(tag, dict) and "Key" in tag and "Value" in tag
        }

    async def ssm_parameters_exist(
        self,
        names: Sequence[str],
        *,
        profile: str,
        region: str | None = None,
    ) -> Mapping[str, bool]:
        """Check which SSM parameters exist, ten names per call.

        Returns:
            Name to whether it exists.

        """
        found: set[str] = set()
        for start in range(0, len(names), SSM_BATCH):
            batch: Sequence[str] = names[start : start + SSM_BATCH]
            arguments: list[str] = ["ssm", "get-parameters", "--names", *batch]
            document: object | None = await _aws(self.executable, arguments, profile=profile, region=region)
            found |= {str(item["Name"]) for item in _rows(document, "Parameters") if "Name" in item}
        return {name: name in found for name in names}

    async def stack_state(self, stack: str, *, profile: str, region: str | None = None) -> StackState | None:
        """Read a stack's status and the reason CloudFormation gives for it.

        Returns:
            The state, or None when the stack does not exist.

        """
        arguments: list[str] = ["cloudformation", "describe-stacks", "--stack-name", stack]
        document: object | None = await _aws(
            self.executable,
            arguments,
            profile=profile,
            missing=STACK_MISSING,
            region=region,
        )
        if not isinstance(document, dict):
            return None
        first: dict[str, object] = _first_stack(document)
        return StackState(
            status=str(first.get("StackStatus") or "UNKNOWN"),
            reason=str(first.get("StackStatusReason") or ""),
        )

    async def stack_events(self, stack: str, *, profile: str, region: str | None = None) -> list[StackEvent]:
        """Read every event of a stack; the AWS CLI reads every page.

        Returns:
            The events, newest first; empty when the stack does not exist.

        """
        arguments: list[str] = ["cloudformation", "describe-stack-events", "--stack-name", stack]
        document: object | None = await _aws(
            self.executable,
            arguments,
            profile=profile,
            missing=STACK_MISSING,
            region=region,
        )
        return [_event(row) for row in _rows(document, "StackEvents")]

    async def account(self, *, profile: str) -> str:
        """Read the account the profile reaches.

        Returns:
            The account id.

        Raises:
            AwsError: The call failed or named no account.

        """
        document: object | None = await _aws(self.executable, ["sts", "get-caller-identity"], profile=profile)
        account: str = str(document.get("Account") or "") if isinstance(document, dict) else ""
        if not account:
            message: str = f"`aws sts get-caller-identity --profile {profile}` named no account"
            raise AwsError(message)
        return account

    async def exports(self, *, profile: str, region: str | None = None) -> frozenset[str]:
        """Read the names of the region's CloudFormation exports; the AWS CLI reads every page.

        Returns:
            The export names.

        """
        document: object | None = await _aws(
            self.executable,
            ["cloudformation", "list-exports"],
            profile=profile,
            region=region,
        )
        return frozenset(str(row["Name"]) for row in _rows(document, "Exports") if "Name" in row)

    async def stack_owner(self, physical_id: str, *, profile: str, region: str | None = None) -> str | None:
        """Name the stack that owns a physical resource.

        Returns:
            The owning stack's name; None when no stack owns it.

        """
        arguments: list[str] = ["cloudformation", "describe-stack-resources", "--physical-resource-id", physical_id]
        document: object | None = await _aws(
            self.executable,
            arguments,
            profile=profile,
            missing=STACK_MISSING,
            region=region,
        )
        return next(
            (str(row["StackName"]) for row in _rows(document, "StackResources") if row.get("StackName")),
            None,
        )

    async def stack_resource(self, stack: str, logical_id: str, *, profile: str, region: str | None = None) -> str:
        """Read the physical id of a stack's resource.

        Returns:
            The physical id.

        Raises:
            AwsError: The call failed or named no physical id.

        """
        arguments: list[str] = [
            "cloudformation",
            "describe-stack-resource",
            *("--stack-name", stack),
            *("--logical-resource-id", logical_id),
        ]
        document: object | None = await _aws(self.executable, arguments, profile=profile, region=region)
        detail: object = document.get("StackResourceDetail") if isinstance(document, dict) else None
        physical: str = str(detail.get("PhysicalResourceId") or "") if isinstance(detail, dict) else ""
        if not physical:
            message: str = f"{stack}/{logical_id} names no physical resource"
            raise AwsError(message)
        return physical

    async def change_set_rejections(
        self,
        stack: str,
        *,
        profile: str,
        region: str | None = None,
    ) -> list[ChangeSetRejection]:
        """Read what early validation refused on the stack's newest failed change set.

        CloudFormation deletes every change set of a stack once one executes, so a failed change set
        still listed is the last attempt to change the stack. Early validation fails it before any
        resource is touched, so only its operation events show why.

        Returns:
            One rejection per validation error; empty when the stack or a failed change set does not exist.

        """
        listed: object | None = await _aws(
            self.executable,
            ["cloudformation", "list-change-sets", "--stack-name", stack],
            profile=profile,
            missing=STACK_MISSING,
            region=region,
        )
        failed: list[dict[str, object]] = [
            row for row in _rows(listed, "Summaries") if row.get("Status") == CHANGE_SET_FAILED
        ]
        newest: dict[str, object] | None = max(failed, key=lambda row: str(row.get("CreationTime") or ""), default=None)
        change_set: str = str(newest.get("ChangeSetId") or "") if newest is not None else ""
        if not change_set:
            return []
        arguments: list[str] = [
            "cloudformation",
            "describe-events",
            *("--change-set-name", change_set),
            *("--filters", "FailedEvents=true"),
        ]
        events: object | None = await _aws(self.executable, arguments, profile=profile, region=region)
        return [
            ChangeSetRejection(
                logical_id=str(row.get("LogicalResourceId") or ""),
                resource_type=str(row.get("ResourceType") or ""),
                reason=str(row.get("ValidationStatusReason") or ""),
            )
            for row in _rows(events, "OperationEvents")
            if row.get("EventType") == VALIDATION_ERROR
        ]

    async def delete_stack(self, stack: str, *, profile: str, region: str | None = None) -> None:
        """Delete a stack and wait until CloudFormation finished deleting it."""
        await _aws(
            self.executable,
            ["cloudformation", "delete-stack", "--stack-name", stack],
            profile=profile,
            region=region,
        )
        await _aws(
            self.executable,
            ["cloudformation", "wait", "stack-delete-complete", "--stack-name", stack],
            profile=profile,
            region=region,
            time_limit=DELETE_SECONDS,
        )

    async def orphan_id(self, resource_type: str, name: str, *, profile: str, region: str | None = None) -> str | None:
        """Find the physical id of a resource by its type and name.

        Returns:
            The queue URL of an SQS queue, else the name; None when no queue of the name exists.

        """
        if resource_type != SQS_QUEUE:
            return name
        document: object | None = await _aws(
            self.executable,
            ["sqs", "get-queue-url", "--queue-name", name],
            profile=profile,
            missing=NOT_FOUND,
            region=region,
        )
        url: str = str(document.get("QueueUrl") or "") if isinstance(document, dict) else ""
        return url or None

    async def delete_orphan(
        self,
        resource_type: str,
        physical_id: str,
        *,
        profile: str,
        region: str | None = None,
    ) -> None:
        """Delete a resource no stack owns, and wait until its name can be used again.

        A resource that no longer exists counts as deleted.

        Raises:
            AwsError: The type is not one of ``ORPHAN_DELETES``, or AWS refused the deletion.

        """
        command: tuple[str, ...] | None = ORPHAN_DELETES.get(resource_type)
        if command is None:
            message: str = f"no deletion of a {resource_type} is known"
            raise AwsError(message)
        await _aws(self.executable, [*command, physical_id], profile=profile, missing=NOT_FOUND, region=region)
        settle: tuple[str, ...] | None = ORPHAN_SETTLES.get(resource_type)
        if settle is not None:
            await _aws(
                self.executable,
                [*settle, physical_id],
                profile=profile,
                region=region,
                time_limit=DELETE_SECONDS,
            )
        if resource_type == SQS_QUEUE:
            await asyncio.sleep(SQS_NAME_REUSE_SECONDS)

    async def _association(self, association: str, *, profile: str, region: str | None) -> dict[str, object] | None:
        """Read a Route 53 Resolver query logging association.

        Returns:
            The association; None when it does not exist.

        """
        arguments: list[str] = [
            "route53resolver",
            "get-resolver-query-log-config-association",
            *("--resolver-query-log-config-association-id", association),
        ]
        document: object | None = await _aws(
            self.executable,
            arguments,
            profile=profile,
            missing=NOT_FOUND,
            region=region,
        )
        found: object = document.get("ResolverQueryLogConfigAssociation") if isinstance(document, dict) else None
        return {str(key): value for key, value in found.items()} if isinstance(found, dict) else None

    async def release(self, resource_type: str, physical_id: str, *, profile: str, region: str | None = None) -> None:
        """Release a stack's current resource so CloudFormation can create its replacement, and wait until it is gone.

        Raises:
            AwsError: The type is not one this adapter releases, AWS refused, or the resource is still
                there after ``DELETE_SECONDS``.

        """
        if resource_type != RESOLVER_ASSOCIATION:
            message: str = f"no release of a {resource_type} is known"
            raise AwsError(message)
        found: dict[str, object] | None = await self._association(physical_id, profile=profile, region=region)
        if found is not None:
            arguments: list[str] = [
                "route53resolver",
                "disassociate-resolver-query-log-config",
                *("--resolver-query-log-config-id", str(found.get("ResolverQueryLogConfigId") or "")),
                *("--resource-id", str(found.get("ResourceId") or "")),
            ]
            await _aws(self.executable, arguments, profile=profile, region=region)
        deadline: float = time.monotonic() + DELETE_SECONDS
        while await self._association(physical_id, profile=profile, region=region) is not None:
            if time.monotonic() > deadline:
                late: str = f"{physical_id} was still there {DELETE_SECONDS:.0f}s after its release"
                raise AwsError(late)
            await asyncio.sleep(POLL_SECONDS)
