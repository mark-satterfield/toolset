"""Record which environments hold each resource of a repository, from its synthesized templates.

A resource is in every environment unless its entry's ``environments`` says otherwise. The code
decides it: :func:`synthesize` synthesizes the repository's CDK apps once for each of ``dev``,
``qa`` and ``prod`` (CDK context ``env``) and reads the resources of the three sets of templates,
and :func:`follow_environments` writes ``environments`` on each repository-side resource entry
the repository's stacks hold that is absent from one or more of the three. Synthesis runs outside
the matrix's lock, deploys nothing and looks nothing up in AWS.

An entry names what a resource is, not its logical id, so each entry is matched to the template
resources of its ``resourceType`` (:func:`_judged`): by where the type occurs when all its
resources occur in the same environments, then by a physical name the entry's name states, then by
the words of the entry's name. An entry the templates do not settle is left as it was and returned
with the reason: a wrong absence is worse than a stale guess.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from itertools import starmap
from pathlib import Path
from typing import TYPE_CHECKING, Final, TypedDict

from typeguard import CollectionCheckStrategy, typechecked

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts"))
from matrix_contract import (
    KIND_COMPONENT,
    KIND_INFRASTRUCTURE,
    SIDE_REPOSITORY,
    Entry,
    EntryId,
    JsonValue,
    MatrixError,
    json_value,
)
from matrixstore import Matrix
from matrixsync import program_output
from matrixtraverse import ATTR_ENVIRONMENTS, ATTR_RESOURCE_TYPE, holder, words

if TYPE_CHECKING:
    from collections.abc import Mapping

ENVIRONMENTS: Final[tuple[str, ...]] = ("dev", "qa", "prod")
"""Every environment, in the order ``environments`` lists them."""
TEMPLATES: Final = "*.template.json"
ASSET_PREFIX: Final = "asset."
CONSTRUCT_PATH: Final = "aws:cdk:path"
NAME_TAG: Final = "Name"
NAMING_PROPERTIES: Final[tuple[str, ...]] = ("Name", "Description", "GroupDescription")
"""The properties that name a resource, beside those whose own name ends in ``Name``."""
TYPE_ALIASES: Final[Mapping[str, str]] = {
    "acmcertificate": "certificatemanagercertificate",
    "eventbridgebus": "eventseventbus",
    "eventbridgescheduler": "scheduler",
    "eventbridge": "events",
    "cognitoappclient": "cognitouserpoolclient",
}
"""How a ``resourceType`` that does not follow the CloudFormation type name starts, and the CloudFormation form."""
PLACEHOLDER: Final[re.Pattern[str]] = re.compile(r"\{[^{}]*\}")
NAME_SEPARATOR: Final = "/"
REASON_NO_APP: Final = "the repository declares no CDK app"
REASON_NO_PROFILE: Final = "no AWS profile is set to synthesize with"
REASON_NOT_SYNTHESIZED: Final = "the CDK apps could not be synthesized for every environment: "
REASON_NO_RESOURCE: Final = "no template holds a resource of its type"
REASON_NO_NAME: Final = "no template holds a resource of its type with its name"
REASON_NO_MATCH: Final = "no resource of its type matches the words of its name"
REASON_SEVERAL: Final = "the resources that match the words of its name are in different environments"
REASON_OTHER_RESOURCE: Final = "an environment without the matching resource holds another of its type"
REASON_WORDS_ONLY: Final = "only the words of its name place it in every environment"


class EnvironmentsChanged(TypedDict):
    """One entry whose ``environments`` was written or removed."""

    id: str
    was: list[str]
    now: list[str]
    """The environments that hold it; every environment means the attribute was removed."""


class EnvironmentsUnjudged(TypedDict):
    """The entries left as they were for one reason."""

    reason: str
    ids: list[str]


class EnvironmentsFollowed(TypedDict):
    """What :func:`follow_environments` changed, and what it left as it was."""

    changed: list[EnvironmentsChanged]
    unjudged: list[EnvironmentsUnjudged]


@dataclass(frozen=True, slots=True)
class TemplateResource:
    """One resource of the synthesized templates, with the environments whose templates hold it."""

    logical_id: str
    type_key: str
    """Its CloudFormation type without ``AWS`` and separators, in lower case."""
    names: frozenset[str]
    """The physical names and descriptions it states as plain text, in lower case."""
    text: str
    """Its logical id, construct path and names, in lower case: what the words of an entry are looked for in."""
    environments: frozenset[str]


@dataclass(frozen=True, slots=True)
class Synthesis:
    """The resources of a repository's CDK apps in each environment."""

    resources: tuple[TemplateResource, ...]
    problem: str | None
    """Why the environments cannot be judged; None when every environment was synthesized."""


