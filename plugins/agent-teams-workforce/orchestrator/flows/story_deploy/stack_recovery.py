"""Recover the AWS dev stacks of a deploy that CloudFormation must clear before it can deploy them again.

A stack in one of ``DELETE_BEFORE_RECREATE`` cannot be updated; it is deleted and the deploy creates
it again. A resource of such a stack that failed because a resource of the same physical name
already exists is cleared first, when the name is the literal name the stack's own template gives it
and no CloudFormation stack owns the existing resource. The same holds for a name conflict
CloudFormation's early validation reported on the stack's failed change set, which leaves the stack's
status and events as they were; such a stack is not deleted. A stack whose update rolled back because
CloudFormation could not create a resource's replacement while the current one stands has that
current resource released (``RELEASE_REFUSALS``). Every deletion happens only after the deploy's
profile is shown to reach the account of the ``dev`` AWS profile. Nothing here runs an agent; every
AWS call goes through the ``Aws`` port.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from atw.adapters.aws import AwsError  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from atw.ports import Aws, ChangeSetRejection, StackEvent, StackState

    from orchestrator.flows.story_deploy.ssm_check import Stack

DEV_PROFILE: Final = "dev"
"""The AWS profile whose account is AWS dev; recovery deletes nothing in any other account."""

DELETE_BEFORE_RECREATE: Final[frozenset[str]] = frozenset({
    "ROLLBACK_COMPLETE",
    "ROLLBACK_FAILED",
    "CREATE_FAILED",
    "DELETE_FAILED",
})
"""The stack statuses from which CloudFormation creates the stack again only after it is deleted."""
ROLLED_BACK: Final = "UPDATE_ROLLBACK_COMPLETE"
"""The status of a stack whose last update failed and rolled back; it is updated again, not deleted."""
UPDATE_STARTED: Final = "UPDATE_IN_PROGRESS"
FAILED_SUFFIX: Final = "_FAILED"
ALREADY_EXISTS: Final = re.compile(r"already exists", re.IGNORECASE)

NAME_PROPERTIES: Final[dict[str, str]] = {
    "AWS::SQS::Queue": "QueueName",
    "AWS::DynamoDB::Table": "TableName",
    "AWS::Logs::LogGroup": "LogGroupName",
    "AWS::SSM::Parameter": "Name",
    "AWS::Lambda::Function": "FunctionName",
}
"""The resource types whose orphans recovery clears, each with the template property that names it."""
RELEASE_REFUSALS: Final[dict[str, re.Pattern[str]]] = {
    # Route 53 Resolver delivers a VPC's query logs to one destination type once, so a replaced association
    # is refused while the stack's current one stands; CloudFormation deletes the current one only after.
    "AWS::Route53Resolver::ResolverQueryLoggingConfigAssociation": re.compile(r"HandlerErrorCode: InvalidRequest"),
}
"""The resource types whose current resource recovery releases, each with the failure its replacement met."""

UNTYPED: Final = "untyped"
"""A blocking resource of a type recovery does not clear: ``NAME_PROPERTIES`` has no entry for it."""
UNNAMED: Final = "unnamed"
"""A blocking resource the stack's template gives no literal name, so nothing shows it is the stack's own."""
OWNED: Final = "owned"
"""A blocking resource another stack owns: the two stacks name the same resource."""
AGAIN: Final = "again"
"""An orphan this Story's deploy cleared once blocks it again, so each failed deploy leaves it behind."""
PIPELINE_GAPS: Final[frozenset[str]] = frozenset({UNTYPED, UNNAMED})
"""The refusals only a change to this recovery resolves; the others are the repository's design."""


class RecoveryError(RuntimeError):
    """A template could not be read, the deploy reaches another account, or AWS refused a recovery call."""


@dataclass(frozen=True, slots=True)
class Blocker:
    """A resource of a stack that failed because a resource of its physical name already exists."""

    stack: Stack
    logical_id: str
    resource_type: str
    name: str | None
    """The literal name the stack's template gives it; None when it gives none or the type is not cleared."""


@dataclass(frozen=True, slots=True)
class Held:
    """A resource of a rolled-back stack whose replacement its current resource kept from being created."""

    stack: Stack
    logical_id: str
    resource_type: str

    @property
    def name(self) -> str:
        """Name it by its stack and logical id, the way the cleared names record it."""
        return f"{self.stack.name}/{self.logical_id}"


