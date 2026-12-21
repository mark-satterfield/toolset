"""The SSM check: which SSM parameters a repository's deploy reads that AWS dev lacks, and who publishes them.

The reads are the deploy's: the parameters the stacks of a synthesized CDK assembly read
(:func:`assembly_reads`), or, for a repository with no root CDK app, those its deploy commands name
literally in their dry run (:func:`plan_reads`). AWS dev is asked through the ``Aws`` port which of
them it holds (:func:`missing_parameters`). The matrix names the repositories whose stacks publish
each missing one (:func:`producers_of`), and beads names the Stories of those repositories that are
not yet deployed (:func:`waiting_stories`): their deploys publish the parameters, and the deploy
lane ranks a Story that blocks a Story of another repository first.

A Task's build waits for a missing parameter only when another repository publishes it and every
such repository has a Story not yet deployed (:func:`build_wait`): that wait ends when those Stories
deploy. Every other missing parameter is the Story deploy's to resolve, so the build does not wait
for it.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from matrix_contract import HOME_RELATIONSHIP, KIND_INFRASTRUCTURE, KIND_STACK, EntryId, MatrixError
from matrixstore import matrix_path, shared_matrix
from typeguard import CollectionCheckStrategy, TypeCheckError, check_type

from orchestrator.flows.story_deploy import deploy_plan

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path
from atw.beads.model import DEPLOYED, KEY_REPO_PATH  # isort: skip
from atw.command import CommandResult, run_command  # isort: skip

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from matrix_contract import Entry
    from matrixstore import Matrix

    from atw.beads.model import Bead  # isort: skip
    from atw.ports import Aws, Beads  # isort: skip

SSM_PARAMETER_TYPE: Final = "AWS::SSM::Parameter::Value<"
"""The CloudFormation parameter type of a stack parameter resolved from SSM."""
STACK_ARTIFACT: Final = "aws:cloudformation:stack"
NESTED_ASSEMBLY: Final = "cdk:cloud-assembly"
RESOURCE_TYPE: Final = "resourceType"
RESOURCE_SSM_PARAMETER: Final = "ssm-parameter"
REPOSITORY: Final = "repository"
STORY_TYPE: Final = "story"
TASK_ENV: Final = "ENV="
"""The Taskfile variable that names the environment a deploy command targets."""
_ENVIRONMENT: Final = re.compile(r"^aws://[^/]+/(?P<region>[a-z0-9-]+)$")
_REGION_SUFFIX: Final = re.compile(r"@[a-z]{2}(?:-[a-z]+)+-\d+$")
UNKNOWN_REGION: Final = "unknown-region"

type Reads = dict[str, set[str | None]]
"""Each parameter name with the regions it is read in; None is the profile's own region."""


class SsmCheckError(RuntimeError):
    """The assembly, a dry run, AWS dev or the matrix could not be read."""


@dataclass(frozen=True, slots=True)
class Stack:
    """One stack of a synthesized assembly."""

    name: str
    region: str | None
    template: Path


@dataclass(frozen=True, slots=True)
class DeployReads:
    """Where a repository's deploy reads come from."""

    tree: Path
    """The checkout or worktree."""
    repository: str
    """Its repository's name."""
    assembly: Path | None
    """The synthesized assembly of the tree's root CDK app; None when it has none."""
    commands: tuple[str, ...] = ()
    """The deploy commands of a tree without a root CDK app."""


@dataclass(frozen=True, slots=True)
class ParameterWait:
    """What a Task's build waits for: missing parameters whose producers' Stories are not yet deployed."""

    parameters: tuple[str, ...]
    """Each parameter as :func:`missing_parameters` names it."""
    producers: tuple[str, ...]
    """The repositories that publish them."""
    stories: tuple[str, ...]
    """Their Stories not yet deployed."""
    headline: str


