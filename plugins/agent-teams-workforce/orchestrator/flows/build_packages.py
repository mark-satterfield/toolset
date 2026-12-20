"""Move a consumer Task to the proved versions of its producers' packages, and every dependency to its latest release.

A Task that depends on a closed release Task builds against a version that is proved to hold the
released code (``release_proof``), and dependencies are never held back: the upgrade moves every
dependency to its latest release, the project's own libraries to their latest Published version.
:func:`planned` records the proved versions as ``packagesAvailable`` and plans
``build:package-upgrade`` when a lock file resolves an earlier version, before the Task's first
baseline and again at ``build:commit``: a Task never commits a lock file that resolves such a package
below its proved version or from anywhere but a package index, which serves published versions only.
"""

from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, Final, NoReturn

from orchestrator.core import (
    item_loop,
    portfolio_bootstrap,  # ruff: ignore[unused-import] - Install shared contract paths.
)

# isort: split
import beadgraph
from bead_metadata import KEY_REPO_PATH
from typeguard import check_type

from orchestrator.core.handback_contract import OTHER_CAUSE
from orchestrator.core.io import json_object
from orchestrator.core.journal_steps import Completion, NewStep, StepGroup, StepRun, value_artifact
from orchestrator.core.models import StepError
from orchestrator.core.tool_locks import control_repo
from orchestrator.flows import build_hooks, release_proof
from orchestrator.flows.build_sessions import OutputContract, latest, reasoned
from orchestrator.flows.build_state import CONTRACTS, build_rounds, count_in_dispatch, new_step, workspace_of

if TYPE_CHECKING:
    from pathlib import Path

    from orchestrator.core.handback_contract import PackageRelease
    from orchestrator.core.io import JsonValue
    from orchestrator.core.tools import Tools

STAGE: Final = "build:package-upgrade"
AVAILABLE: Final = "packagesAvailable"
WORK: Final = "packageUpgradeWork"
BEHIND: Final = "packagesBehind"
"""Each lock file's package that was below its proved version when an upgrade session was planned."""
UPGRADER: Final = "python-library-implementer"
LOCK_FILE: Final = "uv.lock"
REGISTRY: Final = "registry"


def repository_of(graph: beadgraph.Graph, bead: beadgraph.Bead) -> str:
    """Read the path of the repository a Task's Story is scoped to.

    Returns:
        The path; empty when none is recorded.

    """
    story: beadgraph.Bead | None = graph.beads.get(bead.parent or "")
    return "" if story is None else story.metadata.get(KEY_REPO_PATH, "")


def releases(run: StepRun) -> list[PackageRelease]:
    """Read the proved releases a Task depends on directly, made by other repositories.

    Returns:
        One proof per closed blocker that has one. The proof alone names a release Task, because one
        that closed before the ``releases_package`` key existed never gets the key.

    """
    return list(_releasing(run).values())


def _releasing(run: StepRun) -> dict[str, PackageRelease]:
    """Read the proved releases a Task depends on directly, made by other repositories, by their release Task.

    Returns:
        Each closed blocker that has a proof, and its proof.

    """
    graph: beadgraph.Graph = item_loop.wait(
        run.tools.beads(
            str(run.step["script"]),
            beadgraph.load,
            beadgraph.bd_port(control_repo()),
        ),
    )
    own: str = repository_of(graph, graph.beads[str(run.bead)])
    blockers: list[beadgraph.Bead] = [
        graph.beads[blocker] for blocker in sorted(graph.beads[str(run.bead)].blockers) if blocker in graph.beads
    ]
    proofs: dict[str, PackageRelease | None] = {
        bead.id: release_proof.recorded(run.journal_path.parent, bead.id)
        for bead in blockers
        if bead.closed and repository_of(graph, bead) != own
    }
    return {task: proof for task, proof in proofs.items() if proof is not None}


def _locked(tools: Tools, tree: Path) -> list[tuple[str, dict[str, JsonValue]]]:
    """Read every package each lock file of a worktree resolves.

    Returns:
        The lock file's path and the package's entry, one row per entry.

    """
    listed: str = tools.git(
        tree,
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", LOCK_FILE, f"**/{LOCK_FILE}"],
        stage=STAGE,
    ).stdout
    paths: list[str] = sorted({name for name in listed.split("\0") if name and (tree / name).is_file()})
    return [
        (path, json_object(entry))
        for path in paths
        for entry in check_type(
            tomllib.loads((tree / path).read_text(encoding="utf-8")).get("package", []),
            list[dict[str, object]],
        )
    ]


