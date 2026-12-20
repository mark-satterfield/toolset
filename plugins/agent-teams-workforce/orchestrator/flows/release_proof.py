"""Prove that a published package version holds a release's merged code, and read the proofs recorded.

A version number alone proves nothing: a publisher skips a version that is already taken, whichever
commit took it. :func:`prove` accepts a version only when all of these hold:

- the remote's tag of that version is on the integration branch's first-parent history, and its
  ``pyproject.toml`` declares that version of that distribution;
- the tag's commit is the release's merge commit or a descendant of it;
- CodeArtifact reports the version Published now.

Nothing here uploads, tags or runs a publisher. A release Task's proof is the ``packageRelease``
value of its step journal. The proof of a release made before its Task recorded one is a file of
its own (:func:`record_earlier`), because a done journal step never changes.
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from step_journal_contract import BeadId
from typeguard import check_type

from orchestrator.core import step_journal
from orchestrator.core.handback_contract import OTHER_CAUSE, PackageRegistry, PackageRelease, validate_package_release
from orchestrator.core.io import json_object, write_json
from orchestrator.core.models import StepError
from orchestrator.flows.gitrefs import is_ancestor

from atw import env  # isort: skip - the orchestrator package puts lib/ on sys.path

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.tools import CommandResult, Tools

RELEASE: Final = "packageRelease"
"""The value artifact that holds a release Task's proof."""
EARLIER: Final = "package-releases"
"""The folder, beside the step journals' folder, of the proofs of earlier releases."""
PYPROJECT: Final = "pyproject.toml"
PUBLISHED: Final = "Published"
NUMERIC: Final = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
TAG: Final = "v{version}"
TAG_REF: Final = re.compile(r"^([0-9a-f]{40})\trefs/tags/v([0-9.]+)(\^\{\})?$", re.MULTILINE)
NO_PACKAGE: Final = re.compile(r"ResourceNotFoundException.*package '[^']*' does not exist in repository", re.DOTALL)
"""CodeArtifact's answer for a package it holds no version of; any other missing resource is an error."""


@dataclass(frozen=True, slots=True)
class Wanted:
    """The release to prove."""

    package: str
    """The matrix id of the package."""
    distribution: str
    registry: PackageRegistry
    commit: str
    """The release's merge commit on the integration branch."""
    base: str
    """The integration branch's name."""


@dataclass(frozen=True, slots=True)
class Declared:
    """The distribution and version a ``pyproject.toml`` declares."""

    distribution: str
    version: str


def normalized(name: str) -> str:
    """Normalize a distribution name the way a Python package index does.

    Returns:
        The name in lower case with each run of ``-``, ``_`` and ``.`` as one ``-``.

    """
    return re.sub(r"[-_.]+", "-", name).lower()


def version_key(version: str) -> tuple[int, int, int] | None:
    """Read a numeric version as an ordered key.

    Returns:
        Its three numbers, or None when it is not ``major.minor.patch``.

    """
    found: re.Match[str] | None = NUMERIC.fullmatch(version)
    return None if found is None else (int(found[1]), int(found[2]), int(found[3]))


def declared(text: str) -> Declared | None:
    """Read the distribution a ``pyproject.toml`` declares.

    Args:
        text: The file's text.

    Returns:
        Its normalized name and its version, or None when the text states neither as text.

    """
    try:
        project: object = tomllib.loads(text).get("project")
    except tomllib.TOMLDecodeError:
        return None
    if not isinstance(project, dict):
        return None
    name, version = project.get("name"), project.get("version")
    return Declared(normalized(name), version) if isinstance(name, str) and isinstance(version, str) else None


def version_statuses(tools: Tools, registry: PackageRegistry, distribution: str, stage: str) -> dict[str, str]:
    """Read every version of a package CodeArtifact holds, whatever its status. It changes nothing.

    Args:
        tools: The command boundary.
        registry: The CodeArtifact repository.
        distribution: The package's name.
        stage: The step, for attribution.

    Returns:
        Version -> status; empty when the repository holds no version of the package.

    Raises:
        StepError: The environment variable that names the AWS profile is unset, or CodeArtifact could not be read.

    """
    profile: str = env.get(env.Var.DEPLOY_ENV) or ""
    if not profile:
        unset: str = f"{env.Var.DEPLOY_ENV.value} is unset, so no AWS profile can read CodeArtifact"
        raise StepError(stage, OTHER_CAUSE, (unset,))
    read: CommandResult = tools.command(
        [
            *("aws", "codeartifact", "list-package-versions", "--profile", profile),
            *("--region", registry["region"], "--domain", registry["domain"]),
            *("--domain-owner", registry["domainOwner"], "--repository", registry["repository"]),
            *("--format", registry["format"], "--package", normalized(distribution)),
            *("--query", "versions[].[version,status]", "--output", "json"),
        ],
        stage=stage,
        check=False,
    )
    if read.exit and NO_PACKAGE.search(read.stderr):
        return {}
    if read.exit:
        raise StepError(stage, OTHER_CAUSE, (f"CodeArtifact could not be read: {read.stderr.strip()}",))
    rows: list[tuple[str, str]] = [
        (row[0], row[1]) for row in check_type(json.loads(read.stdout) or [], list[list[str]])
    ]
    return dict(rows)


