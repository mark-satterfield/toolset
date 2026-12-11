"""Read the task names a repository's Taskfile declares, with the Task CLI.

A repository's ``Taskfile.yml`` is the one source of how it is tested, deployed and published:
the pipeline runs the standard tasks ``test``, ``deploy`` and ``publish`` in it, and a repository
publishes a package exactly when its Taskfile declares ``publish``. The names come from
``task --list-all --json``, never from reading the YAML here.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed Task and Git argv without a shell.
from typing import TYPE_CHECKING, Final

from typeguard import check_type

if TYPE_CHECKING:
    from pathlib import Path

TEST: Final = "test"
"""The task that runs a repository's tests."""
DEPLOY: Final = "deploy"
"""The task that deploys a repository with no CDK app at its root."""
PUBLISH: Final = "publish"
"""The task that publishes a repository's package; declaring it is what makes the repository publish one."""
COVERAGE: Final = "coverage"
"""The task that runs a repository's whole unit suite with coverage and writes its coverage report; optional:
the build measures coverage only when a repository declares it."""
DEPLOYMENT_TESTS: Final = "test:deployment"
"""The task that runs a repository's deployment validation tests against a deployment of it; optional: the
deploy runs them only when a repository declares it."""
TASKFILES: Final = (
    "Taskfile.yml",
    "taskfile.yml",
    "Taskfile.yaml",
    "taskfile.yaml",
    "Taskfile.dist.yml",
    "taskfile.dist.yml",
    "Taskfile.dist.yaml",
    "taskfile.dist.yaml",
)
"""The file names the Task CLI takes as a directory's Taskfile, in the order it looks for them."""
INTEGRATION_REF: Final = "refs/remotes/origin/develop"
"""The integration branch whose Taskfile says what a repository publishes."""
TIMEOUT: Final = 120.0
"""Seconds one Task or Git command may take."""


class TaskfileError(RuntimeError):
    """The Task CLI or Git could not read a repository's Taskfile."""


def _run(argv: list[str], cwd: Path, given: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run one fixed command once.

    Returns:
        The completed command, whatever its exit status.

    Raises:
        TaskfileError: The program is not installed or the command timed out.

    """
    program: str | None = shutil.which(argv[0])
    if program is None:
        message: str = f"`{argv[0]}` is not installed"
        raise TaskfileError(message)
    try:
        return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - Resolved executable and separate argv.
            [program, *argv[1:]],
            cwd=cwd,
            input=given,
            capture_output=True,
            text=True,
            check=False,
            timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        message = f"`{' '.join(argv)}` in {cwd} took longer than {TIMEOUT:.0f} seconds"
        raise TaskfileError(message) from error


def _committed(repository: Path, revision: str) -> str | None:
    """Read the Taskfile a revision holds at its root.

    Returns:
        Its text; None when the revision does not exist or holds no Taskfile.

    Raises:
        TaskfileError: Git could not show the Taskfile the revision lists.

    """
    listed = _run(["git", "ls-tree", "--name-only", revision], repository)
    if listed.returncode != 0:
        return None
    held: set[str] = set(listed.stdout.splitlines())
    name: str | None = next((name for name in TASKFILES if name in held), None)
    if name is None:
        return None
    shown = _run(["git", "show", f"{revision}:{name}"], repository)
    if shown.returncode != 0:
        message: str = f"git could not show {revision}:{name} in {repository}: {shown.stderr.strip()}"
        raise TaskfileError(message)
    return shown.stdout


def declared_tasks(repository: Path, revision: str | None = None) -> frozenset[str]:
    """Name every task a repository's root Taskfile declares, included Taskfiles' tasks with their namespace.

    Args:
        repository: The repository's folder.
        revision: The git revision to read the Taskfile from; None reads the folder's own files.

    Returns:
        The task names; none when there is no Taskfile.

    Raises:
        TaskfileError: The Task CLI could not list the tasks, or git could not read the revision.

    """
    if revision is None:
        found: Path | None = next((repository / name for name in TASKFILES if (repository / name).is_file()), None)
        if found is None:
            return frozenset()
        listed = _run(["task", "--taskfile", str(found), "--list-all", "--json"], repository)
        source: str = str(found)
    else:
        text: str | None = _committed(repository, revision)
        if text is None:
            return frozenset()
        listed = _run(["task", "--taskfile", "-", "--list-all", "--json"], repository, text)
        source = f"{revision} of {repository}"
    if listed.returncode != 0:
        why: str = listed.stderr.strip()[-600:]
        message: str = f"`task --list-all --json` could not read the Taskfile of {source}: {why}"
        raise TaskfileError(message)
    tasks = check_type(json.loads(listed.stdout).get("tasks") or [], list[dict[str, object]])
    return frozenset(check_type(task["task"], str) for task in tasks)


def publishes(repository: Path) -> bool:
    """Tell whether a repository publishes a package: its integration branch's Taskfile declares ``publish``.

    Returns:
        True when it does.

    """
    return PUBLISH in declared_tasks(repository, INTEGRATION_REF)
