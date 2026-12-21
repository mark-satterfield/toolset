"""Every Protocol for the outside world the SDLC process or a flow touches.

Flow and step code receives these in its step context and never runs a command itself; the real
adapters are in :mod:`atw.adapters`, each async over :func:`atw.command.run_command`, and the unit
tests use fakes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    import builtins
    from collections.abc import AsyncIterator, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from atw.beads.model import Bead, BeadChange, BeadSpec, Edge

type PullRequestState = Literal["open", "merged", "closed"]


class Beads(Protocol):
    """The beads database, through ``bd``. Calls are made freely: no lock, semaphore or pool."""

    async def ready(
        self,
        *,
        type: str,  # ruff: ignore[builtin-parameter-shadowing] - bd's own flag name
        parent: str | None = None,
        labels: Sequence[str] = (),
        exclude_labels: Sequence[str] = (),
    ) -> list[Bead]:
        """Return the ready beads (``bd ready``) matching the filters."""
        ...

    async def list(  # ruff: ignore[too-many-parameters] - one keyword per bd filter
        self,
        *,
        type: str | None = None,  # ruff: ignore[builtin-parameter-shadowing] - bd's own flag name
        status: str | None = None,
        parent: str | None = None,
        labels: Sequence[str] = (),
        exclude_labels: Sequence[str] = (),
        has_metadata_key: str | None = None,
        metadata_fields: Mapping[str, str] | None = None,
        ids: Sequence[str] = (),
        include_closed: bool = False,
        brief: bool = False,
    ) -> list[Bead]:
        """Return the beads (``bd list``) matching the filters; ``brief`` leaves out the free-form text."""
        ...

    async def sql(self, query: str) -> builtins.list[Mapping[str, object]]:
        """Return the rows of one read-only SQL query."""
        ...

    async def show(self, bead_id: str) -> Bead:
        """Return one bead."""
        ...

    async def create(self, spec: BeadSpec) -> Bead:
        """Create one bead and return it."""
        ...

    async def claim(self, bead_id: str, *, actor: str) -> bool:
        """Claim a bead atomically for the actor; False when another actor holds it."""
        ...

    async def update(self, bead_id: str, change: BeadChange, *, if_assignee: str | None = None) -> bool:
        """Apply a change; False when ``if_assignee`` no longer held and nothing was written."""
        ...

    async def comment(self, bead_id: str, text: str) -> None:
        """Add a comment."""
        ...

    async def add_edges(self, edges: Sequence[Edge]) -> None:
        """Add dependency edges in one call, with bd's cycle check."""
        ...

    async def remove_edges(self, edges: Sequence[Edge]) -> None:
        """Remove dependency edges in one transaction."""
        ...

    async def delete(self, bead_id: str) -> None:
        """Delete a bead."""
        ...

    async def dolt_commit(self) -> None:
        """Commit the database's pending writes."""
        ...

    async def dolt_push(self) -> None:
        """Push the database to its remote."""
        ...


class Git(Protocol):
    """Git, in the fleet's checkouts and worktrees."""

    async def worktree_add(self, repo: Path, path: Path, branch: str, base: str) -> None:
        """Add a worktree on a new branch from ``base``."""
        ...

    async def worktree_remove(self, repo: Path, path: Path) -> None:
        """Remove a worktree."""
        ...

    async def commit(self, worktree: Path, message: str) -> str:
        """Commit everything staged and unstaged; return the commit id."""
        ...

    async def push(self, worktree: Path, branch: str) -> None:
        """Push a branch to origin."""
        ...

    async def unpushed_commits(self, worktree: Path) -> list[str]:
        """Return the commits of the worktree's branch missing from origin."""
        ...

    async def head(self, repo: Path, ref: str) -> str:
        """Return the commit id a ref names."""
        ...


@dataclass(frozen=True)
class SessionRequest:
    """One headless ``claude -p`` session."""

    agent: str
    prompt: str
    cwd: Path
    model: str | None = None
    stream_file: Path | None = None
    """Where the session's stream is saved when it ends, with ``.stderr`` and ``.prompt.md`` beside it."""
    extra_args: tuple[str, ...] = ()
    environment: Mapping[str, str] | None = None
    """The session process's whole environment; the adapter's when None."""


@dataclass(frozen=True)
class SessionEvent:
    """One line of the session's ``stream-json`` output, its type and its raw text."""

    type: str
    line: str


@dataclass(frozen=True)
class SessionResult:
    """How a session ended."""

    ok: bool
    session_id: str
    result_text: str
    cost_usd: float
    rate_limited: bool = False
    resets_at: str | None = None
    exit_code: int = 0
    """The process's exit status; negative for the signal that ended it."""
    stderr: str = ""


class Session(Protocol):
    """A running session: its events, then its result."""

    @property
    def pid(self) -> int:
        """The session process's id, which is also its process group's."""
        ...

    def events(self) -> AsyncIterator[SessionEvent]:
        """Iterate the session's stream events as they arrive."""
        ...

    async def stop(self) -> None:
        """End the session's process group: SIGTERM, then SIGKILL after the grace period."""
        ...

    async def result(self) -> SessionResult:
        """Wait for the session to end and return how it ended."""
        ...