@dataclass(frozen=True, slots=True)
class _Verdict:
    """What the templates say about one entry."""

    environments: frozenset[str]
    """Empty when the templates do not settle it."""
    reason: str
    certain: bool
    """False when only the words of the entry's name matched."""


def _object(value: JsonValue) -> dict[str, JsonValue]:
    """Read a JSON value as an object.

    Returns:
        The object, or an empty one for any other value.

    """
    return value if isinstance(value, dict) else {}


def _names(properties: Mapping[str, JsonValue]) -> frozenset[str]:
    """Collect the plain-text names a resource's properties state.

    Returns:
        Its naming properties and its ``Name`` tag, in lower case; a name built from references is
        not plain text and is left out.

    """
    tags: JsonValue = properties.get("Tags")
    tagged: list[JsonValue] = [
        _object(tag).get("Value")
        for tag in (tags if isinstance(tags, list) else [])
        if _object(tag).get("Key") == NAME_TAG
    ]
    stated: list[JsonValue] = [
        value for key, value in properties.items() if key in NAMING_PROPERTIES or key.endswith(NAME_TAG)
    ]
    return frozenset(value.lower() for value in (*stated, *tagged) if isinstance(value, str))


def _template_resources(template: Path) -> dict[str, dict[str, JsonValue]]:
    """Read the resources of one synthesized template.

    Returns:
        Each resource by its logical id.

    """
    document: JsonValue = json_value(json.loads(template.read_text(encoding="utf-8")))
    return {logical: _object(stated) for logical, stated in _object(_object(document).get("Resources")).items()}


def _assembly_resources(folder: Path) -> list[tuple[str, dict[str, JsonValue]]]:
    """Read the resources of every template one environment's synthesis wrote.

    Returns:
        Each resource with its logical id, nested assemblies and nested stacks included; the files
        of an asset folder are not templates.

    """
    templates: list[Path] = [
        template
        for template in sorted(folder.rglob(TEMPLATES))
        if not any(part.startswith(ASSET_PREFIX) for part in template.relative_to(folder).parts[:-1])
    ]
    return [found for template in templates for found in _template_resources(template).items()]


def _type_key(cloudformation_type: str) -> str:
    """Reduce a CloudFormation type to the form a ``resourceType`` reduces to.

    Returns:
        ``AWS::EC2::VPCEndpoint`` as ``ec2vpcendpoint``.

    """
    return "".join(cloudformation_type.split("::")[1:]).lower()


def _resource(logical_id: str, held: Mapping[str, dict[str, JsonValue]]) -> TemplateResource:
    """Describe one logical id from its definition in each environment that holds it.

    Returns:
        The resource, with the names every environment's definition states.

    """
    names: frozenset[str] = frozenset().union(*(_names(_object(stated.get("Properties"))) for stated in held.values()))
    first: dict[str, JsonValue] = next(iter(held.values()))
    path: JsonValue = _object(first.get("Metadata")).get(CONSTRUCT_PATH)
    return TemplateResource(
        logical_id=logical_id,
        type_key=_type_key(str(first.get("Type", ""))),
        names=names,
        text=" ".join((logical_id, str(path or ""), *sorted(names))).lower(),
        environments=frozenset(held),
    )


