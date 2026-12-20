"""Exact producer contracts for the dynamically loaded control drivers."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Protocol, runtime_checkable

from typeguard import CollectionCheckStrategy, check_type, typechecked

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "scripts"))
from driver_surface_types import CONTROL_REPO_ENV


@runtime_checkable
class StoryDeploy(Protocol):
    """Control storydeploy module surface consumed by the build's SSM check."""

    def build_parameter_wait(
        self,
        tree: Path,
        repository: str,
        assembly: Path | None,
        commands: list[str],
    ) -> Mapping[str, object] | None:
        """Name the SSM parameters a Task's build waits for."""
        ...


class DriverOperationError(RuntimeError):
    """A driver operation the plugin called failed in its own work."""


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def driver_module(name: str) -> ModuleType:
    """Load the configured control repository's named driver module.

    Returns:
        The imported module.

    """
    directory = Path(os.environ[CONTROL_REPO_ENV]) / "ops" / "sdlc-automation"
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    return importlib.import_module(name)


@typechecked(collection_check_strategy=CollectionCheckStrategy.ALL_ITEMS)
def build_parameter_wait(
    tree: Path,
    repository: str,
    assembly: Path | None,
    commands: list[str],
) -> Mapping[str, object] | None:
    """Return the producer's answer to which SSM parameters a Task's build waits for.

    Args:
        tree: The Task's worktree.
        repository: Its repository's name.
        assembly: The synthesized assembly of the tree's root CDK app; None when it has none.
        commands: The deploy commands of a tree without a root CDK app.

    Returns:
        None when the build waits for nothing; otherwise the wait, unvalidated.

    Raises:
        DriverOperationError: AWS dev, the matrix, a producer's develop branch or a dry run could not be read.

    """
    module: ModuleType = driver_module("storydeploy")
    failure: type[RuntimeError] = check_type(_attribute(module, "StoryDeployError"), type[RuntimeError])
    operation: Callable[[Path, str, Path | None, list[str]], Mapping[str, object] | None] = check_type(
        _attribute(module, "build_parameter_wait"),
        Callable[[Path, str, Path | None, list[str]], Mapping[str, object] | None],
    )
    try:
        return operation(tree, repository, assembly, commands)
    except failure as error:
        message: str = f"the SSM check of {tree} could not run: {error}"
        raise DriverOperationError(message) from error


def _attribute(module: ModuleType, name: str) -> object:
    """Read one contract name from the producer module.

    Returns:
        The module's value for ``name``.

    Raises:
        TypeError: The module does not define ``name``.

    """
    if not hasattr(module, name):
        message: str = f"{module.__file__} does not provide the contract name {name}"
        raise TypeError(message)
    value: object = getattr(module, name)
    return value