class ClaudeSessions(Protocol):
    """Headless Claude sessions."""

    def run(self, request: SessionRequest) -> AbstractAsyncContextManager[Session]:
        """Start a session; leaving the context ends its process group."""
        ...

    async def version(self) -> str:
        """Give what ``claude --version`` prints."""
        ...


@dataclass(frozen=True)
class SynthResult:
    """What ``cdk synth`` produced."""

    ok: bool
    assembly: Path
    stacks: tuple[str, ...] = ()
    output: str = ""
    """What the command printed, stdout then stderr, without terminal escape sequences."""


@dataclass(frozen=True)
class DeployResult:
    """What ``cdk deploy`` did."""

    ok: bool
    stacks: tuple[str, ...] = ()
    outputs: Mapping[str, str] = field(default_factory=dict)
    exit_code: int = 0
    output: str = ""
    """What the command printed, stdout then stderr, without terminal escape sequences."""


@dataclass(frozen=True)
class StackState:
    """A CloudFormation stack's status and the reason CloudFormation gives for it."""

    status: str
    reason: str = ""


@dataclass(frozen=True)
class StackEvent:
    """One event of a stack: a resource's status change, newest first in what ``stack_events`` returns."""

    logical_id: str
    resource_type: str
    status: str
    reason: str


@dataclass(frozen=True)
class ChangeSetRejection:
    """A resource CloudFormation's early validation refused on a stack's newest failed change set."""

    logical_id: str
    resource_type: str
    reason: str


class Cdk(Protocol):
    """The AWS CDK CLI, always ``npx --yes aws-cdk@latest``."""

    async def synth(self, app_dir: Path, *, profile: str, context: Mapping[str, str] | None = None) -> SynthResult:
        """Synthesize the app, with ``--context`` values."""
        ...

    async def deploy(
        self,
        app_dir: Path,
        stacks: Sequence[str],
        *,
        profile: str,
        tags: Mapping[str, str],
        context: Mapping[str, str] | None = None,
    ) -> DeployResult:
        """Deploy stacks with tags and ``--context`` values; every stack of the app when ``stacks`` is empty."""
        ...


class Aws(Protocol):
    """The AWS calls a flow makes: reads, and the deletions of a deploy's stack recovery.

    ``region`` is the region a call runs in; the profile's own when None.
    """

    async def stack_tags(self, stack: str, *, profile: str, region: str | None = None) -> Mapping[str, str] | None:
        """Return a stack's tags, or None when the stack does not exist."""
        ...

    async def ssm_parameters_exist(
        self,
        names: Sequence[str],
        *,
        profile: str,
        region: str | None = None,
    ) -> Mapping[str, bool]:
        """Return, for each SSM parameter name, whether it exists in the region."""
        ...

    async def stack_state(self, stack: str, *, profile: str, region: str | None = None) -> StackState | None:
        """Return a stack's status and reason; None when there is no stack."""
        ...

    async def stack_events(self, stack: str, *, profile: str, region: str | None = None) -> list[StackEvent]:
        """Return every event of a stack, newest first; empty when the stack does not exist."""
        ...

    async def account(self, *, profile: str) -> str:
        """Return the id of the AWS account the profile reaches."""
        ...

    async def exports(self, *, profile: str, region: str | None = None) -> frozenset[str]:
        """Return the names of the CloudFormation exports the region holds."""
        ...

    async def stack_owner(self, physical_id: str, *, profile: str, region: str | None = None) -> str | None:
        """Return the name of the stack that owns a physical resource; None when no stack owns it."""
        ...

    async def stack_resource(self, stack: str, logical_id: str, *, profile: str, region: str | None = None) -> str:
        """Return the physical id of a stack's resource."""
        ...

    async def change_set_rejections(
        self,
        stack: str,
        *,
        profile: str,
        region: str | None = None,
    ) -> list[ChangeSetRejection]:
        """Return what early validation refused on the stack's newest failed change set; empty when it has none."""
        ...

    async def delete_stack(self, stack: str, *, profile: str, region: str | None = None) -> None:
        """Delete a stack and wait until CloudFormation finished deleting it."""
        ...

    async def orphan_id(self, resource_type: str, name: str, *, profile: str, region: str | None = None) -> str | None:
        """Return the physical id of the resource of a type and name; None when there is none."""
        ...

    async def delete_orphan(
        self,
        resource_type: str,
        physical_id: str,
        *,
        profile: str,
        region: str | None = None,
    ) -> None:
        """Delete a resource no stack owns and wait until its name can be used again."""
        ...

    async def release(self, resource_type: str, physical_id: str, *, profile: str, region: str | None = None) -> None:
        """Release a stack's current resource so its replacement can be created; wait until it is gone."""
        ...


class GitHub(Protocol):
    """GitHub pull requests."""

    async def pull_request_states(self, urls: Sequence[str]) -> Mapping[str, PullRequestState]:
        """Return the state of every pull request, in one call."""
        ...

    async def open_pull_request(self, worktree: Path, base: str, *, title: str, body: str) -> str:
        """Open the worktree branch's pull request with ``ATW_PR_COMMAND``; return its URL."""
        ...