def _synthesize_into(apps: Sequence[Path], profile: str, environment: str, output: Path) -> None:
    """Synthesize every CDK app for one environment, each into its own folder under ``output``."""
    index: int
    app: Path
    for index, app in enumerate(apps):
        program_output(
            "cdk",
            [
                "synth",
                "--profile",
                profile,
                "--context",
                f"env={environment}",
                "--no-lookups",
                "--quiet",
                "--output",
                str(output / str(index)),
            ],
            app.parent,
        )


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def synthesize(apps: Sequence[Path], profile: str) -> Synthesis:
    """Synthesize a repository's CDK apps once for each environment and read their resources.

    The templates are written to a temporary folder, never to the worktree.

    Args:
        apps: The ``cdk.json`` of every CDK app of the repository.
        profile: The AWS profile every synthesis names; nothing is deployed or looked up with it.

    Returns:
        The resources with the environments that hold each, or the reason they could not be read.

    """
    if not apps or not profile:
        return Synthesis((), REASON_NO_PROFILE if apps else REASON_NO_APP)
    held: defaultdict[str, dict[str, dict[str, JsonValue]]] = defaultdict(dict)
    try:
        with tempfile.TemporaryDirectory(prefix="atw-environments-") as scratch:
            environment: str
            for environment in ENVIRONMENTS:
                output: Path = Path(scratch) / environment
                _synthesize_into(apps, profile, environment, output)
                for logical_id, stated in _assembly_resources(output):
                    held[logical_id][environment] = stated
    except (MatrixError, OSError, ValueError, TypeError) as error:
        return Synthesis((), f"{REASON_NOT_SYNTHESIZED}{error}")
    return Synthesis(tuple(starmap(_resource, held.items())), None)


def _entry_type(resource_type: str) -> str:
    """Reduce a ``resourceType`` to the form a CloudFormation type reduces to.

    Returns:
        ``ec2-vpc-endpoint`` as ``ec2vpcendpoint``, with the aliases applied.

    """
    key: str = resource_type.replace("-", "")
    alias: str | None = next((start for start in TYPE_ALIASES if key.startswith(start)), None)
    return key if alias is None else f"{TYPE_ALIASES[alias]}{key.removeprefix(alias)}"


def _union(resources: Sequence[TemplateResource]) -> frozenset[str]:
    """Collect the environments that hold any of some resources.

    Returns:
        Those environments; an entry that stands for several resources is in each of them.

    """
    return frozenset[str]().union(*(resource.environments for resource in resources))


def _named(entry: Entry, resources: Sequence[TemplateResource]) -> list[TemplateResource]:
    """Find the resources whose physical name is one the entry states.

    Returns:
        The resources named as the entry's name or an alias; a ``{placeholder}`` stands for any text.

    """
    patterns: list[re.Pattern[str]] = [
        re.compile(".+".join(re.escape(part) for part in PLACEHOLDER.split(name.lower())))
        for name in (entry.name, *entry.aliases)
    ]
    return [
        resource
        for resource in resources
        if any(pattern.fullmatch(name) for pattern in patterns for name in resource.names)
    ]


def _worded(entry: Entry, resources: Sequence[TemplateResource]) -> list[TemplateResource]:
    """Find the resources that hold the most words of the entry's name.

    Returns:
        Those resources, when they hold at least half of the words; otherwise none. The words of
        the entry's type and the environments' names tell no resource of the type from another.

    """
    common: set[str] = {*words(str(entry.attributes[ATTR_RESOURCE_TYPE])), *ENVIRONMENTS, "env"}
    wanted: list[str] = [word for word in words(entry.name) if word not in common]
    scores: list[int] = [sum(word in resource.text for word in wanted) for resource in resources]
    best: int = max(scores)
    if not best or best * 2 < len(wanted):
        return []
    return [resource for resource, score in zip(resources, scores, strict=True) if score == best]


def _by_words(entry: Entry, resources: Sequence[TemplateResource]) -> _Verdict:
    """Judge an entry by the words of its name.

    Returns:
        The environments of the matching resources; none when nothing matches, when the resources
        that match equally well are in different environments, or when an environment without a
        match holds a resource of the type no matched environment holds, which may be the same
        resource under another name.

    """
    matched: list[TemplateResource] = _worded(entry, resources)
    if not matched:
        return _Verdict(frozenset(), REASON_NO_MATCH, certain=False)
    found: frozenset[str] = matched[0].environments
    if any(resource.environments != found for resource in matched):
        return _Verdict(frozenset(), REASON_SEVERAL, certain=False)
    if any(not resource.environments & found for resource in resources):
        return _Verdict(frozenset(), REASON_OTHER_RESOURCE, certain=False)
    return _Verdict(found, "", certain=False)