def remote_tags(tools: Tools, repository: Path, stage: str) -> dict[str, str]:
    """Read the remote's version tags; a local tag proves nothing.

    Returns:
        Version -> the commit its tag names.

    """
    listed: str = tools.git(repository, ["ls-remote", "--tags", "origin", "refs/tags/v*"], stage=stage).stdout
    found: list[tuple[str, str, str]] = TAG_REF.findall(listed)
    peeled: list[tuple[str, str, str]] = sorted(found, key=lambda row: bool(row[2]))
    return {version: commit for commit, version, _ in peeled}


def first_parents(tools: Tools, repository: Path, base: str, stage: str) -> frozenset[str]:
    """List the integration branch's first-parent history, as last fetched.

    Returns:
        Its commits.

    """
    return frozenset(
        tools.git(repository, ["rev-list", "--first-parent", f"origin/{base}"], stage=stage).stdout.split(),
    )


def _declared_at(tools: Tools, repository: Path, commit: str, stage: str) -> Declared | None:
    shown: CommandResult = tools.command(
        ["git", "show", f"{commit}:{PYPROJECT}"],
        stage=stage,
        cwd=repository,
        check=False,
    )
    return None if shown.exit else declared(shown.stdout)


def prove(tools: Tools, repository: Path, wanted: Wanted, stage: str) -> PackageRelease | None:
    """Find the newest published version that holds a release's merged code.

    Args:
        tools: The command boundary.
        repository: The library's repository, freshly fetched.
        wanted: The release.
        stage: The step, for attribution.

    Returns:
        The proof, or None when no version qualifies.

    ``StepError`` propagates when git or CodeArtifact cannot be read; it never answers the question.

    """
    history: frozenset[str] = first_parents(tools, repository, wanted.base, stage)
    if wanted.commit not in history:
        return None
    holding: dict[str, str] = {
        version: commit
        for version, commit in remote_tags(tools, repository, stage).items()
        if version_key(version) is not None
        and commit in history
        and is_ancestor(tools, repository, wanted.commit, commit)
        and _declared_at(tools, repository, commit, stage) == Declared(normalized(wanted.distribution), version)
    }
    if not holding:
        return None
    statuses: dict[str, str] = version_statuses(tools, wanted.registry, wanted.distribution, stage)
    published: list[str] = [version for version in holding if statuses.get(version) == PUBLISHED]
    if not published:
        return None
    version: str = max(published, key=lambda found: version_key(found) or (0, 0, 0))
    return {
        "package": wanted.package,
        "distribution": normalized(wanted.distribution),
        "version": version,
        "releaseMerge": wanted.commit,
        "tag": TAG.format(version=version),
        "tagCommit": holding[version],
        "registry": wanted.registry,
        "availableAt": datetime.now(UTC).isoformat(),
    }


def earlier_file(journals: Path, task: str) -> Path:
    """Name the file that holds the proof of a Task's release made before its journal recorded one.

    Args:
        journals: The step journals' folder.
        task: The release Task.

    Returns:
        The file; it need not exist.

    """
    return journals.parent / EARLIER / f"{task}.json"


def record_earlier(
    tools: Tools,
    repository: Path,
    wanted: Wanted,
    journals: Path,
    task: str,
) -> PackageRelease | None:
    """Prove a release made before its Task recorded one, and keep the proof in a file of its own.

    Args:
        tools: The command boundary.
        repository: The library's repository, freshly fetched.
        wanted: The release.
        journals: The step journals' folder.
        task: The closed release Task.

    Returns:
        The proof, or None when there is none; then nothing is written.

    """
    proof: PackageRelease | None = prove(tools, repository, wanted, EARLIER)
    if proof is not None:
        write_json(earlier_file(journals, task), json_object(proof))
    return proof


def recorded(journals: Path, task: str) -> PackageRelease | None:
    """Read the proof of a Task's release.

    Args:
        journals: The step journals' folder.
        task: The release Task.

    Returns:
        The ``packageRelease`` its journal holds, else the proof of an earlier release, else None.

    ``HandbackValidationError`` or ``StepJournalError`` propagates when a record cannot be read.

    """
    journal: Path = step_journal.journal_path(journals, BeadId(task))
    held: list[object] = [
        artifact["value"]
        for step in (step_journal.steps_in_order(step_journal.read_journal(journal)) if journal.is_file() else [])
        if step["status"] == "done"
        for artifact in step["artifacts"]
        if artifact["kind"] == "value" and artifact["name"] == RELEASE
    ]
    if held:
        return validate_package_release(held[-1])
    earlier: Path = earlier_file(journals, task)
    return validate_package_release(json.loads(earlier.read_text(encoding="utf-8"))) if earlier.is_file() else None