def _unmet(entry: dict[str, JsonValue], proof: PackageRelease) -> str | None:
    """Say why one locked package is not at least a proved release from a package index.

    Returns:
        The reason, or None when it is, or when it is another package.

    """
    if release_proof.normalized(str(entry.get("name"))) != proof["distribution"]:
        return None
    source: JsonValue = entry.get("source")
    if not isinstance(source, dict) or REGISTRY not in source:
        return f"comes from {source}, not from a package index"
    version: str = str(entry.get("version"))
    held, proved = release_proof.version_key(version), release_proof.version_key(proof["version"])
    return None if held is not None and proved is not None and held >= proved else f"is {version}"


def behind(tools: Tools, tree: Path, proofs: list[PackageRelease]) -> list[str]:
    """Name each locked package that is not at least its proved version, from a package index.

    Args:
        tools: The command boundary.
        tree: The worktree.
        proofs: The proved releases.

    Returns:
        One line per package and lock file.

    """
    locked: list[tuple[str, dict[str, JsonValue]]] = _locked(tools, tree) if proofs else []
    return [
        f"{path}: {proof['distribution']} {reason}; its proved version is {proof['version']}"
        for proof in proofs
        for path, entry in locked
        if (reason := _unmet(entry, proof)) is not None
    ]


def planned(run: StepRun) -> Completion:
    """Record the proved releases a Task depends on, and plan the upgrade when a lock file is behind one.

    Args:
        run: The step.

    Returns:
        The releases and the planned upgrade; empty when there are none.

    """
    proofs: list[PackageRelease] = releases(run)
    if not proofs:
        return Completion()
    recorded = value_artifact(AVAILABLE, [json_object(proof) for proof in proofs])
    if not behind(run.tools, workspace_of(run).tree, proofs):
        return Completion(artifacts=(recorded,))
    upgrade: NewStep = new_step(STAGE, "Use the proved versions of the packages this Task's producers released")
    return Completion(artifacts=(recorded,), add=(StepGroup((upgrade,)),))


def upgrade(run: StepRun) -> Completion:
    """Have the lock files upgraded to the proved versions, and check the result.

    Args:
        run: The ``build:package-upgrade`` step.

    Returns:
        The releases when every lock file has them, else one upgrade session and this check again.
        A further session runs while the packages still behind are fewer than, and among, those
        the last session was handed, up to ``build_rounds()`` sessions in a dispatch; a set that
        does not shrink holds the Task, naming each package's release Task, whose proved version
        the package index has to serve.

    """
    released: dict[str, PackageRelease] = _releasing(run)
    proofs: list[PackageRelease] = list(released.values())
    wrong: list[str] = behind(run.tools, workspace_of(run).tree, proofs)
    if not wrong:
        return Completion(artifacts=(value_artifact(AVAILABLE, [json_object(proof) for proof in proofs]),))
    sessions: int = count_in_dispatch(run, STAGE, WORK)
    handed: JsonValue = latest(run, BEHIND)
    earlier: set[str] = set(check_type(handed, list[str])) if sessions and isinstance(handed, list) else set()
    if sessions and (not set(wrong) < earlier or sessions >= build_rounds()):
        _held(run, wrong, released)
    planned: Completion = reasoned(
        run,
        UPGRADER,
        OutputContract(CONTRACTS / "build-implementation.schema.json", WORK),
        f"Move this repository to the proved versions of the packages its producers released: {'; '.join(wrong)}. "
        "In the folder of each named lock file run `uv lock --upgrade`, which moves every dependency to its latest "
        "release, and the project's own libraries to their latest Published version; the index credentials are the "
        "ones the repository's install task uses. "
        "Widen a constraint in pyproject.toml only when it excludes the proved version. Replace a path, git or "
        "editable source of a named package with the repository's package index. Never use a version that is not "
        "published",
        followups=(new_step(STAGE, "Check that the proved versions are used"),),
    )
    return Completion(artifacts=(value_artifact(BEHIND, list(wrong)), *planned.artifacts), add=planned.add)


def _held(run: StepRun, wrong: list[str], released: dict[str, PackageRelease]) -> NoReturn:
    """Hold the Task whose lock files stay behind the proved versions, naming each package's release Task.

    A package still behind after its session usually means the package index does not serve the
    proved version yet, which only its release can change.

    """
    owners: list[str] = [
        f"{proof['distribution']} {proof['version']} (released by {task})"
        for task, proof in released.items()
        if any(f" {proof['distribution']} " in f" {line}" for line in wrong)
    ]
    headline: str = (
        f"{run.bead} is stopped until its worktree changes: {'; '.join(wrong)}; the package index must serve "
        f"{', '.join(owners)}"
    )
    build_hooks.hold(run, "prerequisite-carried", StepError(STAGE, OTHER_CAUSE, tuple(wrong)), headline)


HANDLERS: Final = {STAGE: upgrade}
"""The build script keys this module handles."""