def stacks_in(assembly: Path) -> list[Stack]:
    """Read the stacks of a synthesized assembly, nested assemblies included.

    Returns:
        Each stack with its region (None when the assembly names none) and template file.

    """
    manifest: object = json.loads((assembly / "manifest.json").read_text(encoding="utf-8"))
    artifacts: dict[str, dict[str, object]] = check_type(
        manifest.get("artifacts") or {} if isinstance(manifest, dict) else {},
        dict[str, dict[str, object]],
        collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
    )
    found: list[Stack] = []
    for artifact_id, artifact in sorted(artifacts.items()):
        properties: dict[str, object] = check_type(artifact.get("properties") or {}, dict[str, object])
        kind: object = artifact.get("type")
        if kind == NESTED_ASSEMBLY and properties.get("directoryName"):
            found.extend(stacks_in(assembly / check_type(properties["directoryName"], str)))
        elif kind == STACK_ARTIFACT and properties.get("templateFile"):
            match: re.Match[str] | None = _ENVIRONMENT.match(str(artifact.get("environment") or ""))
            region: str | None = match.group("region") if match else None
            found.append(
                Stack(
                    name=str(properties.get("stackName") or artifact_id),
                    region=None if region == UNKNOWN_REGION else region,
                    template=assembly / check_type(properties["templateFile"], str),
                ),
            )
    return found


def ssm_reads(stacks: Sequence[Stack]) -> Reads:
    """Collect the SSM parameters synthesized stacks read, as stack parameters of the SSM type.

    Returns:
        Each parameter name with the regions it is read in.

    """
    reads: Reads = {}
    for stack in stacks:
        template: object = json.loads(stack.template.read_text(encoding="utf-8"))
        parameters: dict[str, dict[str, object]] = check_type(
            template.get("Parameters") or {} if isinstance(template, dict) else {},
            dict[str, dict[str, object]],
            collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS,
        )
        for parameter in parameters.values():
            if str(parameter.get("Type") or "").startswith(SSM_PARAMETER_TYPE) and parameter.get("Default"):
                reads.setdefault(str(parameter["Default"]), set()).add(stack.region)
    return reads


def assembly_reads(assembly: Path) -> Reads:
    """Read the SSM parameters the stacks of a synthesized assembly read.

    Returns:
        Each parameter name with the regions it is read in.

    Raises:
        SsmCheckError: The assembly cannot be read.

    """
    try:
        return ssm_reads(stacks_in(assembly))
    except (OSError, ValueError, TypeCheckError) as error:
        message: str = f"the synthesized assembly {assembly} could not be read: {error}"
        raise SsmCheckError(message) from error


def task_argv(command: str, profile: str, *flags: str) -> list[str]:
    """Build the argv of a deploy command, a Taskfile task, for the environment being deployed.

    Returns:
        The command with the flags after its program, and ``ENV`` naming the profile.

    """
    program, *words = shlex.split(command)
    return [program, *flags, *(word for word in words if not word.startswith(TASK_ENV)), f"{TASK_ENV}{profile}"]


async def plan_reads(tree: Path, commands: Sequence[str], profile: str) -> Reads:
    """Read the SSM parameters a tree's deploy commands name literally, from their dry run.

    Returns:
        Each parameter's name, read in the profile's own region.

    Raises:
        SsmCheckError: A command's dry run failed.

    """
    names: set[str] = set()
    for command in commands:
        ran: CommandResult = await run_command(
            task_argv(command, profile, "--dry"),
            time_limit=env.seconds(env.Var.SUITE_TIMEOUT),
            cwd=tree,
        )
        if not ran.ok:
            message: str = f"`{command}` cannot run; its dry run exited {ran.returncode}: {ran.stderr.strip()}"
            raise SsmCheckError(message)
        names.update(deploy_plan.parameters_read(ran.stdout))
    return {name: {None} for name in names}


def qualified(name: str, region: str | None) -> str:
    """Name a parameter with the region it is read in.

    Returns:
        ``<name>@<region>``, or the name alone in the profile's own region.

    """
    return f"{name}@{region}" if region else name


def unqualified(parameter: str) -> str:
    """Drop the ``@<region>`` suffix :func:`qualified` adds.

    Returns:
        The parameter's name.

    """
    return _REGION_SUFFIX.sub("", parameter)