@dataclass(frozen=True, slots=True)
class Refusal:
    """A blocked resource recovery left as it was, and why."""

    kind: str
    """``UNTYPED``, ``UNNAMED``, ``OWNED`` or ``AGAIN``."""
    stack: str
    logical_id: str
    resource_type: str
    name: str | None
    owner: str | None = None
    """For ``OWNED``, the stack that owns the existing resource."""

    def text(self) -> str:
        """State the refusal in one clause.

        Returns:
            The clause, naming the resource, its stack and why it is left.

        """
        where: str = f"{self.resource_type} {self.logical_id} of {self.stack}"
        reasons: dict[str, str] = {
            UNTYPED: f"{where} is blocked by an existing resource of a type recovery does not clear",
            UNNAMED: f"{where} is blocked by an existing resource, and its template gives it no literal name",
            OWNED: f"{where}: the existing {self.name} belongs to the stack {self.owner}; it is never deleted",
            AGAIN: f"{where}: {self.name} blocks the deploy again, cleared once",
        }
        return reasons[self.kind]

    def design_problem(self, repository: str) -> str:
        """State what the repository must change so recovery is never needed for this resource.

        Returns:
            The statement, for ``OWNED`` and ``AGAIN``.

        """
        where: str = f"{self.resource_type} {self.name} ({self.logical_id} of the stack {self.stack})"
        if self.kind == OWNED:
            return (
                f"{repository} names {where}, which already exists in AWS dev and belongs to the stack {self.owner}; "
                f"two stacks cannot hold one name. Give the resource in {repository} its own name, or take it from "
                f"{self.owner} by the cross-stack mechanism"
            )
        return (
            f"{repository} gives {where} a literal name with a removal policy that keeps it, so a failed deploy "
            "leaves it behind and blocks the next one, even after it was cleared once. Give it a removal policy "
            "that deletes it with its stack, or no literal name"
        )


@dataclass(slots=True)
class Outcome:
    """What one recovery did, and what it refused to do."""

    deleted_stacks: list[str] = field(default_factory=list)
    deleted_resources: list[str] = field(default_factory=list)
    refused: list[Refusal] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """Whether AWS dev now differs from what the failed deploy met."""
        return bool(self.deleted_stacks or self.deleted_resources)


@dataclass(frozen=True, slots=True)
class Recovery:
    """The AWS port and the profile every recovery call runs under."""

    aws: Aws
    profile: str