def _judged(entry: Entry, synthesis: Synthesis) -> _Verdict:
    """Say which environments hold one entry.

    Returns:
        The environments, or the reason the templates do not settle them.

    """
    type_key: str = _entry_type(str(entry.attributes[ATTR_RESOURCE_TYPE]))
    resources: list[TemplateResource] = [found for found in synthesis.resources if found.type_key == type_key]
    if not resources:
        return _Verdict(frozenset(), REASON_NO_RESOURCE, certain=False)
    named: list[TemplateResource] = _named(entry, resources)
    if named:
        return _Verdict(_union(named), "", certain=True)
    if entry.name.startswith(NAME_SEPARATOR):
        return _Verdict(frozenset(), REASON_NO_NAME, certain=False)
    if len({resource.environments for resource in resources}) == 1:
        return _Verdict(resources[0].environments, "", certain=True)
    return _by_words(entry, resources)


def _stated(entry: Entry) -> list[str]:
    """Read the environments an entry states.

    Returns:
        Its ``environments``, or every environment when it states none.

    """
    stated: JsonValue = entry.attributes.get(ATTR_ENVIRONMENTS)
    return [name for name in stated if isinstance(name, str)] if isinstance(stated, list) else [*ENVIRONMENTS]


def _with_environments(entry: Entry, environments: Sequence[str]) -> Entry:
    """Copy an entry with the environments that hold it.

    Returns:
        The copy; an entry every environment holds states no ``environments``.

    """
    attributes: dict[str, JsonValue] = {
        name: value for name, value in entry.attributes.items() if name != ATTR_ENVIRONMENTS
    }
    if len(environments) < len(ENVIRONMENTS):
        attributes[ATTR_ENVIRONMENTS] = [*environments]
    return replace(entry, attributes=attributes)


def _resource_entries(matrix: Matrix, stacks: Collection[EntryId]) -> list[Entry]:
    """List the repository-side resource entries some stacks hold.

    Returns:
        The infrastructure and component entries that state a ``resourceType``.

    """
    return [
        entry
        for entry in matrix.entries((KIND_INFRASTRUCTURE, KIND_COMPONENT))
        if entry.side == SIDE_REPOSITORY
        and isinstance(entry.attributes.get(ATTR_RESOURCE_TYPE), str)
        and holder(matrix, entry.id) in stacks
    ]


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def follow_environments(matrix: Matrix, stacks: Collection[EntryId], synthesis: Synthesis) -> EnvironmentsFollowed:
    """Write ``environments`` on the resource entries of a repository from its templates.

    Args:
        matrix: The matrix, changed in place.
        stacks: The stacks of the repository that was synthesized.
        synthesis: What the repository's CDK apps hold in each environment.

    Returns:
        The entries changed, and those left as they were, by reason.

    """
    entries: list[Entry] = _resource_entries(matrix, stacks)
    if synthesis.problem is not None:
        left: list[EnvironmentsUnjudged] = [{"reason": synthesis.problem, "ids": [entry.id for entry in entries]}]
        return {"changed": [], "unjudged": left if entries else []}
    changed: list[EnvironmentsChanged] = []
    unjudged: defaultdict[str, list[str]] = defaultdict(list)
    entry: Entry
    for entry in entries:
        verdict: _Verdict = _judged(entry, synthesis)
        was: list[str] = _stated(entry)
        now: list[str] = [name for name in ENVIRONMENTS if name in verdict.environments]
        if not now:
            unjudged[verdict.reason].append(entry.id)
        elif set(now) == set(was):
            continue
        elif not verdict.certain and len(now) == len(ENVIRONMENTS):
            unjudged[REASON_WORDS_ONLY].append(entry.id)
        else:
            matrix.put(_with_environments(entry, now))
            changed.append({"id": entry.id, "was": was, "now": now})
    return {"changed": changed, "unjudged": [{"reason": reason, "ids": ids} for reason, ids in unjudged.items()]}