async def missing_parameters(aws: Aws, reads: Reads, profile: str) -> list[str]:
    """Find the parameters AWS dev does not hold in the regions they are read in.

    Returns:
        Each missing parameter (:func:`qualified`), sorted.

    Raises:
        SsmCheckError: AWS dev could not be read.

    """
    by_region: dict[str | None, list[str]] = {}
    for name, regions in reads.items():
        for region in regions:
            by_region.setdefault(region, []).append(name)
    missing: list[str] = []
    for region, wanted in sorted(by_region.items(), key=lambda item: item[0] or ""):
        try:
            names: list[str] = sorted(set(wanted))
            held: Mapping[str, bool] = await aws.ssm_parameters_exist(names, profile=profile, region=region)
        except (RuntimeError, ValueError) as error:
            message: str = f"AWS dev's SSM parameters could not be read: {error}"
            raise SsmCheckError(message) from error
        missing.extend(qualified(name, region) for name, exists in held.items() if not exists)
    return sorted(set(missing))


def publishers(matrix: Matrix, parameter: str) -> tuple[str, ...]:
    """Name the repositories whose stacks publish one SSM parameter, from the matrix.

    An SSM parameter is an ``infrastructure`` entry of ``resourceType`` ``ssm-parameter`` named by the
    parameter's path; the stack it is held in (``homeIn``) writes it, and the stack names its repository.

    Returns:
        The repositories' names, sorted; empty when no stack the matrix holds publishes it.

    """
    wanted: str = unqualified(parameter)
    stacks: set[EntryId] = {
        home.end
        for entry in matrix.entries((KIND_INFRASTRUCTURE,))
        if entry.name == wanted and entry.attributes.get(RESOURCE_TYPE) == RESOURCE_SSM_PARAMETER
        for home in matrix.outgoing(entry.id, (HOME_RELATIONSHIP,))
    }
    named: set[str] = set()
    for stack in stacks:
        repository: str = _stack_repository(matrix, stack)
        if repository:
            named.add(repository)
    return tuple(sorted(named))


def _stack_repository(matrix: Matrix, stack: EntryId) -> str:
    """Name the repository a stack entry names.

    Returns:
        The repository's name; empty when the entry is not a stack or names none.

    """
    found: Entry | None = matrix.find(stack)
    if found is None or found.kind != KIND_STACK:
        return ""
    repository: object = found.attributes.get(REPOSITORY)
    return repository.strip() if isinstance(repository, str) else ""


def producers_of(matrix: Matrix, missing: Sequence[str], consumer: str) -> tuple[dict[str, list[str]], list[str]]:
    """Name the repositories other than the consumer whose stacks publish missing parameters.

    Returns:
        Each producer repository with the parameters it publishes, and the parameters no other
        repository publishes.

    """
    by_repository: dict[str, list[str]] = {}
    unresolved: list[str] = []
    for parameter in missing:
        named: list[str] = [repository for repository in publishers(matrix, parameter) if repository != consumer]
        if not named:
            unresolved.append(parameter)
        for repository in named:
            by_repository.setdefault(repository, []).append(parameter)
    return by_repository, unresolved


async def read_matrix() -> Matrix:
    """Read the matrix ``ATW_MATRIX`` names, off the event loop.

    Returns:
        The shared, read-only matrix.

    Raises:
        SsmCheckError: The matrix cannot be read.

    """
    try:
        path: Path = matrix_path(None, os.environ)
        return await asyncio.get_running_loop().run_in_executor(None, shared_matrix, path)
    except MatrixError as error:
        message: str = f"the matrix could not be read: {error}"
        raise SsmCheckError(message) from error


def repository_of(bead: Bead) -> str:
    """Name the repository a Story's ``repoPath`` names.

    Returns:
        The checkout folder's name; empty when it is unset.

    """
    recorded: str = bead.meta(KEY_REPO_PATH).strip().rstrip("/")
    return Path(recorded).name if recorded else ""