def _template_resources(stack: Stack) -> dict[str, object]:
    """Read the resources of a stack's synthesized template.

    Returns:
        Logical id to resource.

    Raises:
        RecoveryError: The template cannot be read.

    """
    try:
        template: object = json.loads(stack.template.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        message: str = f"the template {stack.template} of {stack.name} could not be read: {error}"
        raise RecoveryError(message) from error
    resources: object = template.get("Resources") if isinstance(template, dict) else None
    return {str(key): value for key, value in resources.items()} if isinstance(resources, dict) else {}


def literal_name(resources: dict[str, object], logical_id: str, resource_type: str) -> str | None:
    """Read the literal name a template gives a resource of a type recovery clears.

    Returns:
        The name; None when the type is not cleared or the template gives no literal name.

    """
    name_property: str | None = NAME_PROPERTIES.get(resource_type)
    resource: object = resources.get(logical_id)
    properties: object = resource.get("Properties") if isinstance(resource, dict) else None
    name: object = properties.get(name_property) if isinstance(properties, dict) and name_property else None
    return name if isinstance(name, str) and name else None


async def _events(recovery: Recovery, stack: Stack) -> list[StackEvent]:
    """Read every event of a stack, newest first.

    Returns:
        The events.

    """
    return await recovery.aws.stack_events(stack.name, profile=recovery.profile, region=stack.region)


def _blocker(stack: Stack, resources: dict[str, object], logical_id: str, resource_type: str) -> Blocker:
    """Name a resource whose physical name is taken, with the literal name its template gives it.

    Returns:
        The blocker.

    """
    return Blocker(stack, logical_id, resource_type, literal_name(resources, logical_id, resource_type))


def _name_taken(stack: Stack, event: StackEvent) -> bool:
    """Tell whether a stack event is a resource that failed because its physical name is taken.

    Returns:
        True for such a resource of the stack, not the stack itself.

    """
    taken: bool = event.status.endswith(FAILED_SUFFIX) and bool(ALREADY_EXISTS.search(event.reason))
    return taken and bool(event.logical_id) and event.logical_id != stack.name


async def blockers(recovery: Recovery, stack: Stack) -> list[Blocker]:
    """Read the stack's events for resources that failed because their physical name is taken.

    Returns:
        One blocker per failed logical resource.

    """
    resources: dict[str, object] = _template_resources(stack)
    events: list[StackEvent] = await _events(recovery, stack)
    found: dict[str, Blocker] = {
        event.logical_id: _blocker(stack, resources, event.logical_id, event.resource_type)
        for event in reversed(events)
        if _name_taken(stack, event)
    }
    return list(found.values())


async def rejections(recovery: Recovery, stack: Stack) -> list[Blocker]:
    """Read the name conflicts early validation found on the stack's last failed change set.

    Returns:
        One blocker per conflicting logical resource.

    """
    rows: list[ChangeSetRejection] = await recovery.aws.change_set_rejections(
        stack.name,
        profile=recovery.profile,
        region=stack.region,
    )
    named: list[ChangeSetRejection] = [row for row in rows if row.logical_id and ALREADY_EXISTS.search(row.reason)]
    if not named:
        return []
    resources: dict[str, object] = _template_resources(stack)
    found: dict[str, Blocker] = {
        row.logical_id: _blocker(stack, resources, row.logical_id, row.resource_type) for row in reversed(named)
    }
    return list(found.values())


def _update_start(stack: Stack, event: StackEvent) -> bool:
    """Tell whether an event starts an update of the stack itself.

    Returns:
        True for the stack's own ``UPDATE_IN_PROGRESS`` event.

    """
    return event.logical_id == stack.name and event.status == UPDATE_STARTED


def _held_by_current(event: StackEvent) -> bool:
    """Tell whether a resource's replacement failed because its current resource still stands.

    Returns:
        True for a failed resource of a type in ``RELEASE_REFUSALS`` with that type's failure.

    """
    refused: re.Pattern[str] | None = RELEASE_REFUSALS.get(event.resource_type)
    return refused is not None and event.status.endswith(FAILED_SUFFIX) and bool(refused.search(event.reason))


async def holds(recovery: Recovery, stack: Stack) -> list[Held]:
    """Read a rolled-back stack's last update for replacements its current resources kept from being created.

    Returns:
        One hold per such failed logical resource of the last update.

    """
    events: list[StackEvent] = await _events(recovery, stack)
    last_update: list[StackEvent] = list(itertools.takewhile(lambda event: not _update_start(stack, event), events))
    found: dict[str, Held] = {
        event.logical_id: Held(stack, event.logical_id, event.resource_type)
        for event in reversed(last_update)
        if _held_by_current(event)
    }
    return list(found.values())


async def guard(recovery: Recovery) -> None:
    """Show that the deploy's profile reaches the account of the ``dev`` AWS profile.

    Raises:
        RecoveryError: It reaches another account.

    """
    dev: str = await recovery.aws.account(profile=DEV_PROFILE)
    used: str = await recovery.aws.account(profile=recovery.profile)
    if used != dev:
        message: str = (
            f"the deploy's profile {recovery.profile} reaches AWS account {used}, not the account {dev} of the "
            f"{DEV_PROFILE} profile; nothing is deleted outside AWS dev"
        )
        raise RecoveryError(message)


def _refusal(kind: str, blocker: Blocker, owner: str | None = None) -> Refusal:
    """Record why a blocker's resource is left as it is.

    Returns:
        The refusal.

    """
    return Refusal(kind, blocker.stack.name, blocker.logical_id, blocker.resource_type, blocker.name, owner)


async def _clear(recovery: Recovery, blocker: Blocker, outcome: Outcome) -> bool:
    """Delete a blocker's existing resource when it is an orphan of the stack's own literal name.

    Returns:
        True when the resource is deleted or gone; False when it is refused.

    """
    if blocker.resource_type not in NAME_PROPERTIES:
        outcome.refused.append(_refusal(UNTYPED, blocker))
        return False
    if blocker.name is None:
        outcome.refused.append(_refusal(UNNAMED, blocker))
        return False
    region: str | None = blocker.stack.region
    physical: str | None = await recovery.aws.orphan_id(
        blocker.resource_type,
        blocker.name,
        profile=recovery.profile,
        region=region,
    )
    if physical is None:
        return True
    owner: str | None = await recovery.aws.stack_owner(physical, profile=recovery.profile, region=region)
    if owner is not None:
        outcome.refused.append(_refusal(OWNED, blocker, owner))
        return False
    await recovery.aws.delete_orphan(blocker.resource_type, physical, profile=recovery.profile, region=region)
    outcome.deleted_resources.append(blocker.name)
    return True


async def _clear_all(recovery: Recovery, found: Sequence[Blocker], cleared: frozenset[str], outcome: Outcome) -> bool:
    """Clear each blocker's orphan, refusing one this Story's deploy cleared once already.

    Returns:
        True when no blocker was refused.

    """
    again: list[Blocker] = [blocker for blocker in found if blocker.name is not None and blocker.name in cleared]
    outcome.refused.extend(_refusal(AGAIN, blocker) for blocker in again)
    results: list[bool] = [await _clear(recovery, blocker, outcome) for blocker in found if blocker not in again]
    return not again and all(results)


async def _release(recovery: Recovery, held: Held, cleared: frozenset[str], outcome: Outcome) -> None:
    """Release the stack's own current resource that kept its replacement from being created."""
    if held.name in cleared:
        outcome.refused.append(Refusal(AGAIN, held.stack.name, held.logical_id, held.resource_type, held.name))
        return
    region: str | None = held.stack.region
    physical: str = await recovery.aws.stack_resource(
        held.stack.name,
        held.logical_id,
        profile=recovery.profile,
        region=region,
    )
    await recovery.aws.release(held.resource_type, physical, profile=recovery.profile, region=region)
    outcome.deleted_resources.append(held.name)


async def _status(recovery: Recovery, stack: Stack) -> str:
    """Read a stack's current status.

    Returns:
        The status; empty when the stack does not exist.

    """
    state: StackState | None = await recovery.aws.stack_state(stack.name, profile=recovery.profile, region=stack.region)
    return state.status if state is not None else ""


async def _act(recovery: Recovery, found: _Found, cleared: frozenset[str], outcome: Outcome) -> None:
    """Delete the stuck stacks after their orphans, release the held resources, clear the rejected names."""
    for stack, stuck_blockers in found.stuck:
        if await _clear_all(recovery, stuck_blockers, cleared, outcome):
            await recovery.aws.delete_stack(stack.name, profile=recovery.profile, region=stack.region)
            outcome.deleted_stacks.append(stack.name)
    for held in found.held:
        await _release(recovery, held, cleared, outcome)
    for rejected in found.rejected:
        await _clear_all(recovery, rejected, cleared, outcome)


@dataclass(frozen=True, slots=True)
class _Found:
    """What a recovery must act on."""

    stuck: list[tuple[Stack, list[Blocker]]]
    held: list[Held]
    rejected: list[list[Blocker]]

    @property
    def empty(self) -> bool:
        """Whether there is nothing to act on."""
        return not (self.stuck or self.held or self.rejected)


async def _find(recovery: Recovery, stacks: Sequence[Stack]) -> _Found:
    """Read which stacks are stuck, which rolled back on a held resource, and which had names rejected.

    Returns:
        What the recovery acts on.

    """
    statuses: dict[str, str] = {stack.name: await _status(recovery, stack) for stack in stacks}
    stuck: list[Stack] = [stack for stack in stacks if statuses[stack.name] in DELETE_BEFORE_RECREATE]
    rolled_back: list[Stack] = [stack for stack in stacks if statuses[stack.name] == ROLLED_BACK]
    rejected: list[list[Blocker]] = [
        named for stack in stacks if stack not in stuck and (named := await rejections(recovery, stack))
    ]
    return _Found(
        stuck=[(stack, await blockers(recovery, stack)) for stack in stuck],
        held=[held for stack in rolled_back for held in await holds(recovery, stack)],
        rejected=rejected,
    )


async def recover(aws: Aws, profile: str, stacks: Sequence[Stack], cleared: frozenset[str]) -> Outcome:
    """Clear every stack of the deploy that CloudFormation must clear before it deploys it again.

    Args:
        aws: The AWS port.
        profile: The deploy's AWS profile.
        stacks: The deploy's synthesized stacks.
        cleared: The orphan and released names this Story's deploy already cleared once; one that blocks
            again is refused.

    Returns:
        The stacks deleted, the resources deleted or released, and what was left as it was and why.

    Raises:
        RecoveryError: A template cannot be read, the profile reaches another account, or AWS refused a call.

    """
    recovery: Recovery = Recovery(aws, profile)
    outcome: Outcome = Outcome()
    try:
        found: _Found = await _find(recovery, stacks)
        if found.empty:
            return outcome
        await guard(recovery)
        await _act(recovery, found, cleared, outcome)
    except AwsError as error:
        message: str = f"the stacks could not be recovered: {error}"
        raise RecoveryError(message) from error
    return outcome