async def waiting_stories(beads: Beads, repositories: Sequence[str]) -> dict[str, list[str]]:
    """Name each repository's Stories that are neither deployed nor closed.

    Returns:
        Each repository that has such a Story, with their ids, sorted.

    """
    wanted: set[str] = set(repositories)
    if not wanted:
        return {}
    stories: list[Bead] = await beads.list(type=STORY_TYPE, brief=True)
    found: dict[str, list[str]] = {}
    for story in stories:
        repository: str = repository_of(story)
        if repository in wanted and story.status != DEPLOYED:
            found.setdefault(repository, []).append(story.id)
    return {repository: sorted(ids) for repository, ids in found.items()}


@dataclass(frozen=True)
class DeployCheck:
    """What the SSM check found for one deploy."""

    read: tuple[str, ...]
    """Every parameter the deploy reads."""
    wait: ParameterWait | None
    """The parameters other repositories' Stories not deployed yet will publish; None when there are none."""
    missing: tuple[str, ...]
    """The other parameters AWS dev lacks: nothing that is still to deploy publishes them."""


async def deploy_check(aws: Aws, beads: Beads, source: DeployReads) -> DeployCheck:
    """Run the SSM check of a deploy's reads, without deploying anything.

    Args:
        aws: The AWS reads.
        beads: The beads database.
        source: The checkout and where its deploy's reads come from.

    Returns:
        What the deploy reads, what it waits for, and what is missing that nothing will publish.

    Raises:
        SsmCheckError: No AWS profile is set, or the assembly, a dry run, AWS dev or the matrix
            could not be read.

    """
    profile: str = env.get(env.Var.AWS_PROFILE) or ""
    if not profile:
        message: str = f"{env.Var.AWS_PROFILE} is unset, so AWS dev's SSM parameters cannot be read"
        raise SsmCheckError(message)
    reads: Reads = (
        assembly_reads(source.assembly)
        if source.assembly is not None
        else await plan_reads(source.tree, source.commands, profile)
    )
    read: tuple[str, ...] = tuple(
        sorted(qualified(name, region) for name, regions in reads.items() for region in regions),
    )
    missing: list[str] = await missing_parameters(aws, reads, profile) if reads else []
    if not missing:
        return DeployCheck(read=read, wait=None, missing=())
    producers, _ = producers_of(await read_matrix(), missing, source.repository)
    stories: dict[str, list[str]] = await waiting_stories(beads, sorted(producers))
    waited: list[str] = sorted(parameter for parameter in missing if _waits_for(parameter, producers, stories))
    rest: tuple[str, ...] = tuple(sorted(set(missing) - set(waited)))
    if not waited:
        return DeployCheck(read=read, wait=None, missing=rest)
    named_producers: list[str] = sorted(name for name, published in producers.items() if set(published) & set(waited))
    clauses: list[str] = [
        f"{', '.join(producers[name])} from {name}, whose Stories {', '.join(stories[name])} are not deployed yet"
        for name in named_producers
    ]
    wait: ParameterWait = ParameterWait(
        parameters=tuple(waited),
        producers=tuple(named_producers),
        stories=tuple(sorted({story for name in named_producers for story in stories[name]})),
        headline=f"waits for SSM parameter(s) AWS dev does not hold: {'; '.join(clauses)}",
    )
    return DeployCheck(read=read, wait=wait, missing=rest)


async def build_wait(aws: Aws, beads: Beads, source: DeployReads) -> ParameterWait | None:
    """Run the SSM check for a Task's build, without deploying anything.

    Every missing parameter that no Story still to deploy publishes is the Story deploy's to resolve,
    so the build does not wait for it.

    Returns:
        None when the build waits for nothing; otherwise the parameters it waits for, their
        producers and those producers' Stories not yet deployed.

    """
    return (await deploy_check(aws, beads, source)).wait


def _waits_for(parameter: str, producers: Mapping[str, Sequence[str]], stories: Mapping[str, Sequence[str]]) -> bool:
    """Tell whether a build waits for one missing parameter.

    Returns:
        True when another repository publishes it and every such repository has a Story not yet deployed.

    """
    named: list[str] = [name for name, published in producers.items() if parameter in published]
    return bool(named) and all(name in stories for name in named)
