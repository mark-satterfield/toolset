#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.14"
# dependencies = [
#   "ruamel.yaml>=0.18", "pyyaml>=6", "tomlkit>=0.13", "jsonschema>=4.18", "typeguard>=4.4", "packaging>=24",
# ]
# ///
"""polyrepo — live facts about the project's repositories, and the manifest kept true to them.

The repository folders and GitHub are the source of truth. Every fact this tool reports about
a repo (branch, uncommitted files, last commit, main against origin/main, GitHub state) is read
live from git and GitHub on each call, a repository's name included: a manifest entry records
GitHub's id of the repository, never its name, so a rename on GitHub leaves the record true. A
repository belongs to the project when the manifest records it or its clone is under the root.
The manifest contributes only what neither holds: tiers, groups and deprecation dates.
`reconcile` compares disk, GitHub and the manifest, and `reconcile --fix` repairs every
mechanical finding: it rewrites the manifest, pushes, creates or renames the GitHub repo so
local and GitHub move together. The manifest keeps
no `owns`, `purpose`, `purpose_head`, `role` or `remote_url`; its next write drops them.

Settings come from `.polyrepo/config.yaml`, found in this order: `--config`, `$POLYREPO_CONFIG`,
the nearest `.polyrepo/config.yaml` above the working directory, `$ATW_CONTROL_REPO/.polyrepo/`.
The repository root is the environment variable the config names in `root_env`.

Usage:
  polyrepo.py reconcile [--fix] [--dry-run] [--no-fetch]
  polyrepo.py status [repo ...] [--no-fetch]
  polyrepo.py list [--group G] [--lifecycle L] [--space S] [--include-inactive]
  polyrepo.py search attr=value [attr~regex ...] [--fetch] [--include-inactive]
  polyrepo.py inventory [--all] [--no-fetch] [--name N] [--include-inactive]
  polyrepo.py grep <pattern> [--space S] [--repo R ...] [-i] [-l] [-F] [-w] [--glob G ...]
  polyrepo.py tech-stacks [--repo R ...] [--space S] [--summary]
  polyrepo.py rebase <repo ...|--all>
  polyrepo.py sweep-branches [--repo R ...] [--space S] [--dry-run] [--no-fetch]
  polyrepo.py create <name> --space S [--template T] [--tier product|tooling] [--dry-run]
  polyrepo.py rename <repo> [<new-name>] [--also R ...] [--dry-run] [--skip-repo R ...] [--trailer TEXT]
                     [--pr-footer TEXT]
  polyrepo.py deprecate <repo> [--dry-run]
  polyrepo.py agents-sync [--check] [--dry-run] [--repo R ...] [--space S] [--trailer TEXT]
  polyrepo.py hooks-sync [--check] [--dry-run] [--repo R ...] [--space S] [--trailer TEXT]
  polyrepo.py checks-sync [--check] [--dry-run] [--repo R ...] [--space S] [--trailer TEXT]
  polyrepo.py gitnexus-sync [--check] [--dry-run] [--repo R ...] [--space S]
  polyrepo.py tooling-sync [--check] [--dry-run] [--repo R ...] [--space S] [--trailer TEXT]
  polyrepo.py versions-resolve [--dry-run]
  polyrepo.py versions-sync [--check] [--dry-run] [--repo R ...] [--trailer TEXT] [--pr-footer TEXT]
  polyrepo.py versions-update [--trailer TEXT] [--pr-footer TEXT]
  polyrepo.py versions-list
  polyrepo.py versions-tools [--check]
  polyrepo.py naming <name>
  polyrepo.py tier <path>
  polyrepo.py tiers
  polyrepo.py set-tier <repo> product|tooling
  polyrepo.py templates-check [--compare-only]
  polyrepo.py beads-setup [repo ...] [--space S] [--all] [--check] [--dry-run] [--trailer TEXT]
  polyrepo.py beads-fleet [--fix]
  polyrepo.py environment [repo ...] [--space S] [--fix]
  polyrepo.py python-names [repo ...] [--space S]
  polyrepo.py deprecated-prs [--fix]
  polyrepo.py archive-due [--dry-run]
  polyrepo.py doctor [--fix]
  polyrepo.py commit --message TEXT

A command that changes the steward's own files (manifest, knowledge store) commits and pushes
them itself, on the default branch of the repo that holds them, with a message that says what
changed; `commit` does the same after a hand edit. A line in the environment variable
POLYREPO_COMMIT_TRAILER ends the message of every commit the tool makes.

The tiers are defined in the project's root AGENTS.md ("Code quality"). The manifest records, for
every repository, whether it holds product code: `product` (its product files are tier 1:
worktrees and a pull request) or `tooling` (the repository is tier 2 throughout). `tier <path>`
says which the repository containing a path is. `agents-sync` writes AGENTS.md, which is tier 2 in
every repository, so it commits on `main` whatever the repository's recorded tier. The five syncs
(`agents-sync`, `hooks-sync`, `checks-sync`, `gitnexus-sync`, `tooling-sync`) commit on `main` and
push; a repository whose primary tree is on the integration branch (`product_branch_policy`) takes the
sync on `main` in a temporary worktree outside the repository and on that branch in the primary tree,
only the synced paths, each pushed directly (branch_landing.py). `rename` lands the renamed
repository's `.beads/config.yaml` the same way.

Every command takes --json (one JSON object on stdout) and --no-cache (ignore the fetch and
GitHub-listing freshness window). Exit status: 0 success, 1 findings remain (reconcile, a
repo left out of date by agents-sync or rebase, a template that lags or does not build), 2 usage or environment
error. grep follows rg: 0 matches, 1 no match, 2 error.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import datetime as dt
import fnmatch
import functools
import hashlib
import itertools
import json
import operator
import os
import re
import shlex
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - the tool runs git, gh and bd with list argv and no shell
import sys
import tempfile
import time
from collections.abc import (
    Callable,  # ruff: ignore[typing-only-standard-library-import] - typing.get_type_hints resolves Finding.action at runtime
)
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "pipeline-contracts" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "resource-naming" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "artifact-handoff" / "scripts"))
sys.path.append(str(Path(__file__).resolve().parents[3] / "scripts" / "portfolio"))
from branch_landing import Landing, hooks_config, land, worktree_on
from branch_landing import done as landed
from branch_sweep import Branch, RepoSweep, outcome, sweep_all
from checks_sync import (
    CHECKS_JSON,
    RUNNER_MARK,
    ChecksSpec,
    ChecksSpecError,
    FileChange,
    RepoPlan,
    apply_changes,
    plan_repository,
    restore_changes,
)
from checks_sync import load_spec as load_checks_spec
from control_pointers import ControlPointerError, Pointer
from control_pointers import environment as control_pointer_environment
from control_pointers import patterns as control_pointer_patterns
from control_pointers import scan as control_pointer_scan
from declaredtasks import TaskfileError, publishes
from driver_surface_types import CONTROL_REPO_ENV
from fleet_versions import FleetScanError, RepoVersions
from fleet_versions import scan_repo as scan_versions
from gitnexus_setup import (
    GitHookSpec,
    GitNexusSetupError,
    GroupPlan,
    apply_group,
    enqueue_reindex,
    group_members,
    group_path,
    hook_current,
    install_hook,
    load_git_hook,
    plan_group,
    read_group_name,
    remove_index,
    sync_group,
)
from name_sweep import (
    PYPROJECT,
    SRC_FOLDER,
    NameChange,
    NameSweepError,
    SweepTarget,
    adjust_pyproject,
    apply_moves,
    build_rules,
    change_label,
    normalize,
    plan_changes,
    planned_moves,
    project_folders,
    python_problems,
    read_facts,
    sweep_repo,
)
from naming_command import (
    KIND_REPOSITORY_DEPRECATED,
    PROJECT_REPOSITORY_KINDS,
    ROLE_DOMAIN,
    ROLE_ORIGINAL_NAME,
    ROLE_PROJECT,
    ROLE_TYPE,
    NamingCommandError,
    RepositoryCheck,
    check_repository,
    convert_repository,
    deprecated_repository_name,
    login_shell_value,
    repository_names,
    type_problem,
)
from technology_scan import RepoScan, scan_markdown, scan_repository, summarize, summary_markdown
from tooling_sync import Copy, ToolingSpec, ToolingSyncError
from tooling_sync import apply as apply_tooling
from tooling_sync import copy_of as tooling_copy_of
from tooling_sync import load_spec as load_tooling_spec
from tooling_sync import plan as plan_tooling
from versions_families import lock_commands as family_locks
from versions_families import plan_families
from versions_resolve import Resolution, VersionsResolveError
from versions_resolve import resolve as resolve_versions
from versions_spec import VersionsSpec, VersionsSpecError
from versions_spec import load_spec as load_versions_spec
from versions_spec import read_document as read_versions_document
from versions_spec import write_document as write_versions_document
from versions_sync import PRODUCT as VERSIONS_PRODUCT
from versions_sync import Finding as VersionsFinding
from versions_sync import (
    VersionsSyncError,
    central_findings,
    hook_revs,
    plan_part_a,
    plan_part_b,
    runtime_literals,
    update_revs,
)
from versions_sync import lock_commands as python_node_locks
from versions_tools import tool_states

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from branch_landing import RunMode, TreeFn
    from name_sweep import FileEdit, FileMove, Rule
    from naming_command import RepositoryNames

GIT_TIMEOUT = 60
FETCH_TIMEOUT = 45
WORKERS = 16
LIFECYCLES_INACTIVE = ("deprecated", "archived")
RETIRED_FIELDS = (
    "owns", "purpose", "purpose_head", "role", "owner", "language", "notes", "default_branch", "remote_url",
)  # fmt: skip
ENTRY_ID = "id"
ENTRY_NAME = "name"
RETIRED_SECTIONS = ("conventions", "ownership", "relationships")
RETIRED_PROJECT_FIELDS = ("purpose", "owners")
ENTRY_LISTS = ("repos", "deprecations")
WORKTREES_LINE = ".worktrees/"
OPEN_ITEM_SECTIONS = ("drift_log", "open_questions")
PLUGIN_ROOT = Path(__file__).resolve().parents[3]
FILES_SHOWN = 5
EXIT_USAGE = 2
TIER_PRODUCT = "product"
TIER_TOOLING = "tooling"
TIERS = (TIER_PRODUCT, TIER_TOOLING)
COMMIT_TRAILER_ENV = "POLYREPO_COMMIT_TRAILER"


class PolyrepoError(Exception):
    """An environment or usage error the tool cannot work around."""


class GhRepo(TypedDict):
    """One GitHub repository of the owner, as the tool records it; `id` is GitHub's node id, which a rename keeps."""

    id: str
    name: str
    archived: bool
    pushed_at: str | None
    url: str | None
    visibility: str | None


type PrCloseStatus = Literal["planned", "closed", "failed"]


class EnvResult(TypedDict):
    """What setting up a repo's environment did, and the problems that remain."""

    steps: list[str]
    problems: list[str]


@dataclasses.dataclass(frozen=True, slots=True)
class PullRequest:
    """One open pull request, as gh reports it."""

    repo: str
    number: int
    title: str
    url: str


@dataclasses.dataclass(frozen=True, slots=True)
class Worktree:
    """One linked worktree of a clone."""

    path: Path
    locked: bool
    prunable: bool


@dataclasses.dataclass(frozen=True, slots=True)
class TemplateComparison:
    """One repo's files compared with its template's render: (state, repo commit time) by path."""

    repo: str
    files: dict[str, tuple[str, int | None]]
    error: str | None


class TemplateFileRow(TypedDict):
    """How one template file compares across the repos built from the template."""

    file: str
    same: int
    missing: list[str]
    repo_newer: list[str]
    template_newer: list[str]


class TemplateMember(TypedDict):
    """A repo built from a template, and how that was decided."""

    repo: str
    matched_by: str


class RenderError(TypedDict):
    """A repo the template could not be rendered for."""

    repo: str
    error: str


class TemplateReport(TypedDict):
    """The templates-check result for one template."""

    template: str
    repos: list[TemplateMember]
    render_errors: list[RenderError]
    files: list[TemplateFileRow]
    lags: bool


class TemplateBuild(TypedDict):
    """A template rendered as `create` renders a new repo, committed through its hook and tested."""

    template: str
    repo: str | None
    steps: list[str]
    problems: list[str]


class KindWithoutTemplate(TypedDict):
    """A repo kind no template builds, and its repos."""

    kind: str
    repos: list[str]


class DoctorFinding(TypedDict):
    """One problem the doctor reports."""

    check: str
    subject: str
    kind: str
    detail: str


def _opt_str(value: object, what: str) -> str | None:
    """Narrow an optional string read from external data.

    Returns:
        The string, or None.

    Raises:
        PolyrepoError: when the value is neither a string nor None.

    """
    if value is None or isinstance(value, str):
        return value
    msg = f"{what} is {type(value).__name__}, not a string"
    raise PolyrepoError(msg)


def _map(value: object, what: str) -> dict[str, object]:
    """Narrow a record value to a string-keyed mapping.

    Returns:
        A dict with the value's string keys.

    Raises:
        PolyrepoError: when the value is not a mapping.

    """
    if not isinstance(value, dict):
        msg = f"{what} is {type(value).__name__}, not a mapping"
        raise PolyrepoError(msg)
    pairs: list[tuple[object, object]] = list(value.items())
    return {k: v for k, v in pairs if isinstance(k, str)}


def _seq(value: object, what: str) -> list[object]:
    """Narrow a record value to a list.

    Returns:
        A list of the value's items.

    Raises:
        PolyrepoError: when the value is not a list or tuple.

    """
    if not isinstance(value, (list, tuple)):
        msg = f"{what} is {type(value).__name__}, not a list"
        raise PolyrepoError(msg)
    items: list[object] = list(value)
    return items


def _strs(value: object, what: str) -> list[str]:
    """Narrow a record value to a list of strings.

    Returns:
        The strings.

    Raises:
        PolyrepoError: when the value is not a list of strings.

    """
    out: list[str] = []
    for item in _seq(value, what):
        if not isinstance(item, str):
            msg = f"{what} holds {type(item).__name__}, not a string"
            raise PolyrepoError(msg)
        out.append(item)
    return out


def _str(value: object, what: str) -> str:
    """Narrow a record value to a string.

    Returns:
        The string.

    Raises:
        PolyrepoError: when the value is not a string.

    """
    if not isinstance(value, str):
        msg = f"{what} is {type(value).__name__}, not a string"
        raise PolyrepoError(msg)
    return value


def _int(value: object, what: str) -> int:
    """Narrow a record value to an int.

    Returns:
        The integer.

    Raises:
        PolyrepoError: when the value is not an int.

    """
    if not isinstance(value, int) or isinstance(value, bool):
        msg = f"{what} is {type(value).__name__}, not an int"
        raise PolyrepoError(msg)
    return value


def parse_pull_request(value: object, repo: str, what: str) -> PullRequest:
    """Validate one pull request entry from gh's JSON; a malformed entry raises PolyrepoError.

    Returns:
        The pull request.

    """
    pr = _map(value, f"{what} entry")
    return PullRequest(
        repo=repo,
        number=_int(pr.get("number"), f"{what} number"),
        title=_str(pr.get("title"), f"{what} title"),
        url=_str(pr.get("url"), f"{what} url"),
    )


def parse_gh_repo(value: object) -> GhRepo:
    """Validate one cached GitHub repo record.

    Returns:
        The record.

    Raises:
        PolyrepoError: when the record is not a mapping or a field has the wrong type.

    """
    if not isinstance(value, dict):
        msg = f"GitHub record {value!r} is not a mapping"
        raise PolyrepoError(msg)
    rid: object = value.get("id")
    name: object = value.get("name")
    archived: object = value.get("archived", False)
    if not isinstance(rid, str) or not isinstance(name, str) or not isinstance(archived, bool):
        msg = f"GitHub record {value!r} lacks a string id, a string name or a boolean archived"
        raise PolyrepoError(msg)
    return GhRepo(
        id=rid,
        name=name,
        archived=archived,
        pushed_at=_opt_str(value.get("pushed_at"), "GitHub pushed_at"),
        url=_opt_str(value.get("url"), "GitHub url"),
        visibility=_opt_str(value.get("visibility"), "GitHub visibility"),
    )


# --------------------------------------------------------------------------------------------
# process helpers


def run(
    argv: list[str],
    cwd: Path | None = None,
    timeout: int = GIT_TIMEOUT,
    env: dict[str, str | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command with captured text output and no shell.

    `env` overrides variables of the inherited environment; a value of None removes one.

    Returns:
        The completed process; a timeout comes back as returncode 124.

    """
    base: dict[str, str] = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for k, v in (env or {}).items():
        if v is None:
            base.pop(k, None)
        else:
            base[k] = v
    try:
        return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - list argv built by this tool, no shell
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=base,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"timed out after {timeout}s")


def git(
    repo: Path,
    *args: str,
    timeout: int = GIT_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    """Run git in a repository.

    Returns:
        The completed process.

    """
    return run(["git", "-C", str(repo), *args], timeout=timeout)


def git_out(repo: Path, *args: str) -> str | None:
    """Run git and return stripped stdout, or None when git fails.

    Returns:
        The stripped output, or None.

    """
    cp = git(repo, *args)
    return cp.stdout.strip() if cp.returncode == 0 else None


def _last_line(cp: subprocess.CompletedProcess[str]) -> str:
    lines = (cp.stderr or cp.stdout or "").strip().splitlines()
    return lines[-1] if lines else f"exit {cp.returncode}"


def expand_env(text: str, extra: dict[str, str] | None = None) -> str:
    """Replace $VAR and ${VAR} with the environment's values; unknown names are left as written.

    Returns:
        The expanded text.

    """
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT), **(extra or {})}
    return re.sub(
        r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?",
        lambda m: env.get(m.group(1), m.group(0)),
        text,
    )


def fetch_origin(repo: Path) -> str | None:
    """Fetch origin, pruning deleted branches.

    Returns:
        None on success, else the last line of git's error.

    """
    cp = git(repo, "fetch", "--quiet", "--prune", "origin", timeout=FETCH_TIMEOUT)
    return None if cp.returncode == 0 else _last_line(cp)


def main_vs_origin(
    repo: Path,
    branch: str,
) -> tuple[str | None, str | None, int | None, int | None]:
    """Compare a local branch with its origin copy, as last fetched.

    Returns:
        (branch sha, origin/branch sha, commits ahead, commits behind); the counts are None
        unless both branches exist.

    """
    main = git_out(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}")
    om = git_out(repo, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")
    if not main or not om:
        return main, om, None, None
    counts = git_out(
        repo,
        "rev-list",
        "--left-right",
        "--count",
        f"refs/heads/{branch}...refs/remotes/origin/{branch}",
    )
    if not counts:
        return main, om, None, None
    a, b = counts.split()
    return main, om, int(a), int(b)


# --------------------------------------------------------------------------------------------
# configuration


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


@dataclasses.dataclass
class Config:
    """Project settings resolved from `.polyrepo/config.yaml` and the environment."""

    file: Path
    root: Path
    manifest: Path
    knowledge: Path
    owner: str
    default_branch: str
    max_depth: int
    exclude_dirs: set[str]
    exclude_names: set[str]
    ttl: int
    integration_branch: str | None = None
    raw: dict[str, object] = dataclasses.field(default_factory=dict)
    changes: list[str] = dataclasses.field(default_factory=list)
    change_lines: list[str] = dataclasses.field(default_factory=list)
    checks_cache: dict[str, RepositoryCheck] = dataclasses.field(default_factory=dict)
    names_cache: dict[str, RepositoryNames | None] = dataclasses.field(default_factory=dict)
    env_folders: dict[str, Path] = dataclasses.field(default_factory=dict)

    def check(self, name: str) -> RepositoryCheck:
        """Return what the naming command answers for a repository name, asked once per name and run.

        Returns:
            Whether the name is valid, the repository kind it matched and its tokens.

        Raises:
            PolyrepoError: when no naming command is configured or it does not answer.

        """
        if name not in self.checks_cache:
            try:
                self.checks_cache[name] = check_repository(name)
            except NamingCommandError as exc:
                raise PolyrepoError(str(exc)) from exc
        return self.checks_cache[name]

    @staticmethod
    def deprecated_name(name: str) -> str:
        """Return the name the naming command gives a repository when it is deprecated.

        Returns:
            The deprecated repository name.

        Raises:
            PolyrepoError: when the naming command gives the name none.

        """
        try:
            return deprecated_repository_name(name)
        except NamingCommandError as exc:
            raise PolyrepoError(str(exc)) from exc

    def deprecated_base(self, name: str) -> str:
        """Return the name a deprecated repository name was made from, as the naming command reads it.

        Returns:
            The original name the deprecated name holds; any other name unchanged.

        """
        check = self.check(name)
        if check.kind == KIND_REPOSITORY_DEPRECATED:
            return check.tokens.get(ROLE_ORIGINAL_NAME, name)
        return name

    def _placement(self) -> dict[str, object]:
        """Return the config's `placement` section.

        Returns:
            The section; empty when the config has none.

        """
        return _map(self.raw.get("placement") or {}, "config placement")

    def placement_folder(self, space: str, name: str) -> str:
        """Return the folder inside an app space where a repository of this name is placed.

        A space the config's `placement.by_type` lists places each repository one folder deeper,
        in the folder its type (the type token the naming command reads in its name) maps to.
        Every other space holds its repositories directly, and so does a by-type space for a name
        whose type it maps no folder to; `placement_missing` reports that missing entry.

        Args:
            space: The app space.
            name: The repository name; of a deprecated repository, the name it was made from.

        Returns:
            The folder, empty when the space holds the repository directly.

        """
        folders = self._by_type_folders(space)
        if folders is None:
            return ""
        repo_type = self.repository_type(name)
        folder = folders.get(repo_type) if repo_type is not None else None
        return folder if isinstance(folder, str) else ""

    def placement_missing(self, space: str, name: str) -> str | None:
        """Report the config entry a by-type space lacks for this name's type.

        Args:
            space: The app space.
            name: The repository name; of a deprecated repository, the name it was made from.

        Returns:
            The missing entry, stated with the fix; None when the space holds its repositories
            directly or the config maps a folder to the name's type.

        """
        folders = self._by_type_folders(space)
        if folders is None:
            return None
        repo_type = self.repository_type(name)
        if repo_type is None:
            return (
                f"the naming command reads no repository type in {name}, so config placement.by_type.{space} "
                f"places it directly in space {space}"
            )
        folder = folders.get(repo_type)
        if isinstance(folder, str) and folder:
            return None
        return (
            f"config placement.by_type.{space} has no entry for the type {repo_type!r} of {name} "
            f"(it maps the types {', '.join(folders)}), so {name} is placed directly in space {space}; "
            "add the entry to place it in a folder"
        )

    def _by_type_folders(self, space: str) -> dict[str, object] | None:
        """Return the folder each type maps to in a by-type space.

        Returns:
            The space's `placement.by_type` entries; None when the space is not by type.

        """
        by_type = _map(self._placement().get("by_type") or {}, "config placement.by_type")
        if space not in by_type:
            return None
        return dict(_map(by_type[space], f"config placement.by_type.{space}"))

    def _outside_root(self) -> dict[str, object]:
        """Return the config's `placement.outside_root`: each repository type placed outside the root.

        Returns:
            The environment variable naming the folder, by repository type; empty when none is.

        """
        return dict(_map(self._placement().get("outside_root") or {}, "config placement.outside_root"))

    def env_folder(self, env_name: str, setting: str) -> Path:
        """Return the folder an environment variable names, resolved once per variable and run.

        Returns:
            The folder (`env_folder`).

        """
        if env_name not in self.env_folders:
            self.env_folders[env_name] = env_folder(env_name, setting)
        return self.env_folders[env_name]

    def outside_root_folder(self, name: str) -> Path | None:
        """Return the folder outside the repository root a repository of this name sits in directly.

        The config's `placement.outside_root` maps a repository type to the environment variable
        that names the folder. A repository of that type (the type token the naming command reads
        in its name, or in the name a deprecated name was made from) is placed directly in that
        folder, with no app space folder.

        The refusal of `env_folder` propagates for a variable that names no folder.

        Returns:
            The folder; None when the config places the name under the root.

        """
        repo_type = self.repository_type(self.deprecated_base(name))
        env_name = self._outside_root().get(repo_type) if repo_type is not None else None
        if not isinstance(env_name, str) or not env_name:
            return None
        return self.env_folder(env_name, f"config placement.outside_root.{repo_type}")

    def outside_root_folders(self) -> list[Path]:
        """Return every folder outside the root that the config places a repository type in.

        Returns:
            The distinct folders, in config order.

        """
        return list(
            dict.fromkeys(
                self.env_folder(str(env_name), f"config placement.outside_root.{repo_type}")
                for repo_type, env_name in self._outside_root().items()
            ),
        )

    def placed_outside_root(self, path: Path) -> bool:
        """Tell whether a clone path is where the config places its name outside the root.

        Returns:
            True when the path sits directly in the outside-root folder of its name's type.

        """
        folder = self.outside_root_folder(path.name)
        return folder is not None and path.resolve().parent == folder

    def repository_type(self, name: str) -> str | None:
        """Return the type the naming command reads in a repository name, asked once per name and run.

        Returns:
            The type token (for example `service`, `lib` or `tests`) when the naming command reads
            the name as a repository of a project; None for any other name.

        """
        check = self.check(name)
        return check.tokens.get(ROLE_TYPE) if check.kind in PROJECT_REPOSITORY_KINDS else None

    def repository_names(self, name: str) -> RepositoryNames | None:
        """Return the names the naming command gives a repository name, asked once per name and run.

        Returns:
            Its stack, stack file and Python names; None when the naming command reads the name as
            no repository that holds a stack.

        Raises:
            PolyrepoError: when no naming command is configured or it does not answer.

        """
        if name not in self.names_cache:
            try:
                self.names_cache[name] = repository_names(name)
            except NamingCommandError as exc:
                raise PolyrepoError(str(exc)) from exc
        return self.names_cache[name]

    def archive_after_days(self) -> int:
        """Return the days from deprecating to archiving a repo (config `deprecation.archive_after_days`).

        Returns:
            The number of days.

        Raises:
            PolyrepoError: when the config does not state a positive number of days.

        """
        days = _map(self.raw.get("deprecation") or {}, "config deprecation").get("archive_after_days")
        if not isinstance(days, int) or isinstance(days, bool) or days < 1:
            msg = "config deprecation.archive_after_days does not state a positive number of days"
            raise PolyrepoError(msg)
        return days

    def setting_path(self, section: str, key: str, default: str) -> Path:
        """Resolve a path setting, relative to the config file's folder.

        Returns:
            The absolute path.

        """
        rel = _map(self.raw.get(section) or {}, f"config {section}").get(key) or default
        return (self.file.parent / str(rel)).resolve()

    def is_valid_name(self, name: str) -> bool:
        """Tell whether the naming command accepts a name as a repository name of any kind.

        Returns:
            True when the name is valid.

        """
        return self.check(name).valid

    def is_application_name(self, name: str) -> bool:
        """Tell whether the naming command reads a name as a repository of a project.

        Returns:
            True when the name matched the `repository` kind (project, domain, type) or the
            `repository-tests` kind (project, the type `tests`).

        """
        return self.check(name).kind in PROJECT_REPOSITORY_KINDS

    def naming_problem(self, name: str) -> str:
        """Say why the naming command refuses a name, or which kind it read instead of a project repository.

        Returns:
            The naming command's violations, or the kind the name matched.

        """
        check = self.check(name)
        if not check.valid:
            return check.problem or "the naming command refuses it"
        return f"the naming command reads it as a {check.kind} name, not a repository of a project"

    def is_deprecated_name(self, name: str) -> bool:
        """Tell whether the naming command reads a repo name as a deprecated repository name.

        Returns:
            True when the name matched the deprecated repository kind.

        """
        return self.check(name).kind == KIND_REPOSITORY_DEPRECATED

    def expected_space(self, name: str) -> str:
        """Return the app space a repo of this name lives in; a deprecated repo keeps its space.

        The space is the folder under the root named by the first hyphen-separated part of the
        name (of a deprecated name, of the name the naming command reads it was made from), or the
        folder the config's `placement.spaces` maps that part to, compared without case.

        Returns:
            The space name.

        """
        base = self.deprecated_base(name)
        token = base.partition("-")[0]
        spaces = _map(self._placement().get("spaces") or {}, "config placement.spaces")
        mapped = next((v for k, v in spaces.items() if k.lower() == token.lower()), None)
        return mapped if isinstance(mapped, str) and mapped else token

    def github_url(self, name: str) -> str:
        """Return the canonical clone URL for a repo name.

        Returns:
            The https URL ending in .git.

        """
        return f"https://github.com/{self.owner}/{name}.git"


def find_config(explicit: str | None) -> Path:
    """Locate the config file.

    Returns:
        The config path.

    Raises:
        PolyrepoError: when no config file can be found.

    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("POLYREPO_CONFIG"):
        candidates.append(Path(os.environ["POLYREPO_CONFIG"]))
    here = Path.cwd().resolve()
    candidates.extend(d / ".polyrepo" / "config.yaml" for d in (here, *here.parents))
    if os.environ.get(CONTROL_REPO_ENV):
        candidates.append(
            Path(os.environ[CONTROL_REPO_ENV]) / ".polyrepo" / "config.yaml",
        )
    for c in candidates:
        if c.is_file():
            return c.resolve()
    msg = "no .polyrepo/config.yaml found (pass --config or set POLYREPO_CONFIG)"
    raise PolyrepoError(msg)


def env_folder(env_name: str, setting: str) -> Path:
    """Resolve the folder an environment variable names, from this process's environment or the login shell's.

    Args:
        env_name: The variable's name.
        setting: The config setting that names the variable, for the error.

    Returns:
        The folder, resolved.

    Raises:
        PolyrepoError: when the variable is set neither in this process's environment nor in the
            login shell's, or does not name a folder.

    """
    try:
        value = os.environ.get(env_name, "").strip() or login_shell_value(env_name)
    except ValueError as exc:
        msg = f"{setting}: {exc}"
        raise PolyrepoError(msg) from exc
    if not value:
        msg = f"environment variable {env_name!r} ({setting}) is not set"
        raise PolyrepoError(msg)
    folder = Path(value).expanduser().resolve()
    if not folder.is_dir():
        msg = f"${env_name} = {folder} is not a folder"
        raise PolyrepoError(msg)
    return folder


def load_config(explicit: str | None) -> Config:
    """Load and resolve the project settings.

    The refusal of `env_folder` propagates when the root environment variable (config
    `root_env`) names no folder.

    Returns:
        The resolved Config.

    """
    f = find_config(explicit)
    raw = YAML(typ="safe").load(f.read_text()) or {}
    root = env_folder(str(raw.get("root_env", "")), "config root_env")
    default_branch = raw.get("default_branch", "main")
    policy = _branch_policy(raw, default_branch)
    return Config(
        file=f,
        root=root,
        manifest=f.parent / raw.get("manifest", "manifest.yaml"),
        knowledge=f.parent / raw.get("knowledge", "knowledge.yaml"),
        owner=raw["github_owner"],
        default_branch=default_branch,
        max_depth=int(raw.get("max_depth", 4)),
        exclude_dirs=set((raw.get("exclude") or {}).get("dirs") or []),
        exclude_names=set((raw.get("exclude") or {}).get("names") or []),
        ttl=int(raw.get("cache_ttl_seconds", 300)),
        integration_branch=policy.integration_branch if policy is not None else None,
        raw=raw,
    )


# --------------------------------------------------------------------------------------------
# disk


@dataclasses.dataclass
class LocalRepo:
    """A git repository found on disk, under the root or where the config places it outside the root."""

    name: str
    path: Path
    space: str
    origin_url: str | None = None
    branch: str | None = None
    uncommitted: int = 0
    uncommitted_files: list[str] = dataclasses.field(default_factory=list)
    head_sha: str | None = None
    head_date: str | None = None
    head_subject: str | None = None
    main_sha: str | None = None
    origin_main_sha: str | None = None
    ahead: int | None = None
    behind: int | None = None
    fetched_at: str | None = None
    fetch_error: str | None = None


def discover(cfg: Config) -> tuple[dict[str, LocalRepo], list[tuple[str, list[Path]]]]:
    """Find every primary git clone under the root, and every one the config places outside it.

    Returns:
        The repos by name, and any names found at more than one path.

    """
    found: dict[str, list[LocalRepo]] = {}

    def walk(d: Path, depth: int) -> None:
        try:
            entries = sorted(d.iterdir())
        except OSError:
            return
        for e in entries:
            if not e.is_dir() or e.name.startswith(".") or e.name in cfg.exclude_dirs:
                continue
            if (e / ".git").is_dir():
                if e.name not in cfg.exclude_names and depth > 1:
                    space = e.relative_to(cfg.root).parts[0]
                    found.setdefault(e.name, []).append(LocalRepo(e.name, e, space))
                continue
            if depth < cfg.max_depth:
                walk(e, depth + 1)

    walk(cfg.root, 1)
    for repo in _outside_root_clones(cfg):
        found.setdefault(repo.name, []).append(repo)
    repos = {n: rs[0] for n, rs in found.items()}
    dups = [(n, [r.path for r in rs]) for n, rs in found.items() if len(rs) > 1]
    return repos, dups


def _outside_root_clones(cfg: Config) -> list[LocalRepo]:
    """Find the primary git clones placed outside the root (config `placement.outside_root`).

    Each is a direct child of an outside-root folder whose name the naming command reads with a
    type the config places in that folder. Its space is the app space of its name.

    Returns:
        One LocalRepo per clone.

    """
    children = [e for folder in cfg.outside_root_folders() for e in _child_folders(folder)]
    return [LocalRepo(e.name, e, cfg.expected_space(e.name)) for e in children if _placed_outside_clone(cfg, e)]


def _child_folders(folder: Path) -> list[Path]:
    """List a folder's entries.

    Returns:
        The entries in name order; none when the folder cannot be read.

    """
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _placed_outside_clone(cfg: Config, entry: Path) -> bool:
    """Tell whether a folder entry is a git clone the config places there, outside the root.

    Returns:
        True for a visible, not excluded folder holding `.git` whose name's type the config
        places in the entry's parent folder.

    """
    hidden = entry.name.startswith(".") or entry.name in cfg.exclude_dirs or entry.name in cfg.exclude_names
    if hidden or not (entry / ".git").is_dir():
        return False
    return cfg.placed_outside_root(entry)


def fetch_is_fresh(repo: Path, ttl: int) -> bool:
    """Tell whether the repo was fetched within the freshness window.

    Returns:
        True when FETCH_HEAD is younger than ttl seconds.

    """
    fh = repo / ".git" / "FETCH_HEAD"
    return fh.exists() and time.time() - fh.stat().st_mtime < ttl


def collect_local(r: LocalRepo, cfg: Config, fetch: bool, use_cache: bool) -> LocalRepo:
    """Fill a LocalRepo with live git facts, fetching origin first when asked.

    Returns:
        The same LocalRepo, filled in.

    """
    r.origin_url = git_out(r.path, "remote", "get-url", "origin")
    if fetch and r.origin_url and not (use_cache and fetch_is_fresh(r.path, cfg.ttl)):
        r.fetch_error = fetch_origin(r.path)
    fh = r.path / ".git" / "FETCH_HEAD"
    if fh.exists():
        r.fetched_at = dt.datetime.fromtimestamp(fh.stat().st_mtime, dt.UTC).isoformat(
            timespec="seconds",
        )
    r.branch = git_out(r.path, "symbolic-ref", "--short", "-q", "HEAD") or "(detached)"
    porcelain = git(r.path, "status", "--porcelain=v1", "--untracked-files=normal")
    r.uncommitted_files = [ln[3:] for ln in porcelain.stdout.splitlines() if porcelain.returncode == 0 and ln.strip()]
    r.uncommitted = len(r.uncommitted_files)
    log = git_out(r.path, "log", "-1", "--format=%H%x1f%cI%x1f%s")
    if log:
        r.head_sha, r.head_date, r.head_subject = log.split("\x1f", 2)
    r.main_sha, r.origin_main_sha, r.ahead, r.behind = main_vs_origin(
        r.path,
        cfg.default_branch,
    )
    return r


def collect_all_local(
    repos: dict[str, LocalRepo],
    cfg: Config,
    fetch: bool,
    use_cache: bool,
) -> None:
    """Collect live git facts for every repo in parallel."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(lambda r: collect_local(r, cfg, fetch, use_cache), repos.values()))


def parse_github_url(url: str | None) -> tuple[str, str] | None:
    """Split a GitHub remote URL into owner and repo name.

    A `git+` prefix (the form beads and Dolt write a remote in, `git+https://...`) is read like
    the URL it prefixes.

    Returns:
        (owner, name), or None when the URL is not a GitHub URL.

    """
    if not url:
        return None
    m = re.match(
        r"^(?:git\+)?(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/(.+?)(?:\.git)?/?$",
        url.strip(),
    )
    return (m.group(1), m.group(2)) if m else None


def same_github_repo(a: str | None, b: str | None) -> bool:
    """Tell whether two remote URLs name the same GitHub repository, whatever their form.

    Returns:
        True when both are GitHub URLs of one owner and repository, compared without case.

    """
    pa, pb = parse_github_url(a), parse_github_url(b)
    return pa is not None and pb is not None and (pa[0].lower(), pa[1].lower()) == (pb[0].lower(), pb[1].lower())


# --------------------------------------------------------------------------------------------
# GitHub


class GitHub:
    """The owner's GitHub repos, listed once per freshness window, plus rename resolution."""

    def __init__(self, cfg: Config, use_cache: bool) -> None:
        """Load the listing from cache or GitHub."""
        self.cfg = cfg
        key = hashlib.sha256(str(cfg.file).encode()).hexdigest()[:16]
        cache_home = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        self.cache_file = cache_home / "polyrepo" / key / "github.json"
        self._resolved: dict[str, GhRepo | None] = {}
        self.repos = self._load(use_cache)
        self.lower = {n.lower(): n for n in self.repos}
        self.ids = {r["id"]: n for n, r in self.repos.items()}

    def _load(self, use_cache: bool) -> dict[str, GhRepo]:
        if use_cache and self.cache_file.exists() and time.time() - self.cache_file.stat().st_mtime < self.cfg.ttl:
            cached: object = json.loads(self.cache_file.read_text())
            if not isinstance(cached, dict):
                msg = f"{self.cache_file} does not hold a mapping"
                raise PolyrepoError(msg)
            if all(isinstance(v, dict) and v.get("id") for v in cached.values()):
                return {str(k): parse_gh_repo(v) for k, v in cached.items()}
        cp = run(
            [
                "gh", "repo", "list", self.cfg.owner, "--limit", "2000",
                "--json", "id,name,isArchived,pushedAt,url,visibility",
            ],
            timeout=120,
        )  # fmt: skip
        if cp.returncode != 0:
            msg = f"gh repo list {self.cfg.owner} failed: {cp.stderr.strip()}"
            raise PolyrepoError(msg)
        listing: object = json.loads(cp.stdout)
        if not isinstance(listing, list):
            msg = f"gh repo list {self.cfg.owner} did not return a list"
            raise PolyrepoError(msg)
        repos: dict[str, GhRepo] = {}
        for r in listing:
            if not isinstance(r, dict):
                msg = f"gh repo list {self.cfg.owner} returned a non-mapping entry {r!r}"
                raise PolyrepoError(msg)
            visibility = _opt_str(r.get("visibility"), "GitHub visibility")
            rec = parse_gh_repo(
                {
                    "id": r.get("id"),
                    "name": r.get("name"),
                    "archived": r.get("isArchived"),
                    "pushed_at": r.get("pushedAt"),
                    "url": r.get("url"),
                    "visibility": visibility.lower() if visibility is not None else None,
                },
            )
            repos[rec["name"]] = rec
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(repos))
        return repos

    def invalidate(self) -> None:
        """Drop the cached listing so the next call lists GitHub again."""
        self.cache_file.unlink(missing_ok=True)

    def get(self, name: str) -> GhRepo | None:
        """Look a repo up by exact or case-insensitive name in the listing.

        Returns:
            The repo record, or None.

        """
        n = self.lower.get(name.lower())
        return self.repos.get(n) if n else None

    def resolve(self, name: str) -> GhRepo | None:
        """Resolve a name through GitHub's rename redirects.

        Returns:
            The current record of the repo the name leads to, or None when none exists.

        Raises:
            PolyrepoError: when GitHub's answer is not a repository mapping.

        """
        if name in self._resolved:
            return self._resolved[name]
        rec = self.get(name)
        if rec is None:
            cp = run(["gh", "api", f"repos/{self.cfg.owner}/{name}"], timeout=60)
            if cp.returncode == 0:
                d: object = json.loads(cp.stdout)
                if not isinstance(d, dict):
                    msg = f"gh api repos/{self.cfg.owner}/{name} did not return a mapping"
                    raise PolyrepoError(msg)
                owner: object = d.get("owner")
                login: object = owner.get("login", "") if isinstance(owner, dict) else ""
                if isinstance(login, str) and login.lower() == self.cfg.owner.lower():
                    gh_name: object = d.get("name")
                    found = self.get(gh_name) if isinstance(gh_name, str) else None
                    rec = found or parse_gh_repo(
                        {
                            "id": d.get("node_id"),
                            "name": gh_name,
                            "archived": d.get("archived", False),
                            "pushed_at": d.get("pushed_at"),
                            "url": d.get("html_url"),
                            "visibility": d.get("visibility"),
                        },
                    )
        self._resolved[name] = rec
        return rec

    def holder(self, name: str) -> GhRepo | None:
        """Return the owner's repo whose current name is the name, compared without case.

        A name GitHub only redirects to a repo of another name is free: GitHub gives it to the
        next repo created or renamed to it.

        Returns:
            The repo that holds the name, or None when the name is free on GitHub.

        """
        rec = self.resolve(name)
        return rec if rec is not None and rec["name"].lower() == name.lower() else None

    def by_id(self, rid: str) -> GhRepo | None:
        """Look a repo up by GitHub's id in the listing.

        Returns:
            The repo record, or None when the owner has no repo with that id.

        """
        n = self.ids.get(rid)
        return self.repos.get(n) if n else None

    def id_of(self, name: str) -> str | None:
        """Return GitHub's id of the repo a name leads to, following GitHub's rename redirects.

        Returns:
            The id, or None when no repo of the owner has the name.

        """
        rec = self.resolve(name)
        return rec["id"] if rec else None

    def note_rename(self, old: str, new: str) -> None:
        """Rename a repo in the listing this run holds, after it was renamed on GitHub."""
        rec = self.repos.pop(old, None)
        if rec is None:
            return
        rec = GhRepo(**{**rec, "name": new})
        self.repos[new] = rec
        self.lower = {n.lower(): n for n in self.repos}
        self.ids[rec["id"]] = new
        self._resolved = {}


# --------------------------------------------------------------------------------------------
# manifest


def entry_key(e: Mapping[str, object]) -> str:
    """Return the key a manifest entry records: GitHub's id, or the name of a repository not on GitHub.

    Returns:
        The key.

    """
    return str(e.get(ENTRY_ID) or e.get(ENTRY_NAME))


class Manifest:
    """The steward's manifest, read and written with comments and layout preserved.

    An entry records GitHub's id of its repository (`id`), never the name: the name is read live
    from the GitHub listing on every call. Only an entry whose repository is not on GitHub yet (a
    planned repository) records a `name`, the steward's own fact. A group member is the key its
    entry records: the id, or the name of a planned repository.
    """

    def __init__(self, path: Path, gh: GitHub) -> None:
        """Load the manifest; a missing file starts an empty one."""
        self.path = path
        self.gh = gh
        self.yaml = _yaml()
        self.doc: CommentedMap = self.yaml.load(path.read_text(encoding="utf-8")) if path.exists() else CommentedMap()
        if self.doc.get("repos") is None:
            self.doc["repos"] = []
        self.dirty = False

    def _all(self) -> list[CommentedMap]:
        """Return every entry, from `repos` and from the `deprecations` list.

        Returns:
            The entries in file order.

        """
        return [e for key in ENTRY_LISTS for e in self.doc.get(key) or [] if isinstance(e, CommentedMap)]

    def _label(self, e: Mapping[str, object]) -> str | None:
        """Return the name an entry is known by: its repository's live GitHub name, or its own name.

        An entry whose id GitHub no longer has is labelled `id <id>`, so it can be reported.

        Returns:
            The label, or None for an entry that records neither an id nor a name.

        """
        rid = e.get(ENTRY_ID)
        if rid:
            rec = self.gh.by_id(str(rid))
            return rec["name"] if rec else f"{ENTRY_ID} {rid}"
        name = e.get(ENTRY_NAME)
        return str(name) if name else None

    def entries(self) -> dict[str, CommentedMap]:
        """Return the repo entries by the name each is known by (`label`); a later duplicate is left out.

        Returns:
            A name → entry mapping.

        """
        out: dict[str, CommentedMap] = {}
        for e in self._all():
            name = self._label(e)
            if name is not None:
                out.setdefault(name, e)
        return out

    def duplicates(self) -> list[tuple[str, CommentedMap]]:
        """Return each entry that records the same repository as an earlier one.

        Returns:
            (the name, the later entry) for each duplicate.

        """
        seen: set[str] = set()
        out: list[tuple[str, CommentedMap]] = []
        for e in self._all():
            name = self._label(e)
            if name is None:
                continue
            if name in seen:
                out.append((name, e))
            seen.add(name)
        return out

    def is_unresolved(self, e: Mapping[str, object]) -> bool:
        """Tell whether an entry records an id the owner's GitHub repositories no longer have.

        Returns:
            True when the entry has an id and GitHub has no repo with it.

        """
        rid = e.get(ENTRY_ID)
        return bool(rid) and self.gh.by_id(str(rid)) is None

    def member_name(self, member: str) -> str | None:
        """Return the live name of a group member, which is an entry's key.

        Returns:
            The repository's GitHub name for an id, the member itself for a name, None for an id GitHub does not have.

        """
        rec = self.gh.by_id(member)
        if rec is not None:
            return rec["name"]
        return None if any(e.get(ENTRY_ID) == member for e in self._all()) else member

    def groups(self) -> list[CommentedMap]:
        """Return the group mappings.

        Returns:
            Every group with a name.

        """
        return [g for g in self.doc.get("groups") or [] if isinstance(g, CommentedMap) and g.get("name")]

    def has_stored_dependencies(self) -> bool:
        """Say whether the manifest holds repo-to-repo dependency edges, which it may not.

        Returns:
            True when `relationships.dependencies` is present and not empty.

        """
        rel = self.doc.get("relationships") or {}
        return bool(rel.get("dependencies"))

    def drop_stored_dependencies(self) -> None:
        """Remove the `relationships.dependencies` field."""
        rel = self.doc.get("relationships")
        if rel is not None and "dependencies" in rel:
            del rel["dependencies"]
            self.dirty = True

    def groups_of(self, name: str) -> list[str]:
        """Return the groups a repo is a member of.

        Returns:
            Group names.

        """
        e = self.entries().get(name)
        if e is None:
            return []
        key = entry_key(e)
        return [g["name"] for g in self.groups() if key in (g.get("members") or [])]

    def add_entry(self, name: str, fields: dict[str, object]) -> None:
        """Append a new repo entry keyed by GitHub's id; for an entry that exists, fill only the fields it lacks.

        A repository GitHub does not have is keyed by its name.
        """
        rid = self.gh.id_of(name)
        rec = self.gh.by_id(rid) if rid else None
        e = self.entries().get(rec["name"] if rec else name)
        if e is None and rid:
            e = next((x for x in self._all() if x.get(ENTRY_ID) == rid), None)
        if e is not None:
            for k, v in fields.items():
                if e.get(k) is None:
                    e[k] = v
                    self.dirty = True
            return
        m = CommentedMap()
        if rid:
            m[ENTRY_ID] = rid
        else:
            m[ENTRY_NAME] = name
        for k, v in fields.items():
            m[k] = v
        self.doc["repos"].append(m)
        self.dirty = True

    def key_entry(self, name: str) -> None:
        """Record GitHub's id on an entry that records a name, and drop the name.

        Raises:
            PolyrepoError: when GitHub has no repository of that name.

        """
        e = self.entries()[name]
        rid = self.gh.id_of(name)
        if rid is None:
            msg = f"GitHub has no repository {name}"
            raise PolyrepoError(msg)
        e.pop(ENTRY_NAME, None)
        e.insert(0, ENTRY_ID, rid)
        for g in self.groups():
            members = g.get("members")
            if members and name in members:
                members[members.index(name)] = rid
        self.dirty = True

    def set_member(self, group: str, member: str, new: str | None) -> None:
        """Replace a group member's key, or remove the member when new is None."""
        for g in self.groups():
            members = g.get("members")
            if g["name"] == group and members and member in members:
                if new is None:
                    members.remove(member)
                else:
                    members[members.index(member)] = new
                self.dirty = True

    def remove_section(self, key: str) -> None:
        """Remove a top-level section."""
        if key in self.doc:
            del self.doc[key]
            self.dirty = True

    def drop_retired_project_fields(self) -> None:
        """Remove the `project` fields the manifest no longer keeps (`RETIRED_PROJECT_FIELDS`)."""
        project = self.doc.get("project")
        if project is None:
            return
        for key in RETIRED_PROJECT_FIELDS:
            if key in project:
                del project[key]
                self.dirty = True

    def set_field(self, name: str, key: str, value: object, after: str | None = None) -> None:
        """Set one field on an entry; None removes the field.

        A new field is placed after the field `after` names when the entry has it.
        """
        e = self.entries()[name]
        if value is None:
            e.pop(key, None)
        elif key not in e and after in e:
            e.insert(list(e).index(after) + 1, key, value)
        else:
            e[key] = value
        self.dirty = True

    def remove_entry(self, name: str) -> None:
        """Remove an entry and its group memberships."""
        self.drop_entry(self.entries()[name])

    def drop_entry(self, entry: CommentedMap) -> None:
        """Remove this entry object, and the group memberships of its key when no other entry records it."""
        for key in ENTRY_LISTS:
            items = self.doc.get(key)
            if items:
                keep = [e for e in items if e is not entry]
                items.clear()
                items.extend(keep)
        k = entry_key(entry)
        if not any(entry_key(e) == k for e in self._all()):
            for g in self.groups():
                members = g.get("members")
                if members and k in members:
                    members.remove(k)
        self.dirty = True

    def rename_entry(self, old: str, new: str) -> None:
        """Rename an entry that records a name; an entry keyed by GitHub's id needs no change."""
        e = self.entries()[old]
        if e.get(ENTRY_ID):
            return
        e[ENTRY_NAME] = new
        for g in self.groups():
            members = g.get("members")
            if members and old in members:
                members[members.index(old)] = new
        self.dirty = True

    def drop_retired_fields(self) -> None:
        """Remove the fields the manifest no longer keeps (`RETIRED_FIELDS`) from every entry.

        An entry keyed by GitHub's id keeps no name: the name is read live.
        """
        for e in self._all():
            for key in RETIRED_FIELDS:
                e.pop(key, None)
            if e.get(ENTRY_ID):
                e.pop(ENTRY_NAME, None)

    def save(self) -> None:
        """Write the manifest back when it changed, without the retired fields."""
        if self.dirty:
            self.drop_retired_fields()
            with self.path.open("w") as fh:
                self.yaml.dump(self.doc, fh)
            self.dirty = False


# --------------------------------------------------------------------------------------------
# state: everything live, gathered once per call


@dataclasses.dataclass
class State:
    """Disk, GitHub and manifest, gathered together for one command."""

    cfg: Config
    local: dict[str, LocalRepo]
    duplicates: list[tuple[str, list[Path]]]
    gh: GitHub
    manifest: Manifest

    def resolve(self, wanted: list[str]) -> list[str]:
        """Resolve repo names or paths given on the command line to tracked repo names.

        Returns:
            Canonical names.

        """
        return resolve_names(self.tracked_names(), self.local, wanted)

    def live_state(self, name: str) -> str:
        """Say what disk and GitHub know of a name.

        Returns:
            "active", "inactive" (deprecated or archived), or "missing".

        """
        if name in self.local or self.gh.get(name):
            return "inactive" if self.lifecycle(name) in LIFECYCLES_INACTIVE else "active"
        return "missing"

    def local_id(self, r: LocalRepo) -> str | None:
        """Return GitHub's id of the repo a clone's origin leads to.

        Returns:
            The id, or None when origin is no GitHub repo of the owner.

        """
        parsed = parse_github_url(r.origin_url)
        if parsed is None or parsed[0].lower() != self.cfg.owner.lower():
            return None
        return self.gh.id_of(parsed[1])

    def lifecycle(self, name: str) -> str:
        """Derive a repo's lifecycle from reality first, the manifest second.

        Returns:
            archived, deprecated, or the manifest's lifecycle (active when absent).

        """
        g = self.gh.get(name)
        if g and g["archived"]:
            return "archived"
        if self.cfg.is_deprecated_name(name):
            return "deprecated"
        e = self.manifest.entries().get(name)
        man = str(e.get("lifecycle")) if e and e.get("lifecycle") else "active"
        return "active" if man in LIFECYCLES_INACTIVE else man

    def tracked_names(self) -> list[str]:
        """Every repo of the project: the ones the manifest records and the clones under the root.

        Returns:
            Sorted names.

        """
        return sorted(set(self.local) | set(self.manifest.entries()), key=str.lower)

    def record(self, name: str) -> dict[str, object]:
        """Build a repo's full record: live facts and the manifest's groups.

        Groups are reported only for a repo that exists and is active. The record
        carries no dependencies: a dependency is between services, components and
        infrastructure, never between repos.

        Returns:
            The record.

        """
        r = self.local.get(name)
        e = self.manifest.entries().get(name) or CommentedMap()
        g = self.gh.get(name)
        lifecycle = self.lifecycle(name)
        live = r is not None or g is not None
        rec: dict[str, object] = {
            "name": name,
            "space": r.space if r else self.cfg.expected_space(name),
            "path": str(r.path) if r else None,
            "lifecycle": lifecycle,
            "present": {
                "disk": r is not None,
                "github": g is not None,
                "manifest": bool(e),
            },
            "create_unfinished": r is not None and create_unfinished(r.path),
            "branch": r.branch if r else None,
            "uncommitted": r.uncommitted if r else None,
            "uncommitted_files": r.uncommitted_files if r else None,
            "last_commit": (
                {"sha": r.head_sha, "date": r.head_date, "subject": r.head_subject} if r and r.head_sha else None
            ),
            "main": (
                {
                    "sha": r.main_sha,
                    "origin_sha": r.origin_main_sha,
                    "ahead": r.ahead,
                    "behind": r.behind,
                    "up_to_date": r.ahead == 0 and r.behind == 0,
                    "fetched_at": r.fetched_at,
                    "fetch_error": r.fetch_error,
                }
                if r
                else None
            ),
            "origin_url": r.origin_url if r else None,
            "github": g,
            "tier": e.get("tier"),
            "groups": (self.manifest.groups_of(name) if live and lifecycle not in LIFECYCLES_INACTIVE else []),
        }
        if e.get("deprecated_on"):
            rec["deprecated_on"] = str(e["deprecated_on"])
        return rec


def gather(cfg: Config, fetch: bool, use_cache: bool, only: str | None = None) -> State:
    """Gather disk, GitHub and manifest state, fetching in parallel with the GitHub listing.

    Discovery always walks the whole root, so every clone's path and every duplicate is known.
    With `only`, live git facts (and any fetch) are collected for the clones of that name alone,
    compared without case; every other clone keeps only its name, path and space.

    Returns:
        The State.

    """
    local, dups = discover(cfg)
    wanted = local if only is None else {n: r for n, r in local.items() if n.casefold() == only.casefold()}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        gh_future = ex.submit(GitHub, cfg, use_cache)
        collect_all_local(wanted, cfg, fetch, use_cache)
        gh = gh_future.result()
    return State(cfg, local, dups, gh, Manifest(cfg.manifest, gh))


# --------------------------------------------------------------------------------------------
# reconcile


@dataclasses.dataclass
class Finding:
    """One way disk, GitHub and the manifest disagree, or a rule is broken."""

    kind: str
    repo: str
    detail: str
    fix: str | None = None
    action: Callable[[], object] | None = dataclasses.field(default=None, repr=False)
    manifest_change: bool = False
    logged: bool = False
    status: str = "open"
    error: str | None = None

    def as_dict(self) -> dict[str, object]:
        """Return the finding as JSON-ready data.

        Returns:
            The finding without its action.

        """
        return {
            "kind": self.kind,
            "repo": self.repo,
            "detail": self.detail,
            "mechanical": self.fix is not None,
            "fix": self.fix,
            "status": self.status,
            "error": self.error,
        }


class GitFailedError(Exception):
    """A git or gh command run by a fix failed."""


def must(cp: subprocess.CompletedProcess[str]) -> None:
    """Raise when a fix's command failed.

    Raises:
        GitFailedError: when the command exited non-zero.

    """
    if cp.returncode != 0:
        raise GitFailedError(
            (cp.stderr or cp.stdout).strip() or f"{cp.args} exited {cp.returncode}",
        )


def _add_entry(man: Manifest, cfg: Config, name: str, lifecycle: str) -> None:
    """Add a manifest entry for a repo, with the fields computed when the fix runs."""
    man.add_entry(name, entry_fields(cfg, name, lifecycle))


def point_origin(repo: Path, url: str) -> None:
    """Point the repo's origin remote at a URL, adding the remote when it has none.

    A git failure propagates as the GitFailedError that `must` raises.
    """
    verb = "set-url" if git_out(repo, "remote", "get-url", "origin") else "add"
    must(git(repo, "remote", verb, "origin", url))


def create_on_github(cfg: Config, name: str, repo: Path, *, exists: bool = False) -> None:
    """Create the private GitHub repo with auto-merge allowed, point origin at it, and push.

    With exists, the GitHub repo an earlier run created is used and only the rest is done.
    A gh or git failure propagates as the GitFailedError that `must` raises.
    """
    if not exists:
        must(run(["gh", "repo", "create", f"{cfg.owner}/{name}", "--private"], timeout=120))
    must(
        run(
            [
                "gh",
                "api",
                "-X",
                "PATCH",
                f"repos/{cfg.owner}/{name}",
                "-F",
                "allow_auto_merge=true",
            ],
            timeout=120,
        ),
    )
    point_origin(repo, cfg.github_url(name))
    b = cfg.default_branch
    if git_out(repo, "rev-parse", "--verify", "-q", f"refs/heads/{b}"):
        must(git(repo, "push", "-u", "origin", b, timeout=120))


def entry_fields(
    cfg: Config,
    name: str,
    lifecycle: str,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """Return the fields of a new manifest entry: the lifecycle and the tier (see `default_tier`).

    A deprecated repo's `deprecated_on` is the date it was renamed deprecated; an entry added
    without one is reported undated by `reconcile`, never dated today.

    Returns:
        The fields, with extra merged over them.

    """
    fields: dict[str, object] = {
        "lifecycle": lifecycle,
        "tier": default_tier(cfg, name),
    }
    return {**fields, **(extra or {})}


def default_tier(cfg: Config, name: str) -> str:
    """Return the tier a repository gets when the owner states none.

    Returns:
        `tooling` for the control repository (the repository that holds the steward's config),
        `product` for every other repository.

    """
    return TIER_TOOLING if cfg.file.parent.parent.name == name else TIER_PRODUCT


def reconcile(st: State) -> list[Finding]:
    """Compare disk, GitHub and the manifest, and name every disagreement with its fix.

    A repo whose creation is unfinished (`create_unfinished`) has one finding and no fix: only
    `create` publishes, registers and finishes it.

    Returns:
        The findings, each carrying its fix action when the fix is mechanical.

    """
    entries = st.manifest.entries()
    local_ids = {rid: name for name, r in st.local.items() if (rid := st.local_id(r))}
    unfinished = {name for name, r in st.local.items() if create_unfinished(r.path)}
    out: list[Finding] = [
        Finding(
            "duplicate-name",
            name,
            f"same folder name at {', '.join(str(p) for p in paths)}",
        )
        for name, paths in st.duplicates
    ]

    out.extend(_check_entries_off_disk(st, entries, local_ids))

    # Repos on disk.
    tracked_ids = {str(e[ENTRY_ID]) for e in entries.values() if e.get(ENTRY_ID)}
    for name, r in sorted(st.local.items(), key=lambda kv: kv[0].lower()):
        if name in unfinished:
            detail = f"creation stopped before it finished at {r.path}: run `create {name} --space {r.space}`"
            out.append(Finding("create-unfinished", name, detail))
            continue
        out.extend(_check_local(st, name, r, entries, tracked_ids))

    # Every tracked name, on disk or not: manifest fields that GitHub decides.
    for name in st.tracked_names():
        if name not in unfinished:
            out.extend(_check_tracked(st, name, entries))

    out.extend(_check_relationships(st))
    out.extend(_check_open_items(st))
    out.extend(_check_retired_sections(st))
    return out


def _check_entries_off_disk(
    st: State,
    entries: dict[str, CommentedMap],
    local_ids: dict[str, str],
) -> list[Finding]:
    """Check manifest entries with no clone on disk, and entries that record a repository twice.

    A clone whose origin leads to an entry's repository is that entry's clone, whatever its folder
    is called; `reconcile` reports the folder name separately.

    Returns:
        The findings, in manifest order.

    """
    cfg, man = st.cfg, st.manifest
    out: list[Finding] = [
        Finding(
            "duplicate-entry",
            name,
            f"two manifest entries record {name}",
            fix="remove the later entry",
            action=functools.partial(man.drop_entry, e),
            manifest_change=True,
        )
        for name, e in man.duplicates()
    ]
    for name, e in entries.items():
        if name in st.local or str(e.get(ENTRY_ID) or "") in local_ids:
            continue
        lifecycle = str(e.get("lifecycle") or "active")
        rec = None if man.is_unresolved(e) else st.gh.resolve(name)
        if rec is None and lifecycle != "planned":
            out.append(
                Finding(
                    "orphan-entry",
                    name,
                    "manifest entry with no repo on disk or on GitHub",
                    fix="remove the entry and its group memberships",
                    action=functools.partial(man.drop_entry, e),
                    manifest_change=True,
                ),
            )
        elif rec is not None and lifecycle not in LIFECYCLES_INACTIVE and not cfg.is_deprecated_name(name):
            if rec["archived"]:
                continue
            out.append(
                Finding(
                    "not-cloned",
                    name,
                    "on GitHub and in the manifest but not cloned on disk",
                ),
            )
    return out


def _check_relationships(st: State) -> list[Finding]:
    """Check group members and stored dependencies.

    Group members are checked against disk and GitHub, and the manifest must store no
    repo-to-repo dependency.

    Returns:
        The findings.

    """
    man = st.manifest
    out: list[Finding] = _check_group_members(st)

    if man.has_stored_dependencies():
        out.append(
            Finding(
                "repo-dependency-stored",
                "relationships.dependencies",
                "the manifest stores repo-to-repo dependency edges; a dependency is "
                "between services, components and infrastructure, never between repos",
                fix="remove relationships.dependencies",
                action=man.drop_stored_dependencies,
                manifest_change=True,
            ),
        )
    return out


def _check_group_members(st: State) -> list[Finding]:
    """Check every group member against disk and GitHub.

    Returns:
        One finding per member that is unknown or inactive.

    """
    man = st.manifest
    out: list[Finding] = []
    for g in man.groups():
        gname = str(g["name"])
        for m in [str(x) for x in g.get("members") or []]:
            name = man.member_name(m)
            s = st.live_state(name) if name else "missing"
            if s == "active":
                continue
            why = "on neither disk nor GitHub" if s == "missing" else "deprecated or archived"
            out.append(
                Finding(
                    f"group-member-{'unknown' if s == 'missing' else 'inactive'}",
                    name or m,
                    f"member of group {gname}, but {why}",
                    fix=f"remove it from group {gname}",
                    action=functools.partial(man.set_member, gname, m, None),
                    manifest_change=True,
                ),
            )
    return out


def _check_retired_sections(st: State) -> list[Finding]:
    """Find manifest sections and entry fields that restate a canonical source, which it may not keep.

    The retired sections are the project conventions, owners and the stored relationships: the
    root AGENTS.md and the architecture documents are their sources. Entry fields are dropped on every save.

    Returns:
        One finding per retired section or `project` field present; removing it is mechanical.

    """
    man = st.manifest
    out: list[Finding] = [
        Finding(
            "retired-section",
            key,
            f"the manifest carries a {key} section, which restates a canonical source",
            fix=f"remove the {key} section; git history keeps it",
            action=functools.partial(man.remove_section, key),
            manifest_change=True,
        )
        for key in RETIRED_SECTIONS
        if key in man.doc
    ]
    project = man.doc.get("project") or {}
    out.extend(
        Finding(
            "retired-section",
            f"project.{key}",
            f"the manifest's project.{key} restates a canonical source",
            fix=f"remove project.{key}; git history keeps it",
            action=man.drop_retired_project_fields,
            manifest_change=True,
        )
        for key in RETIRED_PROJECT_FIELDS
        if key in project
    )
    return out


def _check_open_items(st: State) -> list[Finding]:
    """Find manifest sections that hold questions or open items, which it may not carry.

    Returns:
        One finding per such section; removing it is mechanical once every entry is settled.

    """
    man = st.manifest
    out: list[Finding] = []
    for key in OPEN_ITEM_SECTIONS:
        if key not in man.doc:
            continue
        items = man.doc.get(key) or []
        unsettled = [
            i for i in items if not (isinstance(i, dict) and str(i.get("status", "")) in {"resolved", "false-alarm"})
        ]
        if unsettled:
            out.append(
                Finding(
                    "open-items",
                    key,
                    f"the manifest's {key} holds {len(unsettled)} unsettled item(s); "
                    "put each to the user in the reply, record the answer where it belongs, "
                    "then remove the section",
                ),
            )
        else:
            out.append(
                Finding(
                    "open-items",
                    key,
                    f"the manifest carries a {key} section ({len(items)} settled item(s))",
                    fix=f"remove the {key} section; git history keeps it",
                    action=functools.partial(man.remove_section, key),
                    manifest_change=True,
                ),
            )
    return out


def _check_local(
    st: State,
    name: str,
    r: LocalRepo,
    entries: dict[str, CommentedMap],
    tracked_ids: set[str],
) -> list[Finding]:
    """Check one repo on disk: its entry, origin, pushed main and disk-decided fields.

    A clone whose origin leads to a repository the manifest records is tracked, whatever its
    folder is called.

    Returns:
        The findings, in check order.

    """
    cfg, man = st.cfg, st.manifest
    out: list[Finding] = []
    e = entries.get(name)

    if e is None and st.local_id(r) not in tracked_ids:
        lc = "deprecated" if cfg.is_deprecated_name(name) else "active"
        out.append(
            Finding(
                "untracked-repo",
                name,
                f"repo on disk at {r.path} with no manifest entry",
                fix=f"add a manifest entry (lifecycle {lc})",
                action=lambda: man.add_entry(name, entry_fields(cfg, name, lc)),
                manifest_change=True,
            ),
        )

    origin_ok = _check_origin(st, name, r, out)
    out.extend(_check_main_pushed(st, name, r, origin_ok=origin_ok))
    if e is not None:
        out.extend(_check_disk_fields(st, name, r, e))
    return out


def _check_origin(
    st: State,
    name: str,
    r: LocalRepo,
    out: list[Finding],
) -> bool:
    """Check a repo's origin remote against GitHub, appending findings to out.

    Returns:
        True when origin points at the repo's GitHub repo.

    """
    cfg, gh = st.cfg, st.gh
    parsed = parse_github_url(r.origin_url)
    if r.origin_url is None:
        rec = gh.get(name)
        if rec:
            out.append(
                Finding(
                    "no-origin",
                    name,
                    "no origin remote; GitHub has a repo of this name",
                    fix=f"add origin {cfg.github_url(rec['name'])}",
                    action=functools.partial(point_origin, r.path, cfg.github_url(rec["name"])),
                ),
            )
        else:
            out.append(_local_only(st, name, r))
        return False
    if parsed is None or parsed[0].lower() != cfg.owner.lower():
        out.append(
            Finding(
                "foreign-origin",
                name,
                f"origin {r.origin_url} is not a {cfg.owner} GitHub repo",
            ),
        )
        return False
    origin_name = parsed[1]
    rec = gh.resolve(origin_name)
    if rec is None:
        if origin_name == name:
            out.append(_local_only(st, name, r))
        else:
            out.append(
                Finding(
                    "github-missing",
                    name,
                    f"origin names {origin_name}, which is not on GitHub",
                ),
            )
        return False
    gh_name = rec["name"]
    if gh_name != name:
        out.append(_name_mismatch(st, name, gh_name))
        return False
    if origin_name != gh_name:
        out.append(
            Finding(
                "origin-stale",
                name,
                f"origin names {origin_name}; GitHub now calls it {gh_name}",
                fix=f"point origin at {cfg.github_url(gh_name)}",
                action=functools.partial(point_origin, r.path, cfg.github_url(gh_name)),
            ),
        )
    return True


def _name_mismatch(st: State, name: str, gh_name: str) -> Finding:
    """Report a folder whose GitHub repo has another name, with the rename fix when it is free.

    The fix renames the GitHub repo to the folder's name, so that name is checked as a rename's
    new name is.

    Returns:
        The name-mismatch finding.

    """
    taken = st.gh.holder(name)
    if taken is None and st.cfg.is_valid_name(name):
        return Finding(
            "name-mismatch",
            name,
            f"folder is {name} but its GitHub repo is {gh_name}",
            fix=f"rename the GitHub repo {gh_name} to {name} and point origin at it",
            action=functools.partial(rename, st, gh_name, name),
            logged=True,
        )
    why = "a different repo already has that name" if taken else "the folder name is not valid"
    return Finding(
        "name-mismatch",
        name,
        f"folder is {name} but its GitHub repo is {gh_name}; {why}",
    )


def _check_main_pushed(st: State, name: str, r: LocalRepo, *, origin_ok: bool) -> list[Finding]:
    """Check that a repo's default branch is pushed to GitHub.

    Returns:
        The findings.

    """
    b = st.cfg.default_branch
    out: list[Finding] = []
    if origin_ok and r.main_sha:
        if r.fetch_error:
            out.append(
                Finding(
                    "fetch-failed",
                    name,
                    f"git fetch origin failed: {r.fetch_error}",
                ),
            )
        elif r.origin_main_sha is None:
            out.append(
                Finding(
                    "unpushed",
                    name,
                    f"{b} has never been pushed to origin",
                    fix=f"git push -u origin {b}",
                    action=lambda: must(
                        git(r.path, "push", "-u", "origin", b, timeout=120),
                    ),
                ),
            )
        elif r.ahead and not r.behind:
            out.append(
                Finding(
                    "unpushed",
                    name,
                    f"{b} is {r.ahead} commit(s) ahead of origin/{b}",
                    fix=f"git push origin {b}",
                    action=lambda: must(git(r.path, "push", "origin", b, timeout=120)),
                ),
            )
        elif r.ahead and r.behind:
            out.append(
                Finding(
                    "diverged",
                    name,
                    f"{b} is {r.ahead} ahead and {r.behind} behind origin/{b}; needs a rebase",
                ),
            )
    elif r.origin_url and r.main_sha is None:
        out.append(Finding("no-default-branch", name, f"no local {b} branch"))
    return out


def _check_disk_fields(st: State, name: str, r: LocalRepo, e: CommentedMap) -> list[Finding]:
    """Check the manifest field the disk decides: local_path.

    Returns:
        The findings.

    """
    man = st.manifest
    out: list[Finding] = []
    lp = e.get("local_path")
    if lp is not None and Path(str(lp)).expanduser() != r.path:
        out.append(
            Finding(
                "local-path",
                name,
                f"manifest local_path {lp} is not where the repo is ({r.path})",
                fix="remove local_path; the tool finds the path on disk",
                action=lambda: man.set_field(name, "local_path", None),
                manifest_change=True,
            ),
        )
    return out


def _check_tracked(
    st: State,
    name: str,
    entries: dict[str, CommentedMap],
) -> list[Finding]:
    man = st.manifest
    e = entries.get(name)
    if e is None:
        return []
    out: list[Finding] = []
    rec = st.gh.get(name)
    if rec is not None and not e.get(ENTRY_ID):
        out.append(
            Finding(
                "entry-unkeyed",
                name,
                "manifest entry records the repository's name, not GitHub's id of it",
                fix="record GitHub's id and drop the name; the name is read live",
                action=functools.partial(man.key_entry, name),
                manifest_change=True,
            ),
        )
    lc = str(e.get("lifecycle") or "")
    if rec is not None:
        want = st.lifecycle(name)
        stale = (want in LIFECYCLES_INACTIVE and lc != want) or (
            lc in LIFECYCLES_INACTIVE and want not in LIFECYCLES_INACTIVE
        )
        if stale:
            out.append(
                Finding(
                    "lifecycle",
                    name,
                    f"manifest lifecycle is {lc or '(missing)'}; GitHub and the name say {want}",
                    fix=f"set lifecycle to {want}",
                    action=functools.partial(man.set_field, name, "lifecycle", want),
                    manifest_change=True,
                ),
            )
            if lc == "deprecated" and want == "active":
                out[-1] = Finding(
                    "deprecation-not-renamed",
                    name,
                    "manifest says deprecated but the repo was never renamed with the deprecated- prefix",
                )
        if st.lifecycle(name) == "deprecated":
            out.extend(_check_deprecation_age(name, e))
    out.extend(_check_tier(st, name, e))
    return out


def _check_tier(st: State, name: str, e: CommentedMap) -> list[Finding]:
    """Check that an entry records a tier, product or tooling.

    Returns:
        A mechanical finding for an entry with no tier (the fix records the default), an open
        finding for a tier that is neither.

    """
    tier = e.get("tier")
    if tier in TIERS:
        return []
    if tier is not None:
        return [Finding("tier-invalid", name, f"manifest tier {tier!r} is neither {TIER_PRODUCT} nor {TIER_TOOLING}")]
    want = default_tier(st.cfg, name)
    return [
        Finding(
            "tier-missing",
            name,
            "manifest entry records no tier",
            fix=f"set tier to {want}",
            action=functools.partial(st.manifest.set_field, name, "tier", want, "lifecycle"),
            manifest_change=True,
        ),
    ]


def _check_deprecation_age(name: str, e: CommentedMap) -> list[Finding]:
    """Check that a deprecated repo's entry carries its real deprecation date.

    An undated entry stays an open finding: the date is found in the git history of the
    manifest, because today's date would restart the clock to archiving. Archiving itself is
    `archive-due`'s.

    Returns:
        The findings.

    """
    since = e.get("deprecated_on")
    if since and _deprecation_start(e) is None:
        return [Finding("deprecated-undated", name, f"deprecated_on {since!r} is not a date")]
    if since:
        return []
    return [
        Finding(
            "deprecated-undated",
            name,
            "deprecated repo with no deprecated_on date: find the date it was deprecated in the git "
            "history of the manifest and record it",
        ),
    ]


def _deprecation_start(e: Mapping[str, object]) -> dt.date | None:
    """Read an entry's deprecation date.

    Returns:
        The date, or None when the entry has none or it is not a date.

    """
    since = e.get("deprecated_on")
    if not since:
        return None
    try:
        return dt.date.fromisoformat(str(since)[:10])
    except ValueError:
        return None


def _local_only(st: State, name: str, r: LocalRepo) -> Finding:
    cfg = st.cfg
    if not cfg.is_valid_name(name):
        return Finding(
            "local-only",
            name,
            "no GitHub repo; the folder must be renamed to a valid name first",
        )
    return Finding(
        "local-only",
        name,
        "no GitHub repo for this folder",
        fix=f"create the private GitHub repo {cfg.owner}/{name}, point origin at it, and push {cfg.default_branch}",
        action=lambda: create_on_github(cfg, name, r.path),
    )


def apply_fixes(st: State, findings: list[Finding], dry_run: bool) -> None:
    """Run every mechanical fix: GitHub and git actions first, then manifest changes; note them for the commit."""
    todo = [f for f in findings if f.action is not None]
    ordered = [f for f in todo if not f.manifest_change] + [f for f in todo if f.manifest_change]
    for f in ordered:
        action = f.action
        if action is None:
            continue
        if dry_run:
            f.status = "planned"
            continue
        try:
            action()
            f.status = "fixed"
        except (GitFailedError, PolyrepoError, OSError, KeyError, ValueError) as exc:
            f.status = "failed"
            f.error = str(exc)
    if dry_run:
        return
    st.manifest.save()
    done = [f for f in ordered if f.status == "fixed"]
    if done:
        st.gh.invalidate()
    unlogged = [f for f in done if not f.logged]
    if unlogged:
        note_change(
            st.cfg,
            "polyrepo reconcile --fix",
            [f"{f.kind} {f.repo}: {f.fix}" for f in unlogged],
        )


def today() -> str:
    """Return today's local date.

    Returns:
        The date as YYYY-MM-DD.

    """
    return dt.datetime.now().astimezone().date().isoformat()


def note_change(cfg: Config, title: str, lines: list[str]) -> None:
    """Note a change to the steward's files for the message of the commit that records it.

    The title joins the commit subject and each line becomes a line of its body, so the git
    history of the records says what changed.
    """
    cfg.changes.append(title.removeprefix("polyrepo ").strip())
    cfg.change_lines.extend(lines)


def commit_records(cfg: Config, subject: str, body: list[str] | None = None) -> dict[str, object]:
    """Commit the steward's own files, then pull --rebase and push.

    The files are the manifest, knowledge store and fleet list, committed on the default branch
    of the repo that holds them. The body lines, when given, follow the subject in the message.
    The pull stashes and restores tracked changes.

    Returns:
        {"status": "clean" | "pushed" | "failed", "files": [...], "error"?: str}.

    """
    top = git_out(cfg.file.parent, "rev-parse", "--show-toplevel")
    if top is None:
        return {
            "status": "failed",
            "files": [],
            "error": f"{cfg.file.parent} is not in a git repo",
        }
    root = Path(top)
    rels = [
        p.resolve().relative_to(root.resolve()).as_posix()
        for p in (cfg.manifest, cfg.knowledge, fleet_file(cfg))
        if p.exists() and p.resolve().is_relative_to(root.resolve())
    ]
    changed = git(root, "status", "--porcelain=v1", "--", *rels).stdout
    files = [ln[3:] for ln in changed.splitlines() if ln.strip()]
    if not files:
        return {"status": "clean", "files": []}
    b = cfg.default_branch
    branch = git_out(root, "symbolic-ref", "--short", "-q", "HEAD")
    message = f"chore(polyrepo): {subject}" + ("\n\n" + "\n".join(f"- {ln}" for ln in body) if body else "")
    try:
        _require_branch(root, branch, b)
        _commit_paths(root, files, message, force=True)
        must(git(root, "pull", "--rebase", "--autostash", "--quiet", timeout=120))
        must(git(root, "push", "origin", b, timeout=120))
    except GitFailedError as exc:
        return {"status": "failed", "files": files, "error": str(exc)}
    return {"status": "pushed", "files": files}


def _require_branch(root: Path, branch: str | None, want: str) -> None:
    """Refuse to commit in a repo that is not on the wanted branch.

    Raises:
        GitFailedError: when the repo is on another branch.

    """
    if branch != want:
        msg = f"{root} is on {branch}, not {want}"
        raise GitFailedError(msg)


def finish_records(cfg: Config, data: dict[str, object]) -> None:
    """Commit and push the steward's files when this run changed them, reporting it in data."""
    if cfg.changes:
        data["records"] = commit_records(cfg, "; ".join(dict.fromkeys(cfg.changes)), cfg.change_lines)


# --------------------------------------------------------------------------------------------
# tiers: which repositories are product (tier 1) and which are tooling (tier 2). The manifest
# records the tier of every repository it has an entry for.


@dataclasses.dataclass(frozen=True, slots=True)
class TierRepo:
    """One repository clone with its recorded tier."""

    name: str
    path: Path
    tier: str

    def paths(self) -> tuple[Path, ...]:
        """Return the clone's path as recorded and, when a symbolic link makes it differ, its real path.

        Returns:
            One path, or two.

        """
        real = self.path.resolve()
        return (self.path,) if real == self.path else (self.path, real)


@dataclasses.dataclass(frozen=True, slots=True)
class TierAnswer:
    """The tier of the repository that contains one path."""

    path: Path
    repo: TierRepo | None
    linked_worktree: bool
    toplevel: Path | None


def _absolute(raw: str) -> Path:
    """Make a path absolute and tidy without following a symbolic link.

    Returns:
        The path as written, joined to the working folder when it is relative.

    """
    return Path(os.path.normpath(Path.cwd() / Path(raw).expanduser()))


def tier_repos(manifest: Manifest, local: dict[str, LocalRepo]) -> list[TierRepo]:
    """List every clone on disk whose manifest entry records a tier.

    Returns:
        The repositories, sorted by path.

    """
    entries = manifest.entries()
    repos = [
        TierRepo(name, r.path, str(entries[name]["tier"]))
        for name, r in local.items()
        if name in entries and entries[name].get("tier") in TIERS
    ]
    return sorted(repos, key=lambda t: str(t.path))


def tier_of_path(repos: list[TierRepo], paths: tuple[Path, ...]) -> TierAnswer:
    """Find the repository that contains a path, and its recorded tier.

    `paths` is the path as given and its real path. A path inside a clone, a clone's `.worktrees/`
    included, belongs to that clone. A path in a linked worktree anywhere else belongs to the
    clone that git names as its common directory.

    Returns:
        The answer; `repo` is None when no recorded repository contains the path, and `toplevel`
        then names the git clone that does, when there is one.

    """
    path = paths[-1]
    inside = [
        (len(c.parts), r, p.relative_to(c)) for r in repos for c in r.paths() for p in paths if p == c or c in p.parents
    ]
    if inside:
        _, repo, rel = max(inside, key=operator.itemgetter(0))
        return TierAnswer(paths[0], repo, rel.parts[:1] == (WORKTREES_LINE.rstrip("/"),), None)
    start = next((p for p in (path, *path.parents) if p.is_dir()), None)
    common = git_out(start, "rev-parse", "--path-format=absolute", "--git-common-dir") if start else None
    top = git_out(start, "rev-parse", "--show-toplevel") if start else None
    main = Path(common).parent.resolve() if common and Path(common).name == ".git" else None
    owner = next((r for r in repos if main in r.paths()), None)
    return TierAnswer(paths[0], owner, owner is not None, Path(top).resolve() if top else None)


def cmd_naming(args: argparse.Namespace, cfg: Config) -> int:
    """Check one repository name with the naming command, and show the kind and tokens it read.

    Read-only. The naming command (`ATW_NAMING_COMMAND`) answers the check; the report adds the
    space and folder the config's placement gives the name.

    Returns:
        0 when the naming command accepts the name as a repository name, else 1.

    """
    name: str = args.name
    check = cfg.check(name)
    space = cfg.expected_space(name)
    base = cfg.deprecated_base(name)
    folder = cfg.placement_folder(space, base) if check.valid else ""
    missing = cfg.placement_missing(space, base) if check.valid else None
    repo_type = cfg.repository_type(cfg.deprecated_base(name)) if check.valid else None
    data: dict[str, object] = {
        "name": name,
        "valid": check.valid,
        "kind": check.kind,
        "tokens": check.tokens,
        "type": repo_type,
        "space": space,
        "folder": folder,
        "placement_missing": missing,
        "problem": None if check.valid else check.problem,
    }
    emit(
        args,
        data,
        lambda: (
            f"{name}: valid {check.kind} name"
            + (f", type {repo_type}" if repo_type else "")
            + f"; space {space}"
            + (f", folder {folder}" if folder else "")
            + (f"\nmissing placement entry: {missing}" if missing else "")
            if check.valid
            else f"{name}: refused, {check.problem}"
        ),
    )
    return 0 if check.valid else 1


def cmd_tier(args: argparse.Namespace, cfg: Config) -> int:
    """Say which tier the repository containing a path is in.

    Returns:
        0 when a repository that records a tier contains the path, else 1.

    """
    repos = tier_repos(Manifest(cfg.manifest, GitHub(cfg, use_cache=True)), discover(cfg)[0])
    given = _absolute(expand_env(args.path))
    got = tier_of_path(repos, tuple(dict.fromkeys((given, given.resolve()))))
    where = got.repo.path if got.repo else got.toplevel
    data: dict[str, object] = {
        "path": str(got.path),
        "repository": got.repo.name if got.repo else None,
        "repository_path": str(where) if where else None,
        "tier": got.repo.tier if got.repo else None,
        "linked_worktree": got.linked_worktree,
    }
    emit(
        args,
        data,
        lambda: (
            f"{data['path']}: {data['repository'] or 'no repository that records a tier'}"
            + (f" is {data['tier']}" if data["tier"] else "")
        ),
    )
    return 0 if got.repo else 1


def cmd_tiers(args: argparse.Namespace, cfg: Config) -> int:
    """List every repository on disk whose manifest entry records a tier.

    Returns:
        0.

    """
    repos = tier_repos(Manifest(cfg.manifest, GitHub(cfg, use_cache=True)), discover(cfg)[0])
    data: dict[str, object] = {
        "repositories": [{"name": r.name, "path": str(r.path), "tier": r.tier} for r in repos],
    }
    emit(
        args,
        data,
        lambda: "\n".join(
            [f"{len(repos)} repositories record a tier"] + [f"  {r.tier:8} {r.name}  {r.path}" for r in repos],
        ),
    )
    return 0


def cmd_set_tier(args: argparse.Namespace, cfg: Config) -> int:
    """Record a repository's tier in the manifest, log it, and commit it.

    Returns:
        0.

    Raises:
        PolyrepoError: when the manifest has no entry for the repository.

    """
    man = Manifest(cfg.manifest, GitHub(cfg, use_cache=True))
    entry = man.entries().get(args.repo)
    if entry is None:
        msg = f"the manifest has no entry for {args.repo!r}"
        raise PolyrepoError(msg)
    before = entry.get("tier")
    data: dict[str, object] = {"repo": args.repo, "tier": args.tier, "was": before, "changed": before != args.tier}
    if before != args.tier:
        man.set_field(args.repo, "tier", args.tier, "lifecycle")
        man.save()
        note_change(cfg, "polyrepo set-tier", [f"{args.repo}: tier {before or '(none)'} -> {args.tier}"])
    finish_records(cfg, data)
    emit(
        args,
        data,
        lambda: (
            f"{args.repo}: tier {args.tier}"
            + ("" if data["changed"] else " (unchanged)")
            + "".join(_records_line(data))
        ),
    )
    return 0


# --------------------------------------------------------------------------------------------
# beads fleet list: `repos.additional` in the control repo's beads config. The beads
# fleet watcher watches the `.beads` folder of every path listed there, so the list must
# name every active repo that has one, and nothing else.

_FLEET_ITEM = re.compile(
    r"""^(?P<indent>\s*)-\s*(?P<q>["']?)(?P<path>[^"'#\s][^"'#]*?)(?P=q)\s*(?:#.*)?$""",
)


def fleet_file(cfg: Config) -> Path:
    """Return the beads config that holds the fleet list (config `beads.fleet_config`).

    Returns:
        The path; by default `.beads/config.yaml` beside the steward's folder.

    """
    return cfg.setting_path("beads", "fleet_config", "../.beads/config.yaml")


def _fleet_norm(base: Path, raw: str) -> str:
    return os.path.normpath(base / Path(raw).expanduser())


def _fleet_block(lines: list[str]) -> tuple[int, int] | None:
    """Find the item lines of `repos.additional`.

    Returns:
        (first line after `additional:`, one past its last item), or None when absent.

    """
    top = next(
        (i for i, ln in enumerate(lines) if re.match(r"^repos:\s*(#.*)?$", ln)),
        None,
    )
    if top is None:
        return None
    head = None
    for i in range(top + 1, len(lines)):
        if lines[i].strip() and not lines[i][0].isspace():
            break
        if re.match(r"^\s+additional:\s*(#.*)?$", lines[i]):
            head = i
            break
    if head is None:
        return None
    indent = len(lines[head]) - len(lines[head].lstrip())
    end = head + 1
    for i in range(head + 1, len(lines)):
        s = lines[i].strip()
        if not s or s.startswith("#"):
            continue
        cur = len(lines[i]) - len(lines[i].lstrip())
        if cur < indent or (cur == indent and not s.startswith("-")):
            break
        end = i + 1
    return head + 1, end


def fleet_paths(cfg: Config) -> dict[str, str]:
    """Read the fleet list.

    Returns:
        Each listed path, normalized and absolute, mapped to the entry as written.

    """
    f = fleet_file(cfg)
    if not f.is_file():
        return {}
    lines = f.read_text().splitlines()
    blk = _fleet_block(lines)
    if blk is None:
        return {}
    out = {}
    for ln in lines[blk[0] : blk[1]]:
        m = _FLEET_ITEM.match(ln)
        if m:
            out[_fleet_norm(f.parent.parent, m.group("path"))] = m.group("path")
    return out


type _FleetItem = tuple[int, str, str, re.Match[str]]


@dataclasses.dataclass
class _FleetDoc:
    """The fleet list file's lines and the parsed items of its `repos.additional` list."""

    path: Path
    base: Path
    lines: list[str]
    blk: tuple[int, int] | None
    items: list[_FleetItem]
    listed: set[str]

    @classmethod
    def read(cls, f: Path) -> _FleetDoc:
        """Read the fleet list file and parse its items.

        Returns:
            The parsed file.

        """
        base = f.parent.parent
        lines = f.read_text(encoding="utf-8").splitlines(keepends=True)
        blk = _fleet_block([ln.rstrip("\n") for ln in lines])
        items: list[_FleetItem] = []
        if blk:
            for i in range(*blk):
                m = _FLEET_ITEM.match(lines[i].rstrip("\n"))
                if m:
                    items.append(
                        (i, _fleet_norm(base, m.group("path")), m.group("path"), m),
                    )
        return cls(f, base, lines, blk, items, {n for _, n, _, _ in items})

    def entry(self, p: Path) -> str:
        """Return the fleet list entry for a repo folder.

        Returns:
            The folder relative to the control repo, with a trailing slash.

        """
        return os.path.relpath(p, self.base).replace(os.sep, "/").rstrip("/") + "/"

    def rewrite(self, drop: set[str], swap: dict[str, Path]) -> tuple[dict[int, str], list[str]]:
        """Remove the dropped items and replace the swapped ones.

        Returns:
            The new text of every item line (empty when removed), and one line per change.

        """
        changes: list[str] = []
        out = {i: self.lines[i] for i, *_ in self.items}
        for i, n, raw, m in self.items:
            if n in drop:
                out[i] = ""
                changes.append(f"removed {raw}")
            elif n in swap and os.path.normpath(swap[n]) in self.listed:
                out[i] = ""
                changes.append(f"removed {raw} ({self.entry(swap[n])} is already listed)")
            elif n in swap:
                out[i] = f"{m.group('indent')}- {m.group('q')}{self.entry(swap[n])}{m.group('q')}\n"
                changes.append(f"replaced {raw} with {self.entry(swap[n])}")
        return out, changes

    def insertions(
        self,
        add: Iterable[Path],
        swap: dict[str, Path],
        kept: list[_FleetItem],
    ) -> tuple[dict[int, list[str]], list[str]]:
        """Place each added repo beside the kept entries in the same folder, in name order.

        Returns:
            The lines to insert before each line index, and one line per entry added.

        Raises:
            PolyrepoError: when an entry must be added and the file has no `repos.additional`.

        """
        before: dict[int, list[str]] = {}
        changes: list[str] = []
        for p in add:
            new, want = self.entry(p), os.path.normpath(p)
            if want in self.listed or want in {os.path.normpath(v) for v in swap.values()}:
                continue
            if self.blk is None:
                msg = f"{self.path} has no repos.additional list to add {new} to"
                raise PolyrepoError(msg)
            tmpl = kept[0][3] if kept else None
            line = (
                f"{tmpl.group('indent')}- {tmpl.group('q')}{new}{tmpl.group('q')}\n" if tmpl else f'        - "{new}"\n'
            )
            before.setdefault(_fleet_insert_at(kept, new, want, self.blk[1]), []).append(line)
            self.listed.add(want)
            changes.append(f"added {new}")
        return before, changes


def _fleet_insert_at(kept: list[_FleetItem], new: str, want: str, end: int) -> int:
    """Choose the line a new fleet entry goes before.

    Returns:
        Before the first later-named entry in the same folder, else after that folder's last
        entry, else after the last entry, else at the end of the list.

    """
    same = [k for k in kept if Path(k[1]).parent == Path(want).parent]
    later = [k for k in same if k[2].lower() > new.lower()]
    if later:
        return later[0][0]
    if same:
        return same[-1][0] + 1
    return kept[-1][0] + 1 if kept else end


def fleet_edit(
    cfg: Config,
    remove: Iterable[Path] = (),
    add: Iterable[Path] = (),
    replace: dict[Path, Path] | None = None,
) -> list[str]:
    """Remove, add or replace fleet list entries, editing the file's lines in place.

    The file is read immediately before it is written, so a concurrent edit to another
    entry is kept; comments and every other line are left as they are. A new entry goes
    beside the entries in the same folder, in name order. Adding to a file with no
    `repos.additional` propagates the PolyrepoError of `_FleetDoc.insertions`.

    Returns:
        One line per change made (none when the list already says it).

    """
    f = fleet_file(cfg)
    if not f.is_file():
        return []
    doc = _FleetDoc.read(f)
    swap = {os.path.normpath(o): n for o, n in (replace or {}).items()}
    out, changes = doc.rewrite({os.path.normpath(p) for p in remove}, swap)
    kept = [it for it in doc.items if out[it[0]]]
    before, added = doc.insertions(add, swap, kept)
    changes += added
    if not changes:
        return []
    text: list[str] = []
    for i, ln in enumerate(doc.lines):
        text.extend(before.get(i, []))
        text.append(out.get(i, ln))
    text.extend(before.get(len(doc.lines), []))
    f.write_text("".join(text))
    return changes


def fleet_after_rename(cfg: Config, old: Path, new: Path, active: bool) -> list[str]:
    """Keep the fleet list true after a repo folder moved from old to new.

    An active repo's entry is replaced in place (or added when it was missing and the repo
    has a `.beads` folder); a deprecated repo's entry is removed.

    Returns:
        One line per change made.

    """
    if not active:
        return fleet_edit(cfg, remove=[old, new])
    if old != new and os.path.normpath(old) in fleet_paths(cfg):
        return fleet_edit(cfg, replace={old: new})
    return fleet_edit(cfg, add=[new]) if (new / ".beads").is_dir() else []


# --------------------------------------------------------------------------------------------
# output


def emit(
    args: argparse.Namespace,
    data: Mapping[str, object],
    text: Callable[[], str],
) -> None:
    """Print JSON or text."""
    if args.json:
        sys.stdout.write(json.dumps(data, indent=2, default=str) + "\n")
    else:
        sys.stdout.write(text() + "\n")


def _status_line(rec: dict[str, object]) -> str:
    parts = [f"{rec['name']}  [{rec['space'] or '-'}]  {rec['lifecycle']}"]
    if _map(rec["present"], "present")["disk"]:
        parts.extend((f"branch {rec['branch']}", f"uncommitted {rec['uncommitted']}"))
        lc = _map(rec["last_commit"] or {}, "last_commit")
        if lc:
            parts.append(
                f"last {str(lc['date'])[:10]} {str(lc['sha'])[:8]} {str(lc['subject'])[:60]!r}",
            )
        m = _map(rec["main"] or {}, "main")
        if m and m["fetch_error"]:
            parts.append(f"fetch failed: {m['fetch_error']}")
        elif m and m["ahead"] is not None:
            parts.append(
                "main = origin/main" if m["up_to_date"] else f"main +{m['ahead']}/-{m['behind']} vs origin/main",
            )
        elif m and m["sha"] and not m["origin_sha"]:
            parts.append("main not on origin")
    else:
        parts.append("not on disk")
    g = _map(rec["github"] or {}, "github")
    if g:
        parts.append(
            f"GitHub pushed {str(g['pushed_at'])[:10]}{' archived' if g['archived'] else ''}",
        )
    else:
        parts.append("not on GitHub")
    return "  ".join(parts)


# --------------------------------------------------------------------------------------------
# commands


def resolve_names(
    known: Iterable[str],
    local: dict[str, LocalRepo],
    wanted: list[str],
) -> list[str]:
    """Resolve repo names (any case) or paths inside a repo to known repo names.

    Returns:
        Canonical names, in the order given.

    Raises:
        PolyrepoError: when an argument names no known repo.

    """
    lower = {n.lower(): n for n in known}
    out = []
    for w in wanted:
        n = lower.get(w.lower())
        p = Path(w).expanduser()
        if n is None and p.exists():
            p = p.resolve()
            n = next(
                (k for k, r in local.items() if r.path == p or r.path in p.parents),
                None,
            )
        if n is None:
            msg = f"no repo named {w!r}"
            raise PolyrepoError(msg)
        out.append(n)
    return out


def cmd_reconcile(args: argparse.Namespace, cfg: Config) -> int:
    """Compare disk, GitHub and the manifest; with --fix, repair every mechanical finding.

    Returns:
        0 when no finding is left open, else 1.

    """
    t0 = time.time()
    st = gather(cfg, fetch=not args.no_fetch, use_cache=not args.no_cache)
    findings = reconcile(st)
    if args.fix:
        apply_fixes(st, findings, args.dry_run)
    open_ = [f for f in findings if f.status in {"open", "failed", "planned"}]
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.kind] = counts.get(f.kind, 0) + 1
    data = {
        "root": str(cfg.root),
        "repos_on_disk": len(st.local),
        "manifest_entries": len(st.manifest.entries()),
        "findings": [f.as_dict() for f in findings],
        "counts": counts,
        "open": len(open_),
        "fixed": sum(f.status == "fixed" for f in findings),
        "elapsed_s": round(time.time() - t0, 1),
    }
    finish_records(cfg, data)

    def text() -> str:
        lines = [
            (
                f"{len(st.local)} repos on disk, {len(st.manifest.entries())} manifest entries, "
                f"{len(findings)} findings ({data['fixed']} fixed) in {data['elapsed_s']}s"
            ),
        ]
        for f in findings:
            tag = f.status if f.status != "open" else ("fixable" if f.fix else "judgment")
            lines.append(
                f"  [{f.kind}] {f.repo}: {f.detail}  ({tag}{': ' + f.fix if f.fix else ''})",
            )
            if f.error:
                lines.append(f"      error: {f.error}")
        return "\n".join([*lines, *_records_line(data)])

    emit(args, data, text)
    return 1 if open_ else 0


def _records_line(data: Mapping[str, object]) -> list[str]:
    rec = _map(data.get("records") or {}, "records")
    if not rec:
        return []
    err = f": {rec['error']}" if rec.get("error") else ""
    return [f"steward files {rec['status']}{err}"]


def cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    """Report live git and GitHub state for the named repos, or all of them.

    Returns:
        0.

    """
    st = gather(cfg, fetch=not args.no_fetch, use_cache=not args.no_cache)
    names = st.resolve(args.repos) if args.repos else sorted(st.local, key=str.lower)
    recs = [st.record(n) for n in names]

    def text() -> str:
        lines = []
        for rec in recs:
            lines.append(_status_line(rec))
            if args.repos:
                lines.extend(f"    {f}" for f in _strs(rec["uncommitted_files"] or [], "uncommitted_files"))
        return "\n".join(lines)

    emit(args, {"repos": recs}, text)
    return 0


def cmd_inventory(args: argparse.Namespace, cfg: Config) -> int:
    """Report the full record of every repo on disk.

    --all adds every other repo the manifest records. --name keeps only the repo with that
    name, compared without case; `repos` is empty when no repo has it, and git facts are
    collected (and a fetch run) for that repo alone. Deprecated and archived repos are left out
    unless --include-inactive is given or --name names one.

    Returns:
        0.

    """
    st = gather(cfg, fetch=not args.no_fetch, use_cache=not args.no_cache, only=args.name or None)
    names = st.tracked_names() if args.all else sorted(st.local, key=str.lower)
    if args.name:
        names = [n for n in names if n.casefold() == args.name.casefold()]
    recs = [st.record(n) for n in names]
    if not (args.include_inactive or args.name):
        recs = [r for r in recs if r["lifecycle"] not in LIFECYCLES_INACTIVE]
    data = {
        "root": str(cfg.root),
        "count": len(recs),
        "on_disk": len(st.local),
        "repos": recs,
    }
    emit(args, data, lambda: "\n".join(_status_line(r) for r in recs))
    return 0


def _wants_inactive(args: argparse.Namespace) -> bool:
    """Say whether a listing should include deprecated and archived repos.

    A listing hands batch work its list of repos, so it holds active repos only unless the
    caller asks for the inactive ones with --include-inactive or names a lifecycle.

    Returns:
        True when deprecated and archived repos belong in the listing.

    """
    return bool(getattr(args, "include_inactive", False) or getattr(args, "lifecycle", None))


def cmd_list(args: argparse.Namespace, cfg: Config) -> int:
    """List repos, filtered by group, lifecycle or space; active repos unless asked otherwise.

    Returns:
        0.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    recs = [st.record(n) for n in st.tracked_names()]
    if not _wants_inactive(args):
        recs = [r for r in recs if r["lifecycle"] not in LIFECYCLES_INACTIVE]
    if args.group:
        recs = [r for r in recs if args.group in _strs(r["groups"], "groups")]
    if args.lifecycle:
        recs = [r for r in recs if r["lifecycle"] == args.lifecycle]
    if args.space:
        recs = [r for r in recs if r["space"] == args.space]
    rows = [
        {
            "name": r["name"],
            "space": r["space"],
            "lifecycle": r["lifecycle"],
            "tier": r["tier"],
            "path": r["path"],
        }
        for r in recs
    ]
    emit(
        args,
        {"count": len(rows), "repos": rows},
        lambda: "\n".join(f"{r['name']}  [{r['space'] or '-'}]  {r['lifecycle']}  {r['tier'] or '-'}" for r in rows),
    )
    return 0


def _lookup(rec: dict[str, object], attr: str) -> object:
    cur: object = rec
    for part in attr.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _matches(value: object, op: str, want: str) -> bool:
    if isinstance(value, list):
        return any(_matches(v, op, want) for v in value)
    if isinstance(value, dict):
        return any(_matches(v, op, want) for v in value.values())
    s = "" if value is None else str(value).lower()
    if op == "~":
        return re.search(want, "" if value is None else str(value), re.IGNORECASE) is not None
    return s == want.lower()


def cmd_search(args: argparse.Namespace, cfg: Config) -> int:
    """Find repos whose record matches every attr=value (equality) or attr~regex term.

    Deprecated and archived repos are left out unless --include-inactive is given or a term
    names the lifecycle.

    Returns:
        0.

    Raises:
        PolyrepoError: when a term has neither = nor ~.

    """
    terms = []
    for t in args.terms:
        m = re.match(r"^([A-Za-z0-9_.]+)(=|~)(.*)$", t)
        if not m:
            msg = f"search term {t!r} is not attr=value or attr~regex"
            raise PolyrepoError(msg)
        terms.append(m.groups())
    st = gather(cfg, fetch=args.fetch, use_cache=not args.no_cache)
    recs = [st.record(n) for n in st.tracked_names()]
    if not (args.include_inactive or any(a == "lifecycle" for a, _, _ in terms)):
        recs = [r for r in recs if r["lifecycle"] not in LIFECYCLES_INACTIVE]
    hits = [r for r in recs if all(_matches(_lookup(r, a), op, v) for a, op, v in terms)]
    emit(
        args,
        {"count": len(hits), "repos": hits},
        lambda: "\n".join(_status_line(r) for r in hits),
    )
    return 0


# --------------------------------------------------------------------------------------------
# actions: grep, rebase, create, deprecate, agents-sync, templates-check

REBASE_OK = ("up-to-date", "fast-forwarded")


def _local_repos(
    cfg: Config,
    names: list[str] | None = None,
    space: str | None = None,
) -> list[LocalRepo]:
    """Return the repos on disk, optionally narrowed to names (or paths) and one app space.

    A repo whose creation is unfinished is left out: a commit or a registration would keep
    `create` from finishing it. A name that is not a repo on disk propagates the PolyrepoError
    of `resolve_names`, and a named unfinished one that of `_refuse_unfinished`.

    Returns:
        The repos, sorted by name.

    """
    local, _ = discover(cfg)
    chosen = [local[n] for n in resolve_names(local, local, names)] if names else list(local.values())
    if names:
        _refuse_unfinished(chosen)
    picked = [r for r in chosen if not create_unfinished(r.path)]
    if space:
        picked = [r for r in picked if r.space == space]
    return sorted(picked, key=lambda r: r.name.lower())


# grep -----------------------------------------------------------------------------------------


def cmd_grep(args: argparse.Namespace, cfg: Config) -> int:
    """Search every repo on disk (or one space, or named repos) with rg.

    Returns:
        rg's status: 0 matches, 1 no match.

    Raises:
        PolyrepoError: when there is nothing to search or rg fails.

    """
    repos = _local_repos(cfg, args.repo, args.space)
    if not repos:
        msg = "no repos to search"
        raise PolyrepoError(msg)
    rels = {_grep_path(cfg, r.path): r.name for r in repos}
    cp = run(_rg_argv(args, list(rels)), cwd=cfg.root, timeout=300)
    if cp.returncode not in {0, 1}:
        msg = f"rg failed: {_last_line(cp)}"
        raise PolyrepoError(msg)
    if not args.json:
        sys.stdout.write(cp.stdout)
        return cp.returncode
    matches = _rg_matches(cp.stdout, rels)
    if args.files:
        files = sorted({(m["repo"], m["file"]) for m in matches}, key=str)
        data: dict[str, object] = {
            "count": len(files),
            "files": [{"repo": r, "file": f} for r, f in files],
        }
    else:
        data = {"count": len(matches), "matches": matches}
    sys.stdout.write(json.dumps(data, indent=2) + "\n")
    return 0 if matches else 1


def _grep_path(cfg: Config, path: Path) -> str:
    """Return the path rg searches a repo at: relative to the root it runs in, or absolute outside it.

    Returns:
        The path.

    """
    return path.relative_to(cfg.root).as_posix() if path.is_relative_to(cfg.root) else path.as_posix()


def _rg_argv(args: argparse.Namespace, rels: list[str]) -> list[str]:
    """Build the rg command line for a grep over the repo folders rels.

    Returns:
        The argv.

    """
    argv = ["rg", "--no-config", "--color=never", "--glob", "!.worktrees"]
    for g in args.glob or []:
        argv += ["--glob", g]
    for flag, on in (
        ("-i", args.ignore_case),
        ("-F", args.fixed_strings),
        ("-w", args.word),
    ):
        if on:
            argv.append(flag)
    if args.json:
        argv.append("--json")
    elif args.files:
        argv.append("--files-with-matches")
    else:
        argv += ["--line-number", "--with-filename"]
    argv += ["-e", args.pattern, "--", *rels]
    return argv


def _rg_matches(stdout: str, rels: dict[str, str]) -> list[dict[str, object]]:
    """Parse rg --json output into one record per matching line.

    Returns:
        One {repo, file, line, text} per match.

    """
    matches: list[dict[str, object]] = []
    for ln in stdout.splitlines():
        ev = json.loads(ln)
        if ev.get("type") != "match":
            continue
        d = ev["data"]
        rel = d["path"].get("text", "")
        top = next((k for k in rels if rel.startswith(k + "/")), None)
        matches.append(
            {
                "repo": rels[top] if top else None,
                "file": rel[len(top) + 1 :] if top else rel,
                "line": d["line_number"],
                "text": d["lines"].get("text", "").rstrip("\n"),
            },
        )
    return matches


# rebase ---------------------------------------------------------------------------------------


def origin_default_branch(repo: Path) -> str | None:
    """Name the repository's default branch as origin/HEAD records it, asking GitHub when it is not recorded.

    Returns:
        The branch name (for example `main` or `develop`), or None when origin names none.

    Raises:
        PolyrepoError: When origin/HEAD is not recorded and `git remote set-head origin --auto` fails.

    """
    ref = git_out(repo, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    if not ref:
        cp = git(repo, "remote", "set-head", "origin", "--auto")
        if cp.returncode != 0:
            raise PolyrepoError(_last_line(cp))
        ref = git_out(repo, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    return ref.removeprefix("origin/") if ref else None


def _fetched_default_branch(r: LocalRepo) -> str | dict[str, object]:
    """Fetch origin and name the repository's default branch.

    Returns:
        The branch name, or {status, detail} saying why there is none (no origin, fetch failed,
        origin/HEAD names no branch).

    """
    if not git_out(r.path, "remote", "get-url", "origin"):
        return {"status": "no-origin"}
    err = fetch_origin(r.path)
    if err:
        return {"status": "fetch-failed", "detail": err}
    try:
        b = origin_default_branch(r.path)
    except PolyrepoError as exc:
        return {"status": "no-default-branch", "detail": str(exc)}
    return b if b is not None else {"status": "no-default-branch", "detail": "origin/HEAD names no branch"}


def rebase_one(r: LocalRepo) -> dict[str, object]:
    """Fetch origin and fast-forward the default branch (origin/HEAD) to its origin copy.

    Stops on a dirty tree or a branch that has diverged from its origin copy.

    Returns:
        {repo, path, branch, status, ...}; status is one of REBASE_OK or the reason it stopped.

    """
    res: dict[str, object] = {"repo": r.name, "path": str(r.path)}
    found = _fetched_default_branch(r)
    if isinstance(found, dict):
        return {**res, **found}
    b = found
    res["branch"] = b
    wt = worktree_on(git, r.path, b)
    files = _dirty_files(wt) if wt is not None else []
    if files:
        return {**res, "worktree": str(wt), "status": "dirty", "files": files}
    _, _, ahead, behind = main_vs_origin(r.path, b)
    if ahead and behind:
        detail = f"{b} has diverged from origin/{b}"
        return {**res, "ahead": ahead, "behind": behind, "status": "diverged", "detail": detail}
    return _advance_branch(r, b, res)


def _advance_branch(r: LocalRepo, b: str, res: dict[str, object]) -> dict[str, object]:
    """Bring a branch up to its origin copy as last fetched, where it is checked out or not.

    Returns:
        res with ahead, behind and the status (one of REBASE_OK or the reason it stopped).

    """
    main, om, a, bh = main_vs_origin(r.path, b)
    if not main or not om:
        return {**res, "status": "no-branch", "detail": f"no {b} or no origin/{b}"}
    ahead, behind = a or 0, bh or 0
    res.update(ahead=ahead, behind=behind)
    if behind == 0:
        return {**res, "status": "up-to-date"}
    return _advance_main(r, b, res, (main, om))


def _dirty_files(tree: Path) -> list[str]:
    """List the tracked files with uncommitted changes in a working tree.

    Returns:
        The paths git status reports, untracked files excluded.

    """
    out = git(tree, "status", "--porcelain=v1", "--untracked-files=no").stdout
    return [ln[3:] for ln in out.splitlines() if ln.strip()]


def _advance_main(r: LocalRepo, b: str, res: dict[str, object], refs: tuple[str, str]) -> dict[str, object]:
    """Bring a branch that is behind its origin copy up to it, where it is checked out or not.

    `refs` is (branch, origin/branch) as commit ids; res carries ahead and behind.

    Returns:
        res with the status, and the worktree when the branch is checked out.

    """
    wt = worktree_on(git, r.path, b)
    if wt is None:
        return _advance_unchecked_out(r, b, res, refs)
    res["worktree"] = str(wt)
    files = _dirty_files(wt)
    if files:
        return {**res, "status": "dirty", "files": files}
    if res["ahead"] == 0:
        cp = git(wt, "merge", "--ff-only", "--quiet", f"refs/remotes/origin/{b}")
        if cp.returncode != 0:
            return {**res, "status": "failed", "detail": _last_line(cp)}
        return {**res, "status": "fast-forwarded", "behind": 0}
    cp = git(wt, "rebase", f"refs/remotes/origin/{b}", timeout=300)
    if cp.returncode != 0:
        conflicts = git_out(wt, "diff", "--name-only", "--diff-filter=U") or ""
        git(wt, "rebase", "--abort")
        return {
            **res,
            "status": "conflict",
            "files": conflicts.splitlines(),
            "detail": "rebase aborted; main is as it was",
        }
    return {**res, "status": "rebased", "behind": 0}


def _advance_unchecked_out(r: LocalRepo, b: str, res: dict[str, object], refs: tuple[str, str]) -> dict[str, object]:
    """Fast-forward a branch no worktree has checked out, unless it has diverged.

    Returns:
        res with the status.

    """
    main, om = refs
    if res["ahead"]:
        return {
            **res,
            "status": "not-checked-out",
            "detail": f"{b} has diverged and is not checked out in any worktree",
        }
    cp = git(r.path, "update-ref", f"refs/heads/{b}", om, main)
    if cp.returncode != 0:
        return {**res, "status": "failed", "detail": _last_line(cp)}
    return {**res, "status": "fast-forwarded", "behind": 0}


def cmd_rebase(args: argparse.Namespace, cfg: Config) -> int:
    """Fast-forward each named repo's default branch (origin/HEAD) to its origin copy, or every repo's.

    Returns:
        0 when every repo ended up to date, else 1.

    Raises:
        PolyrepoError: when neither repos nor --all are given.

    """
    if not args.repos and not args.all:
        msg = "name one or more repos, or pass --all"
        raise PolyrepoError(msg)
    repos = _local_repos(cfg, None if args.all else args.repos)
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(rebase_one, repos))
    bad = [x for x in results if x["status"] not in REBASE_OK]

    def text() -> str:
        lines = []
        for x in results:
            extra = "; ".join(
                s for s in (str(x.get("detail") or ""), ", ".join(_strs(x.get("files") or [], "files"))) if s
            )
            branch = f" ({x['branch']})" if x.get("branch") else ""
            lines.append(f"{x['repo']}{branch}: {x['status']}{'  ' + extra if extra else ''}")
        return "\n".join(lines)

    emit(args, {"repos": results, "stopped": len(bad)}, text)
    return 1 if bad else 0


# sweep-branches -------------------------------------------------------------------------------


def _branch_record(b: Branch, dry_run: bool) -> dict[str, object]:
    """Build the JSON record of one judged branch.

    Returns:
        The branch, its worktree, what happened to it and why.

    """
    return {
        "branch": b.name,
        "worktree": b.worktree,
        "outcome": outcome(b, dry_run=dry_run),
        "landed": b.landed,
        "kept": b.kept,
        "pr": b.pr,
        "pr_state": b.pr_state,
        "removed_worktree": b.removed_worktree,
        "deleted_branch": b.deleted_branch,
        "deleted_remote": b.deleted_remote,
        "failures": b.failures,
    }


def _sweep_lines(rec: dict[str, object]) -> list[str]:
    """Format one repository's sweep for the text report.

    Returns:
        The repository's line and one line per branch and note; none when it had nothing to report.

    """
    branches = [_map(b, "branch") for b in _seq(rec["branches"], "branches")]
    notes = _strs(rec["notes"], "notes")
    if not branches and not notes:
        return []
    counts: dict[str, int] = {}
    for b in branches:
        counts[str(b["outcome"])] = counts.get(str(b["outcome"]), 0) + 1
    lines = [f"{rec['repo']}: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no branches")]
    lines.extend(f"    note: {n}" for n in notes)
    for b in branches:
        why = b["kept"] or (f"landed ({b['landed']})" if b["landed"] else "")
        lines.append(f"    {b['outcome']:12} {b['branch']}  {why}".rstrip())
        lines.extend(f"        failed: {f}" for f in _strs(b["failures"], "failures"))
    return lines


def _sweep_record(s: RepoSweep, dry_run: bool) -> dict[str, object]:
    """Build the JSON record of one repository's sweep.

    Returns:
        The repository, its default branch, its notes and its judged branches.

    """
    return {
        "repo": s.repo,
        "default_branch": s.default,
        "notes": s.notes,
        "branches": [_branch_record(b, dry_run) for b in s.branches],
    }


def cmd_sweep_branches(args: argparse.Namespace, cfg: Config) -> int:
    """Remove the finished branches and worktrees of every active repo, or of the named ones.

    A local branch is finished when its work is on origin/<default>. git decides first, from the
    fetch this command shares with `status` (no second fetch while it is current); one GitHub
    GraphQL call settles up to 25 of the branches git could not, across repositories. A finished
    branch loses its worktree, local branch and GitHub branch, unless its worktree has uncommitted
    changes or changed within the last hour, or GitHub's branch holds work the default branch lacks;
    open pull requests and unlanded work are kept and listed.

    Returns:
        0 when nothing failed, else 1.

    """
    st = gather(cfg, fetch=not args.no_fetch, use_cache=not args.no_cache)
    names = st.resolve(args.repo) if args.repo else sorted(st.local, key=str.lower)
    chosen = [n for n in names if n in st.local and st.lifecycle(n) not in LIFECYCLES_INACTIVE]
    if args.space:
        chosen = [n for n in chosen if st.local[n].space == args.space]
    repos: list[tuple[str, Path, str, str | None]] = []
    for n in chosen:
        parsed = parse_github_url(st.local[n].origin_url)
        repos.append((n, st.local[n].path, cfg.default_branch, f"{parsed[0]}/{parsed[1]}" if parsed else None))
    sweeps, calls = sweep_all(repos, dry_run=args.dry_run)
    for s in sweeps:
        if st.local[s.repo].fetch_error:
            s.notes.append(f"fetch failed: {st.local[s.repo].fetch_error}")
    recs = [_sweep_record(s, args.dry_run) for s in sweeps]
    totals: dict[str, int] = {}
    for s in sweeps:
        for b in s.branches:
            key = outcome(b, dry_run=args.dry_run).replace("-", "_")
            totals[key] = totals.get(key, 0) + 1
    failed = any(b.failures for s in sweeps for b in s.branches)

    def text() -> str:
        lines = [ln for rec in recs for ln in _sweep_lines(rec)]
        summary = ", ".join(f"{k.replace('_', '-')} {v}" for k, v in sorted(totals.items())) or "no branches to judge"
        lines.append(f"{len(recs)} repos: {summary}; {calls} GitHub call(s) for pull requests")
        return "\n".join(lines)

    emit(args, {"dry_run": args.dry_run, "github_calls": calls, "totals": totals, "repos": recs}, text)
    return 1 if failed else 0


# create ---------------------------------------------------------------------------------------


def _templates(cfg: Config) -> tuple[Path, dict[str, object]]:
    """Return the templates folder and the templates settings.

    Returns:
        (folder, settings).

    """
    return (
        cfg.setting_path("templates", "dir", "../repositories/templates"),
        _map(cfg.raw.get("templates") or {}, "config templates"),
    )


def _service_name(cfg: Config, name: str) -> str:
    """Return the template's service_name: the repo name without its project prefix.

    The prefix is the project token the naming command reads in a repository of a project, so
    every project (for example acme-, shared-, marketing-) is stripped the same way, and the
    camelCase domain keeps its case because the templates' validators require it.

    Returns:
        The name after the project prefix, or the name unchanged when the naming command reads
        it as no repository of a project.

    """
    project = cfg.check(name).tokens.get(ROLE_PROJECT) if cfg.is_application_name(name) else None
    return name.removeprefix(f"{project}-") if project else name


NAMING_KIND_API = "api-gateway-rest-api"
NAMING_KIND_SSM = "ssm-parameter"
SSM_PREFIX_PARAMETER = "prefix"
"""The parameter name the SSM prefix is built with: the prefix is that parameter's path without it."""


def _resource_names(name: str, domain: str, api: bool) -> dict[str, str]:
    """Return the REST API name and the SSM parameter prefix the naming command gives a repository.

    The SSM prefix is the path of a parameter of the repository's namespace (its domain), built by
    the naming command, without the parameter's own last segment.

    Args:
        name: The repository name.
        domain: Its domain token, as the naming command reads it.
        api: Whether to ask for the REST API name as well.

    Returns:
        `ssm_prefix`, and `api_name` when asked for.

    Raises:
        PolyrepoError: when the naming command refuses either name.

    """
    try:
        names = {"api_name": convert_repository(name, NAMING_KIND_API)} if api else {}
        parameter = convert_repository(
            name,
            NAMING_KIND_SSM,
            {"namespace": domain, "parameterName": SSM_PREFIX_PARAMETER},
        )
    except NamingCommandError as exc:
        raise PolyrepoError(str(exc)) from exc
    return {**names, "ssm_prefix": parameter.removesuffix(f"/{SSM_PREFIX_PARAMETER}")}


def _template_questions(tdir: Path) -> set[str]:
    """Read the questions a Copier template declares.

    Returns:
        The question names in its `copier.yml`; none when the file cannot be read.

    """
    try:
        spec: object = YAML(typ="safe").load((tdir / "copier.yml").read_text())
    except OSError, YAMLError:
        return set()
    return {str(k) for k in spec if not str(k).startswith("_")} if isinstance(spec, dict) else set()


def _template_data(cfg: Config, name: str, tdir: Path) -> dict[str, str]:
    """Build the answers a template is rendered with: the names, each given by the naming command.

    A template holds no naming rule of its own. The import package (`package_name`, dotted),
    its folder under `src` (`package_path`), the distribution (`distribution_name`), the stack
    (`stack_name`) and the stack module (`stack_module_name`) are what `name repository-names`
    gives the repository; the REST API name (`api_name`) and the SSM parameter prefix
    (`ssm_prefix`) are what `name convert` gives it (:func:`_resource_names`), asked only when the
    template in `tdir` declares them.

    Returns:
        The answers; the names are left out for a name the naming command reads as no
        repository that holds a stack, so a template that needs them then refuses to render.

    """
    data = {"service_name": _service_name(cfg, name), "repo_name": name}
    names = cfg.repository_names(name)
    if names is None:
        return data
    source = names.python_source_package
    given = {
        "package_name": names.python_import_package,
        "package_path": source.removeprefix("src/") if source else None,
        "distribution_name": names.python_distribution,
        "stack_name": names.cdk_stack,
        "stack_module_name": Path(names.cdk_stack_file).stem if names.cdk_stack_file else None,
    }
    data.update({k: v for k, v in given.items() if v})
    domain = cfg.check(name).tokens.get(ROLE_DOMAIN)
    wanted = _template_questions(tdir)
    if domain and wanted & {"api_name", "ssm_prefix"}:
        data.update({k: v for k, v in _resource_names(name, domain, "api_name" in wanted).items() if k in wanted})
    return data


def _copier_render(
    cfg: Config,
    tdir: Path,
    dest: Path,
    data: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Render a Copier template into a folder.

    A template inside the project's own templates folder (config `templates.dir`) is trusted, so
    Copier runs its tasks and extensions; a template from anywhere else is not.

    Returns:
        The finished Copier process.

    """
    argv = ["copier", "copy", "--defaults", "--quiet"]
    if tdir.resolve().is_relative_to(_templates(cfg)[0].resolve()):
        argv.append("--trust")
    for k, v in data.items():
        argv += ["--data", f"{k}={v}"]
    return run([*argv, str(tdir), str(dest)], timeout=300)


def _exclude_worktrees(repo: Path) -> None:
    """Add `.worktrees/` to the repo's `.git/info/exclude`; its worktrees live there."""
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    if WORKTREES_LINE in text.splitlines():
        return
    sep = "" if not text or text.endswith("\n") else "\n"
    exclude.write_text(f"{text}{sep}{WORKTREES_LINE}\n")


def _kind_types(spec: object) -> list[str]:
    """Return the repository types a template kind builds.

    Returns:
        The `types` of the kind in the config; none when the kind lists none.

    """
    return _strs(_map(spec or {}, "template kind").get("types") or [], "template kind types")


def _template_of_name(cfg: Config, name: str) -> str:
    """Name the template a repo is created from, from the template whose types include the type of its name.

    The type is the type token the naming command reads in the name.

    Returns:
        The template's name.

    Raises:
        PolyrepoError: when the naming command reads no type in the name, or no template kind
            in the config lists its type (a missing entry).

    """
    repo_type = cfg.repository_type(name)
    if repo_type is None:
        msg = f"the naming command reads no repository type in {name}: {cfg.naming_problem(name)}"
        raise PolyrepoError(msg)
    kinds = _map(_templates(cfg)[1].get("kinds") or {}, "templates kinds")
    for kind, spec in kinds.items():
        if repo_type in _kind_types(spec):
            return str(kind)
    msg = f"config templates.kinds has no entry for the type {repo_type} of {name}; add the entry"
    raise PolyrepoError(msg)


CREATE_MARKER = "polyrepo-create"
"""The file `create` writes inside a new repo's `.git` right after `git init`, naming the template.

A repo of a type the config makes without a template (`templates.without_template`) gets the
marker holding `NO_TEMPLATE`.

It marks the folder as `create`'s own output, which a later `create` of the name may replace or
finish; git never commits it.
"""

NO_TEMPLATE = "no-template"
"""What `CREATE_MARKER` holds for a repo `create` makes with no template."""

CREATE_OUTPUT = "polyrepo-create-output"
"""The file a `create` that stops before the first commit writes inside `.git`: the digest of what it left.

While the folder still has that digest, nothing in it was changed or added since, so `create` may
delete it (`_clear_unfinished`).
"""

OUTPUT_IGNORED = frozenset({".git", ".gitnexus"})
"""The top folders the output digest leaves out: git's own, and the index the background indexer writes."""

type CreateResume = Literal["new", "replace", "replace-existing", "push", "push-existing", "adopt"]
"""Where `create` starts for a destination (`_create_resume`).

new: no folder. replace: its own output with no commit, rendered again. push: its own output
holding only the scaffold commit, not yet on GitHub. replace-existing and push-existing: the same,
with the GitHub repo of the name that is already there (an empty one, for replace-existing).
adopt: a git repository with commits that `create` did not make, adopted as a legacy repository
(`_adopt`).
"""

RESUME_REPLACES: frozenset[CreateResume] = frozenset({"replace", "replace-existing"})
RESUME_RENDERS: frozenset[CreateResume] = RESUME_REPLACES | {"new"}
RESUME_ON_GITHUB: frozenset[CreateResume] = frozenset({"replace-existing", "push-existing"})


def create_unfinished(repo: Path) -> bool:
    """Tell whether a repo is one `create` started and has not finished, or is making now.

    Such a repo holds `CREATE_MARKER` and no commit after the scaffold commit (the beads setup
    that ends a creation commits another), or it still holds `PRODUCT_BRANCH_MARKER`. One git
    cannot read counts as unfinished, so nothing publishes or registers it.

    Returns:
        True when only `create` may publish, register or change it.

    """
    if (repo / ".git" / PRODUCT_BRANCH_MARKER).is_file():
        return True
    if not (repo / ".git" / CREATE_MARKER).is_file():
        return False
    commits = git_out(repo, "rev-list", "--all", "--max-count=2")
    return commits is None or len(commits.split()) < FINISHED_COMMITS


FINISHED_COMMITS = 2
"""The fewest commits a repo `create` finished holds: the scaffold and its beads setup."""


def _note_unfinished(dest: Path, res: dict[str, object]) -> None:
    """Record in a `create` result whether the creation is unfinished and, as its error, what kept it from finishing."""
    res["create_unfinished"] = create_unfinished(dest)
    if res["create_unfinished"]:
        causes = [f"{key}: {res[key]}" for key in ("beads_error", "gitnexus_error") if res.get(key)]
        res["error"] = "; ".join(["its creation is unfinished, run create again to finish it", *causes])


def _refuse_unfinished(repos: Iterable[LocalRepo]) -> None:
    """Refuse to work on a repo whose creation is unfinished.

    Raises:
        PolyrepoError: when one is, naming the command that finishes it.

    """
    for r in repos:
        if create_unfinished(r.path):
            msg = f"{r.name}: its creation is unfinished; run `create {r.name} --space {r.space}` to finish it"
            raise PolyrepoError(msg)


def _made_from(template: str | None) -> str:
    """Say what a new repo is made from.

    Returns:
        "from the <template> template", or "with no template".

    """
    return f"from the {template} template" if template else "with no template"


def _template_mark(tdir: Path | None) -> str:
    """Return what `CREATE_MARKER` holds for a repo made from this template folder, or from none.

    Returns:
        The template's name, or `NO_TEMPLATE`.

    """
    return tdir.name if tdir is not None else NO_TEMPLATE


def _scaffold_message(name: str, template: str | None) -> str:
    """Return the message of the first commit `create` makes.

    Returns:
        The commit message.

    """
    return f"chore(repo): scaffold {name} {_made_from(template)}"


def _unfinished_create_problem(dest: Path, tdir: Path | None) -> str | None:
    """Tell why an existing folder is not the output of an earlier `create` of the same request.

    The output of `create` is a folder rendered from the template (its `.copier-answers.yml`
    names the template), or written with no template, whose `.git` holds the `CREATE_MARKER`
    file written right after `git init`: naming the template, or holding `NO_TEMPLATE`.

    Args:
        dest: The existing folder.
        tdir: The template folder the request renders; None for a repo made with no template.

    Returns:
        None when the folder is that output, else the reason it is not.

    """
    answers = _read_yaml(dest / ".copier-answers.yml")
    src = str(answers.get("_src_path") or "")
    if tdir is not None and (not src or Path(src).resolve() != tdir.resolve()):
        return f"its .copier-answers.yml does not name the {tdir.name} template {tdir}"
    mark = _template_mark(tdir)
    marker = dest / ".git" / CREATE_MARKER
    if not marker.is_file() or marker.read_text().strip() != mark:
        return f"its .git holds no {CREATE_MARKER} file holding {mark}, so create did not make it"
    return None


def _legacy_repository(dest: Path) -> bool:
    """Tell whether a folder is a git repository with commits that `create` did not make.

    Returns:
        True when its `.git` folder holds no `CREATE_MARKER` and git lists a commit in it.

    """
    if not (dest / ".git").is_dir() or (dest / ".git" / CREATE_MARKER).is_file():
        return False
    return bool(git_out(dest, "rev-list", "--all", "--max-count=1"))


def _create_checks(args: argparse.Namespace, cfg: Config) -> tuple[Path | None, Path, CreateResume]:
    """Validate a create request against the naming command, the templates, disk and GitHub.

    A destination folder that already exists is accepted when it is the output of an earlier
    `create` of the same name from the same template, or with no template, that stopped before it
    finished, which `create` replaces or finishes; or a git repository with commits that `create`
    did not make, which it adopts (`_create_resume`).

    Returns:
        (template folder, None for a repo made with no template; destination folder; where
        create starts).

    Raises:
        PolyrepoError: when the request breaks a rule or the name is taken.

    """
    name, space, template = args.name, args.space, args.template
    if name in cfg.exclude_names:
        msg = f"{name} is out of scope: the polyrepo config's exclude.names lists it"
        raise PolyrepoError(msg)
    if not cfg.is_application_name(name):
        msg = f"{name} is refused as an application repository: {cfg.naming_problem(name)}"
        raise PolyrepoError(msg)
    want = cfg.expected_space(name)
    if want != space:
        msg = f"{name} belongs in space {want}, not {space}"
        raise PolyrepoError(msg)
    tdir = None if template is None else _template_folder(cfg, template, name)
    dest = _create_dest(args, cfg)
    return tdir, dest, _create_resume(cfg, name, tdir, dest)


def _template_folder(cfg: Config, template: str, name: str) -> Path:
    """Return the folder of the template a repo is created from, checked to build the type of its name.

    Returns:
        The template folder.

    Raises:
        PolyrepoError: when the template does not exist or builds other types.

    """
    troot, tset = _templates(cfg)
    tdir = troot / template
    if not (tdir / "copier.yml").is_file():
        msg = f"no template {template!r} in {troot}"
        raise PolyrepoError(msg)
    types = _kind_types(_map(tset.get("kinds") or {}, "templates kinds").get(template))
    repo_type = cfg.repository_type(name)
    if types and repo_type not in types:
        msg = f"the {template} template builds the types {', '.join(types)}, not the type {repo_type} of {name}"
        raise PolyrepoError(msg)
    return tdir


def _create_dest(args: argparse.Namespace, cfg: Config) -> Path:
    """Return the folder `create` puts a new repo in.

    A type the config places outside the root (`placement.outside_root`) goes directly in that
    folder; every other repo goes in its app space, in `--dir` or the config's placement folder.

    Returns:
        The destination folder.

    Raises:
        PolyrepoError: when `--dir` is given for a repo the config places outside the root.

    """
    name, space, folder = str(args.name), str(args.space), args.dir
    outside = cfg.outside_root_folder(name)
    if outside is not None and folder is not None:
        msg = f"--dir does not apply to {name}: config placement.outside_root places it in {outside}"
        raise PolyrepoError(msg)
    if outside is not None:
        return outside / name
    sub = str(folder) if folder is not None else cfg.placement_folder(space, name)
    space_dir = cfg.root / space
    return space_dir / sub / name if sub else space_dir / name


def types_without_template(cfg: Config) -> set[str]:
    """Return the repository types the config makes without a template (`templates.without_template`).

    Returns:
        The types.

    """
    return set(_strs(_templates(cfg)[1].get("without_template") or [], "templates without_template"))


def _create_template(args: argparse.Namespace, cfg: Config) -> str | None:
    """Name the template `create` renders, or None for a type the config makes without one.

    Returns:
        `--template`, else the template whose types include the type of the name; None for a
        type in `templates.without_template`.

    Raises:
        PolyrepoError: when `--template` is given for a type made without a template; the
            refusals of `_template_of_name` propagate.

    """
    repo_type = cfg.repository_type(args.name)
    if repo_type is None or repo_type not in types_without_template(cfg):
        return args.template or _template_of_name(cfg, args.name)
    if args.template:
        msg = (
            f"the type {repo_type} of {args.name} is made without a template "
            "(config templates.without_template); drop --template"
        )
        raise PolyrepoError(msg)
    return None


def _require_empty_on_github(cfg: Config, name: str, dest: Path) -> None:
    """Check that the GitHub repo of the name holds no ref, so `create` may push a new scaffold to it.

    Raises:
        PolyrepoError: when it holds a ref, or cannot be read, which does not show that it is empty.

    """
    listed = git(dest, "ls-remote", cfg.github_url(name))
    if listed.returncode != 0:
        msg = f"{cfg.owner}/{name} already exists on GitHub, and its refs cannot be read: {_last_line(listed)}"
        raise PolyrepoError(msg)
    if listed.stdout.strip():
        msg = f"{cfg.owner}/{name} already exists on GitHub with content, and {dest} holds no commit"
        raise PolyrepoError(msg)


def _scaffold_commits(name: str, tdir: Path | None, dest: Path) -> int:
    """Count the commits of `create`'s own unfinished output: none, or the scaffold commit.

    Returns:
        0 or 1.

    Raises:
        PolyrepoError: when git cannot read the repository, or it holds any other commit.

    """
    listed = git_out(dest, "rev-list", "--all")
    if listed is None:
        msg = f"git cannot read the repository at {dest}"
        raise PolyrepoError(msg)
    commits = listed.split()
    if not commits:
        return 0
    if len(commits) != 1 or git_out(dest, "log", "-1", "--format=%s", commits[0]) != _scaffold_message(
        name,
        tdir.name if tdir is not None else None,
    ):
        msg = f"{dest} holds commits other than the one scaffold commit create makes"
        raise PolyrepoError(msg)
    return 1


def _create_resume(cfg: Config, name: str, tdir: Path | None, dest: Path) -> CreateResume:
    """Check that a new repo's name is free, and tell where `create` starts for its folder.

    For `create`'s own unfinished output, the name's records may be there already: a manifest
    entry of the same repository, and its GitHub repo, which must be empty when the folder holds
    no commit.

    Returns:
        new when the folder does not exist; adopt when it is a git repository with commits that
        `create` did not make; replace when it is `create`'s own output with no commit, or
        replace-existing when GitHub has the name as an empty repo; push when it holds only the
        scaffold commit, or push-existing when GitHub has the name as well.

    Raises:
        PolyrepoError: when a repo of the name is on disk elsewhere; the folder does not exist
            and the manifest or GitHub has the name; the folder is neither `create`'s own output
            nor a repository to adopt; or the manifest entry is another repository's. The refusals of
            `_scaffold_commits` and `_require_empty_on_github` propagate.

    """
    local, _ = discover(cfg)
    elsewhere = [
        str(r.path) for n, r in local.items() if n.lower() == name.lower() and r.path.resolve() != dest.resolve()
    ]
    if elsewhere:
        msg = f"{name} already exists on disk at {', '.join(elsewhere)}"
        raise PolyrepoError(msg)
    gh = GitHub(cfg, use_cache=False)
    entry = Manifest(cfg.manifest, gh).entries().get(name)
    holder = gh.holder(name)
    if not dest.exists():
        if entry is not None:
            msg = f"{name} already has a manifest entry"
            raise PolyrepoError(msg)
        if holder is not None:
            msg = f"{cfg.owner}/{name} already exists on GitHub"
            raise PolyrepoError(msg)
        return "new"
    if entry is not None and entry.get(ENTRY_ID) not in {None, holder["id"] if holder else None}:
        msg = f"{name} already has a manifest entry, and it does not record {cfg.owner}/{name} on GitHub"
        raise PolyrepoError(msg)
    if _legacy_repository(dest):
        return "adopt"
    problem = _unfinished_create_problem(dest, tdir)
    if problem is not None:
        msg = (
            f"{name} already exists on disk at {dest}, and it is neither unfinished output of create nor a git "
            f"repository with commits to adopt: {problem}"
        )
        raise PolyrepoError(msg)
    if _scaffold_commits(name, tdir, dest):
        return "push" if holder is None else "push-existing"
    if holder is None:
        return "replace"
    _require_empty_on_github(cfg, name, dest)
    return "replace-existing"


@dataclasses.dataclass(frozen=True)
class ProductBranchPolicy:
    """Configured final branch roles for newly created product repositories."""

    integration_branch: str
    release_branch: str


PRODUCT_BRANCH_MARKER = "product-branch-initialization.json"


def _creation_branch_policy(cfg: Config, tier: str | None) -> ProductBranchPolicy | None:
    """Validate a product creation policy, leaving tooling and unconfigured projects unchanged.

    Returns:
        The product policy, or None when it does not apply.

    """
    return _branch_policy(cfg.raw, cfg.default_branch) if tier == "product" else None


def _branch_policy(config: Mapping[str, object], default_branch: str) -> ProductBranchPolicy | None:
    """Read and validate the config's `product_branch_policy`: the integration and release branches.

    Returns:
        The policy, or None when the config has none.

    Raises:
        PolyrepoError: When configured branch names are invalid.

    """
    if not config.get("product_branch_policy"):
        return None
    raw = _map(config["product_branch_policy"], "product_branch_policy")
    integration, release = str(raw.get("integration_branch", "")), str(raw.get("release_branch", ""))
    for branch in (integration, release):
        if not branch or run(["git", "check-ref-format", "--branch", branch]).returncode != 0:
            message = f"invalid product branch: {branch!r}"
            raise PolyrepoError(message)
    if integration == release or release != default_branch:
        message = "product integration must differ from the configured default/release branch"
        raise PolyrepoError(message)
    return ProductBranchPolicy(integration, release)


def _remote_product_tip(dest: Path, branch: str) -> str | None:
    """Read a remote branch without treating transport errors as an absent branch.

    Returns:
        Its commit, or None when the ref does not exist.

    """
    result = git(dest, "ls-remote", "origin", f"refs/heads/{branch}")
    must(result)
    return result.stdout.split()[0] if result.stdout.strip() else None


def _rename_product_branch(cfg: Config, name: str, dest: Path, policy: ProductBranchPolicy) -> None:
    """Wait for GitHub's rename to propagate before recreating the release branch.

    Raises:
        PolyrepoError: When the old branch remains advertised after the bounded wait.

    """
    _gh_json(
        "-X",
        "POST",
        f"repos/{cfg.owner}/{name}/branches/{policy.release_branch}/rename",
        "-f",
        f"new_name={policy.integration_branch}",
    )
    for _ in range(20):
        if _remote_product_tip(dest, policy.release_branch) is None:
            return
        time.sleep(1)
    message = f"{name}: branch rename has not propagated; resume initialization after it finishes"
    raise PolyrepoError(message)


def _finalize_product_branches(
    cfg: Config,
    name: str,
    dest: Path,
    policy: ProductBranchPolicy,
    baseline: str,
) -> None:
    """Preserve the completed scaffold as integration and release baselines without deployment.

    Raises:
        PolyrepoError: When the branch rename has not propagated or branch tips differ.

    """
    integration, release = policy.integration_branch, policy.release_branch
    if _remote_product_tip(dest, integration) is None:
        if _remote_product_tip(dest, release) != baseline:
            message = f"{name}: release tip differs from the recorded scaffold baseline"
            raise PolyrepoError(message)
        _rename_product_branch(cfg, name, dest, policy)
    if git_out(dest, "rev-parse", "--verify", "-q", f"refs/heads/{integration}") is None:
        must(git(dest, "branch", "-m", release, integration))
    must(git(dest, "fetch", "origin"))
    if any(git_out(dest, "rev-parse", ref) != baseline for ref in (integration, f"origin/{integration}")):
        message = f"{name}: integration tip changed during initialization"
        raise PolyrepoError(message)
    _gh_json("-X", "PATCH", f"repos/{cfg.owner}/{name}", "-f", f"default_branch={integration}")
    must(git(dest, "branch", "-u", f"origin/{integration}", integration))
    must(git(dest, "remote", "set-head", "origin", "-a"))
    existing = git_out(dest, "rev-parse", "--verify", "-q", f"refs/heads/{release}")
    if existing is None:
        must(git(dest, "branch", release, integration))
    elif existing != baseline:
        message = f"{name}: local release branch advanced; stopped without overwrite"
        raise PolyrepoError(message)
    if _remote_product_tip(dest, release) not in {None, baseline}:
        message = f"{name}: remote release branch advanced; stopped without overwrite"
        raise PolyrepoError(message)
    must(git(dest, "push", "-u", "origin", f"{release}:{release}"))


def _finish_product_creation(
    args: argparse.Namespace,
    cfg: Config,
    dest: Path,
    res: dict[str, object],
    policy: ProductBranchPolicy,
) -> int:
    """Resume recorded creation work without recreating or replacing repository contents.

    Returns:
        The record-setup status; branch failures retain the local initialization marker.

    Raises:
        PolyrepoError: When the marker does not match this creation or lacks its baseline.

    """
    marker = dest / ".git" / PRODUCT_BRANCH_MARKER
    state = _map(json.loads(marker.read_text()), "product initialization")
    expected = json.loads(json.dumps(dataclasses.asdict(policy)))
    if state.get("name") != args.name or state.get("policy") != expected:
        message = "product initialization marker does not match the requested repository policy"
        raise PolyrepoError(message)
    baseline = state.get("baseline")
    if baseline is None:
        code = _create_records(args, cfg, dest, res)
        if code:
            return code
        baseline = git_out(dest, "rev-parse", policy.release_branch)
        state["baseline"] = baseline
        marker.write_text(json.dumps(state))
    if not isinstance(baseline, str) or not baseline:
        message = "product initialization marker has no valid baseline"
        raise PolyrepoError(message)
    _finalize_product_branches(cfg, args.name, dest, policy, baseline)
    marker.unlink()
    res.update(integration_branch=policy.integration_branch, release_branch=policy.release_branch)
    return 0


def cmd_create(args: argparse.Namespace, cfg: Config) -> int:
    """Create a repo from its template, or with none for a type made without one, on disk and on GitHub.

    It gets its manifest entry, beads and GitNexus setup, and for a stack-holding template its stack.
    A git repository with commits already at the destination that `create` did not make is adopted
    instead (`_adopt`).

    Returns:
        0 on success, 1 when a step after rendering failed. A request that is invalid, and a
        template that does not render, propagate as a PolyrepoError.

    """
    name, b = args.name, cfg.default_branch
    product_policy = _creation_branch_policy(cfg, args.tier or default_tier(cfg, name))
    args.template = _create_template(args, cfg)
    if product_policy is not None:
        local, _ = discover(cfg)
        if name in local and (local[name].path / ".git" / PRODUCT_BRANCH_MARKER).is_file():
            resumed: dict[str, object] = {
                "repo": name,
                "path": str(local[name].path),
                "resumes": "product-branches",
            }
            if args.dry_run:
                emit(args, resumed, lambda: f"{name}: resume product branch initialization")
                return 0
            code = _finish_product_creation(args, cfg, local[name].path, resumed, product_policy)
            _note_unfinished(local[name].path, resumed)
            emit(args, resumed, lambda: f"{name}: {resumed.get('error') or 'product branch initialization finished'}")
            return code
    tdir, dest, resume = _create_checks(args, cfg)
    if resume == "adopt":
        return _adopt(args, cfg, dest, product_policy)
    data = _template_data(cfg, name, tdir) if tdir is not None else {}
    res: dict[str, object] = {
        "repo": name,
        "space": args.space,
        "template": args.template,
        "path": str(dest),
        "placement_missing": None
        if args.dir is not None or cfg.outside_root_folder(name) is not None
        else cfg.placement_missing(args.space, name),
        "dry_run": args.dry_run,
        "resumes": resume,
        "steps": [
            *(
                [
                    (
                        f"take the unfinished output an earlier create left out of {dest}: delete it when it is "
                        "unchanged since that create wrote it, else move it to a hidden folder beside it"
                    ),
                ]
                if resume in RESUME_REPLACES
                else []
            ),
            *(
                [f"finish the repo an earlier create committed at {dest}: push it, then add its records"]
                if resume in {"push", "push-existing"}
                else []
            ),
            _scaffold_step(args.template, b, dest),
            "write the shared AGENTS.md blocks, including GitNexus",
            "merge the shared hook registrations into .claude/settings.json (hooks_sync)",
            (
                "after git init, write the canonical code checks of its technologies"
                " and install the commit hook (checks_sync)"
            ),
            "install GitNexus: .gitnexusrc, the .gitnexus ignore rule and .claude/skills/gitnexus/",
            "run the repo's own formatters (.code-checks/run.py commit mode) over the rendered files once",
            (
                "when it has a pyproject.toml and an install task, run its setup task (task install) and verify "
                ".venv/bin/python and every declared dependency, reporting what fails without stopping; then "
                "commit through the commit hook, whose checks report the content's findings at a first commit "
                "without failing it, and when the hook rewrote staged files, stage its fixes and commit once more"
            ),
            (
                f"use the GitHub repo {cfg.owner}/{name} that exists and push {b}"
                if resume in RESUME_ON_GITHUB
                else f"create the private GitHub repo {cfg.owner}/{name} and push {b}"
            ),
            *(
                [
                    (
                        f"after scaffold and records, initialize {product_policy.integration_branch} as default and "
                        f"{product_policy.release_branch} at the same baseline"
                    ),
                ]
                if product_policy is not None
                else []
            ),
            f"add the manifest entry (lifecycle {args.lifecycle}, tier {args.tier or default_tier(cfg, name)})",
            "set up beads: .beads config files, shared-server database, standard .gitignore; commit and push",
            "add it to the beads fleet list (repos.additional)",
            "write the central version file into it as versions-sync does (versions_sync)",
            (
                "index it once with the pinned GitNexus (gitnexus-reindex.sh), register its re-index git hook "
                "and add it to the GitNexus group"
            ),
        ],
    }
    if args.dry_run:
        return _create_dry_run(args, cfg, tdir, data, res)
    if resume in RESUME_RENDERS:
        render = functools.partial(_render_into, cfg, NewRepo(name, args.space, args.template), tdir, data)
        aside = _render_new(cfg, render, _template_mark(tdir), dest, replace=resume in RESUME_REPLACES)
        res["set_aside"] = None if aside is None else str(aside)
    try:
        _create_scaffold(args, cfg, dest, res, resume)
    except GitFailedError as exc:
        res["error"] = str(exc)
        res["rerunnable"] = _rerunnable(cfg, args.name, tdir, dest)
        emit(
            args,
            res,
            lambda: (
                f"{name}: created at {dest} but stopped: {res['error']}"
                + (f"; the earlier output is kept at {res['set_aside']}" if res.get("set_aside") else "")
                + (
                    "; fix the cause and run create again: it replaces or finishes this unfinished output"
                    if res["rerunnable"]
                    else ""
                )
            ),
        )
        return 1
    if product_policy is None:
        code = _create_records(args, cfg, dest, res)
    else:
        (dest / ".git" / PRODUCT_BRANCH_MARKER).write_text(
            json.dumps({"name": name, "policy": dataclasses.asdict(product_policy)}),
        )
        code = _finish_product_creation(args, cfg, dest, res, product_policy)
    _create_versions(cfg, args.name, res)
    _note_unfinished(dest, res)
    emit(
        args,
        res,
        lambda: "\n".join(
            [
                f"{name}: created at {dest} and pushed to GitHub"
                + (f"; the earlier output is kept at {res['set_aside']}" if res.get("set_aside") else "")
                + (f"; formatting left findings: {res['format_error']}" if res.get("format_error") else "")
                + (f"; environment problems: {res['environment_error']}" if res.get("environment_error") else "")
                + (f"; beads setup failed: {res['beads_error']}" if res.get("beads_error") else "")
                + (f"; GitNexus index failed: {res['gitnexus_error']}" if res.get("gitnexus_error") else "")
                + (f"; versions-sync failed: {res['versions_error']}" if res.get("versions_error") else "")
                + (f"; {res['error']}" if res.get("error") else ""),
                *_placement_lines(res),
                *_records_line(res),
            ],
        ),
    )
    return code


def _adopt(args: argparse.Namespace, cfg: Config, dest: Path, policy: ProductBranchPolicy | None) -> int:
    """Adopt a git repository `create` did not make as a legacy repository, leaving its content as it is.

    Its content is the remediation Task's: the first Task that touches the repository keeps,
    fixes or deletes it. Adoption makes only what creation itself needs: the GitHub repo and
    origin when they are missing, the code-check configuration landed as `checks-sync` lands it,
    a product repository's integration branch when GitHub has none, and the manifest entry with
    its tier. Beads and GitNexus are left to `doctor --fix`, as for any repository that lacks them.

    Returns:
        0 when adopted, 1 when a step failed; a failed code-check landing (`checks_error`) leaves
        it adopted.

    """
    name = args.name
    tier = args.tier or default_tier(cfg, name)
    steps = _adopt_plan(cfg, name, dest, policy, f"lifecycle {args.lifecycle}, tier {tier}")
    res: dict[str, object] = {
        "repo": name,
        "space": args.space,
        "path": str(dest),
        "dry_run": args.dry_run,
        "resumes": "adopt",
        "steps": steps,
    }
    if args.dry_run:
        emit(args, res, lambda: "\n".join([f"dry run: adopt {name} at {dest}", *[f"  {x}" for x in steps]]))
        return 0
    try:
        _adopt_repository(cfg, LocalRepo(name=name, path=dest, space=args.space), policy, res)
    except GitFailedError as exc:
        res["error"] = str(exc)
        emit(args, res, lambda: f"{name}: adoption at {dest} stopped: {res['error']}; run create again to finish it")
        return 1
    man = Manifest(cfg.manifest, GitHub(cfg, use_cache=False))
    man.add_entry(name, entry_fields(cfg, name, args.lifecycle, {"tier": args.tier} if args.tier else None))
    man.save()
    adopted = f"{name}: adopted at {dest} as a legacy repository (tier {tier})"
    note_change(cfg, "polyrepo create", [f"{adopted}; its content is left for its remediation Task"])
    GitHub(cfg, use_cache=True).invalidate()
    finish_records(cfg, res)
    failed = f"; code checks not landed: {res['checks_error']}" if res.get("checks_error") else ""
    emit(args, res, lambda: "\n".join([adopted + failed, *_records_line(res)]))
    return 1 if failed else 0


def _adopt_plan(cfg: Config, name: str, dest: Path, policy: ProductBranchPolicy | None, entry: str) -> list[str]:
    """Describe the steps of an adoption (`_adopt`).

    Returns:
        The step lines.

    """
    github = (
        f"create the private GitHub repo {cfg.owner}/{name} and push {cfg.default_branch} when GitHub has none; "
        "point origin at it when origin is missing"
    )
    return [
        f"adopt the git repository at {dest} as a legacy repository, leaving its content to its remediation Task",
        github,
        "land the canonical code checks and the commit hook as checks-sync does",
        *(
            [f"push {policy.integration_branch} at {policy.release_branch} as the default when GitHub has none"]
            if policy is not None
            else []
        ),
        f"add the manifest entry ({entry})",
    ]


def _adopt_repository(cfg: Config, r: LocalRepo, policy: ProductBranchPolicy | None, res: dict[str, object]) -> None:
    """Give an adopted repository its GitHub repo, code checks and integration branch, recording the checks in res.

    A gh or git failure propagates as the GitFailedError that `must` raises.
    """
    _adopt_remote(cfg, r.name, r.path)
    checks = _adopt_checks(cfg, r)
    if checks is not None:
        res["checks"] = checks
    if checks is not None and not landed(checks, write=True):
        res["checks_error"] = str(checks.get("detail") or checks.get("status") or checks.get("state"))
    if policy is not None:
        _adopt_integration_branch(cfg, r.name, r.path, policy)


def _adopt_remote(cfg: Config, name: str, dest: Path) -> None:
    """Give an adopted repository its GitHub repo and origin when it lacks them.

    A gh or git failure propagates as the GitFailedError that `must` raises.
    """
    if GitHub(cfg, use_cache=False).holder(name) is None:
        create_on_github(cfg, name, dest)
    elif not git_out(dest, "remote", "get-url", "origin"):
        point_origin(dest, cfg.github_url(name))


def _adopt_checks(cfg: Config, r: LocalRepo) -> dict[str, object] | None:
    """Land the canonical code checks in an adopted repository, as `checks-sync` lands them.

    Returns:
        The sync's result, or None when the config gives the repository no code checks.

    """
    sync = _checks_sync(cfg)
    if sync is None or not sync.applies_to(r.name, r.space):
        return None
    return _checks_sync_one(cfg, r, sync, "write", None)


def _adopt_integration_branch(cfg: Config, name: str, dest: Path, policy: ProductBranchPolicy) -> None:
    """Give an adopted product repository its integration branch at its release branch, as the default.

    A repository whose GitHub repo already has the integration branch, or that has no release
    branch, keeps its branches as they are. A gh or git failure propagates as the GitFailedError
    that `must` raises.
    """
    integration, release = policy.integration_branch, policy.release_branch
    if _remote_product_tip(dest, integration) is not None or _remote_product_tip(dest, release) is None:
        return
    must(git(dest, "fetch", "origin", release))
    must(git(dest, "push", "origin", f"refs/remotes/origin/{release}:refs/heads/{integration}"))
    _gh_json("-X", "PATCH", f"repos/{cfg.owner}/{name}", "-f", f"default_branch={integration}")
    must(git(dest, "fetch", "origin"))
    must(git(dest, "remote", "set-head", "origin", "-a"))


def _scaffold_step(template: str | None, branch: str, dest: Path) -> str:
    """Describe the step that makes a new repo's first files and its git repository.

    Returns:
        The step line.

    """
    made = (
        f"render the {template} template"
        if template
        else "write README.md (the name as its heading) and the standard .gitignore, with no template "
        "(config templates.without_template)"
    )
    return (
        f"{made}, git init on {branch}, write .git/{CREATE_MARKER} holding {template or NO_TEMPLATE}, put it all "
        f"at {dest} at once, and exclude {WORKTREES_LINE} locally"
    )


def _output_digest(dest: Path) -> str:
    """Fingerprint everything a folder holds: the name and content of every file, and git's staged entries.

    Returns:
        The SHA-256 digest; the `OUTPUT_IGNORED` folders at the top are left out.

    """
    digest = hashlib.sha256((git_out(dest, "ls-files", "--stage") or "").encode())
    for folder, folders, files in dest.walk():
        folders[:] = sorted(f for f in folders if folder != dest or f not in OUTPUT_IGNORED)
        for path in sorted(folder / f for f in files):
            digest.update(f"\0{path.relative_to(dest).as_posix()}\0".encode())
            digest.update(_content_digest(path))
    return digest.hexdigest()


def _content_digest(path: Path) -> bytes:
    """Fingerprint one file: a link by where it points, a regular file by its content.

    Returns:
        The digest; that of nothing for any other kind of file.

    """
    if path.is_symlink():
        return hashlib.sha256(str(path.readlink()).encode()).digest()
    if not path.is_file():
        return hashlib.sha256().digest()
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").digest()


def _clear_unfinished(dest: Path) -> Path | None:
    """Take an earlier create's unfinished output out of the destination, losing nothing create did not make.

    It is deleted only when it still has the digest the stopped create recorded (`CREATE_OUTPUT`).
    Anything else, output with no recorded digest included, is moved whole to a hidden folder
    beside it, which `discover` never takes for a repo.

    Returns:
        Where it was moved, or None when it was deleted.

    """
    recorded = dest / ".git" / CREATE_OUTPUT
    if recorded.is_file() and recorded.read_text().strip() == _output_digest(dest):
        shutil.rmtree(dest)
        return None
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return dest.rename(dest.with_name(f".{dest.name}.set-aside-{stamp}"))


def _start_repository(cfg: Config, dest: Path, template: str) -> None:
    """Make a rendered template a git repository that carries `create`'s marker.

    A git failure propagates as the GitFailedError that `must` raises.
    """
    must(git(dest, "init", f"--initial-branch={cfg.default_branch}"))
    (dest / ".git" / CREATE_MARKER).write_text(f"{template}\n")


def _render_into(cfg: Config, repo: NewRepo, tdir: Path | None, data: dict[str, str], out: Path) -> None:
    """Render the template into a new folder, or write the first files of a repo made with no template.

    A repo made with no template starts with a `README.md` holding its name as a heading and the
    standard `.gitignore` (`ensure_gitignore`).

    Raises:
        PolyrepoError: when the template does not render.

    """
    if tdir is None:
        out.mkdir(parents=True)
        (out / "README.md").write_text(f"# {repo.name}\n")
        ensure_gitignore(cfg, LocalRepo(name=repo.name, path=out, space=repo.space))
        return
    cp = _copier_render(cfg, tdir, out, data)
    if cp.returncode != 0:
        msg = f"copier failed: {_last_line(cp)}"
        raise PolyrepoError(msg)


def _render_new(
    cfg: Config,
    render: Callable[[Path], None],
    mark: str,
    dest: Path,
    *,
    replace: bool,
) -> Path | None:
    """Render a new repo with `render` (`_render_into`) into the destination, its `CREATE_MARKER` holding `mark`.

    The unfinished output it replaces is cleared first. The repository is rendered, initialized
    and marked in a hidden folder beside the destination and then moved there, so the
    destination never holds a repository without `create`'s marker. A render or git init that
    fails leaves the destination as it was.

    Returns:
        Where the output it replaced was moved (`_clear_unfinished`), or None.

    Raises:
        PolyrepoError: when the template does not render or git cannot initialize it.

    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".polyrepo-create-", dir=dest.parent) as tmp:
        rendered = Path(tmp) / dest.name
        render(rendered)
        try:
            _start_repository(cfg, rendered, mark)
        except GitFailedError as exc:
            msg = f"git init of the rendered {dest.name} failed: {exc}"
            raise PolyrepoError(msg) from exc
        aside = _clear_unfinished(dest) if replace else None
        rendered.rename(dest)
    return aside


def _rerunnable(cfg: Config, name: str, tdir: Path | None, dest: Path) -> bool:
    """Tell whether a `create` of the name run again will replace or finish what a stopped one left.

    Returns:
        True when `_create_resume` accepts the destination.

    """
    try:
        _create_resume(cfg, name, tdir, dest)
    except PolyrepoError:
        return False
    return True


def _create_dry_run(
    args: argparse.Namespace,
    cfg: Config,
    tdir: Path | None,
    data: dict[str, str],
    res: dict[str, object],
) -> int:
    """Render the template (or write the files of a repo made with none) into a temporary folder and report the plan.

    Nothing outside the temporary folder changes; a template that does not render propagates the
    PolyrepoError of `_render_into`.

    Returns:
        0.

    """
    name = args.name
    with tempfile.TemporaryDirectory(prefix="polyrepo-create-") as tmp:
        out = Path(tmp) / name
        _render_into(cfg, NewRepo(name, args.space, args.template), tdir, data, out)
        res["rendered_files"] = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    emit(
        args,
        res,
        lambda: "\n".join(
            [f"dry run: {name} -> {res['path']}"]
            + _placement_lines(res)
            + [f"  {s}" for s in _strs(res["steps"], "steps")]
            + [
                (
                    f"  {'template renders' if tdir is not None else 'scaffold with no template holds'} "
                    f"{len(_seq(res['rendered_files'], 'rendered_files'))} files"
                ),
            ],
        ),
    )
    return 0


class CreateStoppedError(Exception):
    """A template build (`templates-check`) stopped before its first commit: its environment did not set up."""


@dataclasses.dataclass(frozen=True, slots=True)
class NewRepo:
    """A repo `create` makes: its name, its app space and the template it is rendered from (None: no template)."""

    name: str
    space: str
    template: str | None


def _prepare_rendered(cfg: Config, repo: NewRepo, dest: Path, res: dict[str, object], *, synth: bool) -> None:
    """Make a rendered template a repo ready for its first commit, as `create` does.

    The repository is already started (`_start_repository`). It writes the shared AGENTS.md
    blocks and hook registrations, writes the canonical code checks, sets up and verifies the
    environment (with `cdk synth --profile dev` when synth is set), installs GitNexus's files,
    copies the shared tooling and runs the repo's own formatters. What each step did is recorded
    in res, the environment's problems included: whether they stop the caller is its decision.

    """
    name, space = repo.name, repo.space
    _exclude_worktrees(dest)
    agents = dest / "AGENTS.md"
    agents.write_text(
        _with_blocks(
            agents.read_text() if agents.exists() else None,
            _blocks_for(_agents_blocks(cfg), name, space),
            name,
        ),
    )
    res["hooks_written"] = write_hooks(cfg, dest, name, space)
    res["checks_written"] = write_checks(cfg, dest, name, space)
    # Before the first commit, so the lockfile the setup task writes is committed too.
    if env_applicable(dest):
        res["environment"] = setup_environment(dest, synth)
    res["gitnexus_files"] = gitnexus_install(cfg, dest)
    res["tooling_files"] = write_tooling(cfg, dest, name, space)
    # The template's output is formatted as the repo's own checkers format it, so the first
    # commit carries no formatting findings and the commit hook has nothing to rewrite.
    format_problems = format_rendered(dest)
    if format_problems:
        res["format_error"] = "; ".join(format_problems)


def _note_environment(res: dict[str, object]) -> None:
    """Record in a `create` result the environment's problems, which leave the new repo made.

    The repo's content is the build's to fix, so an environment that does not set up or verify
    is reported as `environment_error` and creation goes on.
    """
    problems = _strs(_map(res.get("environment") or {"problems": []}, "environment")["problems"], "problems")
    if problems:
        res["environment_error"] = "; ".join(problems)


def _synthesizes(cfg: Config, template: str | None) -> bool:
    """Tell whether a new repo of this template is checked with `cdk synth`.

    Returns:
        The template kind's `synth` setting, else whether the kind is one of `ENV_SYNTH_KINDS`;
        False for a repo made with no template.

    """
    if template is None:
        return False
    tspec = _map(_map(_templates(cfg)[1].get("kinds") or {}, "templates kinds").get(template) or {}, "template kind")
    return bool(tspec.get("synth", template in ENV_SYNTH_KINDS))


def _first_commit(dest: Path, name: str, template: str | None) -> None:
    """Commit everything in the prepared repo through its commit hook.

    A hook that rewrites a file fails the commit and leaves its fix unstaged. When the failed
    commit left changes, the changed files that were already staged are staged again and the
    commit runs once more; a hook that reports a finding it cannot fix fails that commit too.
    A commit that fails with no hook fix to stage, or fails again after the fixes are staged,
    propagates as the GitFailedError that `must` raises.
    """
    message = _scaffold_message(name, template)
    must(git(dest, "add", "-A"))
    staged = set((git_out(dest, "diff", "--cached", "--name-only", "-z") or "").split("\0")) - {""}
    first = git(dest, "commit", "-m", message, timeout=300)
    if first.returncode == 0:
        return
    changed = (git_out(dest, "diff", "--name-only", "-z") or "").split("\0")
    fixed = sorted(staged.intersection(changed))
    if not fixed:
        must(first)
    must(git(dest, "add", "--", *fixed))
    must(git(dest, "commit", "-m", message, timeout=300))


def _create_scaffold(
    args: argparse.Namespace,
    cfg: Config,
    dest: Path,
    res: dict[str, object],
    resume: CreateResume,
) -> None:
    """Prepare the rendered repo and commit it, unless an earlier run did, then create it on GitHub.

    A stop before the first commit records the digest of what it leaves (`CREATE_OUTPUT`).

    Raises:
        GitFailedError: when a git or gh step fails.
        PolyrepoError: when a preparation step's input is missing or invalid.
        OSError: when a preparation step cannot read or write a file.

    """
    name = args.name
    if resume in RESUME_RENDERS:
        try:
            # Creation runs no synth and stops on no check's finding: the build of the repo's
            # first Task makes its content pass them (blueprint requirements, pipelines.md).
            _prepare_rendered(cfg, NewRepo(name=name, space=args.space, template=args.template), dest, res, synth=False)
            _note_environment(res)
            _first_commit(dest, name, args.template)
        except GitFailedError, PolyrepoError, OSError:
            (dest / ".git" / CREATE_OUTPUT).write_text(f"{_output_digest(dest)}\n")
            raise
    create_on_github(cfg, name, dest, exists=resume in RESUME_ON_GITHUB)
    failure = gitnexus_index(cfg, dest)
    failures = [*([failure] if failure else []), *gitnexus_register(cfg, dest, name)]
    if failures:
        res["gitnexus_error"] = "; ".join(failures)


def _create_records(args: argparse.Namespace, cfg: Config, dest: Path, res: dict[str, object]) -> int:
    """Add the new repo's manifest entry, set its beads, and commit.

    Returns:
        0, or 1 when the GitNexus index or beads setup failed.

    """
    name = args.name
    man = Manifest(cfg.manifest, GitHub(cfg, use_cache=False))
    man.add_entry(name, entry_fields(cfg, name, args.lifecycle, {"tier": args.tier} if args.tier else None))
    man.save()
    log = [
        f"{name}: created in {args.space} {_made_from(args.template)} and pushed to {cfg.owner}/{name}",
        *([f"the earlier unfinished output is kept at {res['set_aside']}"] if res.get("set_aside") else []),
    ]
    code = 0
    if res.get("environment"):
        log.append(f"environment set up: {'; '.join(_strs(_map(res['environment'], 'environment')['steps'], 'steps'))}")
    if res.get("environment_error"):
        log.append(f"environment problems, left for the build of its first Task: {res['environment_error']}")
    if res.get("gitnexus_error"):
        log.append(f"GitNexus index FAILED: {res['gitnexus_error']}")
        code = 1
    elif res.get("gitnexus_files") is not None:
        log.append("GitNexus installed, indexed once with the pinned version, git hook registered, added to the group")
    if args.lifecycle not in LIFECYCLES_INACTIVE:
        try:
            done = beads_setup(
                cfg,
                LocalRepo(name=name, path=dest, space=args.space),
                None,
            )
            log.append(f"beads set up: {'; '.join(_strs(done['steps'], 'steps')) or 'already set up'}")
            log.extend(f"beads fleet list: {c}" for c in fleet_edit(cfg, add=[dest]))
        except (GitFailedError, OSError, PolyrepoError) as exc:
            res["beads_error"] = str(exc)
            log.append(f"beads setup FAILED: {exc}")
            code = 1
    note_change(cfg, "polyrepo create", log)
    GitHub(cfg, use_cache=True).invalidate()
    finish_records(cfg, res)
    return code


# development environment -------------------------------------------------------------------------
# A working environment: the setup task has run, `.venv/bin/python` runs, every declared
# dependency is installed and importable, and for an infra or service kind `cdk synth --profile
# dev` succeeds. `create` sets it up before the first commit and reports what fails;
# `templates-check` requires all of it of each template; `doctor` reports a repo that lost any of it.

ENV_SYNTH_KINDS = ("infra", "service")
ENV_SETUP_TIMEOUT = 1800
ENV_SYNTH_TIMEOUT = 900
ENV_VERSION_TIMEOUT = 30
ENV_PROBE = r"""
import importlib, importlib.metadata as md, json, os, re, sys, tomllib

repo = sys.argv[1]
JUNK = {"dist", "build", "tests", "test", "docs", "examples"}
out = {"missing": [], "failed": [], "needs_cdk": False, "cdk_ok": True}


def norm(n):
    return re.sub(r"[-_.]+", "-", n).lower()


try:
    with open(os.path.join(repo, "pyproject.toml"), "rb") as f:
        py = tomllib.load(f)
except Exception as exc:
    out["error"] = f"cannot read pyproject.toml: {exc}"
    print(json.dumps(out))
    sys.exit(0)
proj = py.get("project", {})
reqs = list(proj.get("dependencies", []))
for v in (proj.get("optional-dependencies") or {}).values():
    reqs += v
for v in (py.get("dependency-groups") or {}).values():
    reqs += [x for x in v if isinstance(x, str)]
reqs += py.get("tool", {}).get("uv", {}).get("dev-dependencies") or []
own = norm(proj.get("name", ""))
try:
    from packaging.requirements import Requirement
except Exception:
    Requirement = None
names = []
for r in reqs:
    if Requirement is not None:
        try:
            q = Requirement(r)
        except Exception:
            continue
        if q.marker is not None and not q.marker.evaluate({"extra": ""}):
            continue
        n = q.name
    else:
        if ";" in r:
            continue
        m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", r.strip())
        if not m:
            continue
        n = m.group(0)
    if norm(n) != own and norm(n) not in names:
        names.append(norm(n))
mods = {}
for mod, dists in md.packages_distributions().items():
    for d in dists:
        mods.setdefault(norm(d), []).append(mod)
for n in names:
    try:
        md.distribution(n)
    except md.PackageNotFoundError:
        out["missing"].append(n)
        continue
    for mod in sorted(mods.get(n, [])):
        if mod.startswith("_") or not mod.isidentifier() or mod in JUNK:
            continue
        try:
            importlib.import_module(mod)
        except BaseException as exc:
            out["failed"].append(f"{mod}: {type(exc).__name__}: {exc}"[:200])
skip = {".venv", "node_modules", "cdk.out", ".git", ".worktrees", "dist", "build"}
pat = re.compile(r"^\s*(import aws_cdk|from aws_cdk)", re.M)
for root, dirs, files in os.walk(repo):
    dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
    for f in files:
        if f.endswith(".py"):
            try:
                with open(os.path.join(root, f), encoding="utf-8", errors="ignore") as fh:
                    if pat.search(fh.read()):
                        out["needs_cdk"] = True
            except OSError:
                pass
    if out["needs_cdk"]:
        break
if out["needs_cdk"]:
    try:
        importlib.import_module("aws_cdk")
    except BaseException as exc:
        out["cdk_ok"] = False
        out["cdk_error"] = f"{type(exc).__name__}: {exc}"[:200]
print(json.dumps(out))
"""


def _tail(cp: subprocess.CompletedProcess[str], n: int = 4) -> str:
    lines = [ln for ln in (cp.stderr + "\n" + cp.stdout).splitlines() if ln.strip()]
    return " | ".join(ln.strip() for ln in lines[-n:]) or f"exit {cp.returncode}"


def env_applicable(path: Path) -> bool:
    """Tell whether the repo is a Python repo whose Taskfile declares an `install` task.

    Returns:
        True when it has a `pyproject.toml` and an `install` task.

    """
    return (path / "pyproject.toml").is_file() and "install" in taskfile_tasks(path)


def probe_environment(path: Path) -> list[str]:
    """Check a repo's environment without changing anything.

    Returns:
        One line per problem: a missing or broken `.venv/bin/python`, declared dependencies
        not installed or not importable, `aws_cdk` imported by the code but not importable.

    """
    py = path / ".venv" / "bin" / "python"
    if py.is_symlink() and not py.exists():
        return [f".venv/bin/python points at a missing interpreter: {py.readlink()}"]
    if not py.is_file():
        return [".venv/bin/python is missing"]
    ver = run([str(py), "--version"], timeout=ENV_VERSION_TIMEOUT)
    if ver.returncode != 0:
        return [f".venv/bin/python does not run: {_tail(ver)}"]
    cp = run([str(py), "-I", "-c", ENV_PROBE, str(path)], timeout=600)
    try:
        data = json.loads(cp.stdout.strip().splitlines()[-1])
    except IndexError, ValueError:
        return [f"environment probe failed: {_tail(cp)}"]
    problems: list[str] = []
    if data.get("error"):
        problems.append(data["error"])
    if data["missing"]:
        problems.append(
            "declared dependencies not installed: " + ", ".join(data["missing"]),
        )
    if data["failed"]:
        problems.append("installed but not importable: " + "; ".join(data["failed"]))
    if data["needs_cdk"] and not data["cdk_ok"]:
        problems.append(
            f"aws_cdk is imported by the code but not importable: {data.get('cdk_error')}",
        )
    return problems


def broken_venv(path: Path) -> Path | None:
    """Find a repo's `.venv` whose interpreter is missing, a dangling link, or does not start.

    Args:
        path: The repo's working tree.

    Returns:
        The `.venv` folder when it exists as a real folder and its interpreter cannot run,
        else None.

    """
    venv = path / ".venv"
    if venv.is_symlink() or not venv.is_dir():
        return None
    py = venv / "bin" / "python"
    if not py.is_file():
        return venv
    ver = run([str(py), "--version"], timeout=ENV_VERSION_TIMEOUT)
    return venv if ver.returncode != 0 else None


def setup_environment(path: Path, synth: bool) -> EnvResult:
    """Rebuild a broken `.venv`, force the repo's `install` task, then verify the environment.

    A `.venv` whose interpreter is missing, a dangling link or does not start is removed first.
    The `install` task runs with `--force`, so a Taskfile `status` check that only tests for the
    `.venv` folder cannot skip it. A repo of a kind that synthesizes also runs `cdk synth --profile dev`.

    Args:
        path: The repo's working tree.
        synth: Whether to run `cdk synth --profile dev` after the environment verifies.

    Returns:
        {"steps": [...], "problems": [...]}; empty problems means the environment holds.

    """
    steps: list[str] = []
    problems: list[str] = []
    if shutil.which("task") is None:
        return EnvResult(steps=steps, problems=["the task binary is not on PATH"])
    venv = broken_venv(path)
    if venv is not None:
        try:
            shutil.rmtree(venv)
        except OSError as exc:
            return EnvResult(steps=steps, problems=[f"removing the broken {venv} failed: {exc}"])
        steps.append("removed .venv, whose interpreter is missing or does not start")
    cp = run(
        ["task", "--dir", str(path), "--force", "install"],
        timeout=ENV_SETUP_TIMEOUT,
        env={"VIRTUAL_ENV": None},
    )
    if cp.returncode != 0:
        problems.append(f"task install --force failed: {_tail(cp)}")
    else:
        steps.append("ran task install --force")
    problems.extend(probe_environment(path))
    if not problems:
        steps.append("verified .venv/bin/python, dependencies and imports")
    if synth and not problems:
        cp = run(
            ["npx", "cdk", "synth", "--profile", "dev", "--quiet"],
            cwd=path,
            timeout=ENV_SYNTH_TIMEOUT,
            env={"VIRTUAL_ENV": None},
        )
        if cp.returncode != 0:
            problems.append(f"cdk synth --profile dev failed: {_tail(cp)}")
        else:
            steps.append("cdk synth --profile dev succeeded")
    return EnvResult(steps=steps, problems=problems)


def _env_kind(cfg: Config, r: LocalRepo) -> str | None:
    _troot, tset = _templates(cfg)
    kind, _how, _answers = _template_for(cfg, r, _map(tset.get("kinds") or {}, "templates kinds"))
    return kind


def _env_synth(cfg: Config, r: LocalRepo) -> bool:
    kind = _env_kind(cfg, r)
    if not kind:
        return False
    _troot, tset = _templates(cfg)
    spec = _map(_map(tset.get("kinds") or {}, "templates kinds").get(kind) or {}, "template kind")
    return bool(spec.get("synth", kind in ENV_SYNTH_KINDS))


def scope_names(st: State, repos: list[str], space: str | None) -> list[str] | None:
    """Narrow a command to the named repos and one app space.

    Returns:
        The repo names in scope, or None when neither names nor a space narrow the command.

    """
    if not repos and not space:
        return None
    names: list[str] = st.resolve(repos) if repos else list(st.local)
    if not space:
        return names
    return [n for n in names if n in st.local and st.local[n].space == space]


def environment_findings(st: State, only: list[str] | None = None) -> list[Finding]:
    """Check that every active Python repo whose creation is finished has a working environment.

    Returns:
        One finding per repo with a problem.

    """
    cfg = st.cfg
    control = os.path.normpath(fleet_file(cfg).parent.parent)
    todo = [
        r
        for name, r in sorted(st.local.items(), key=lambda kv: kv[0].lower())
        if (only is None or name in only)
        and st.lifecycle(name) not in LIFECYCLES_INACTIVE
        and os.path.normpath(r.path) != control
        and env_applicable(r.path)
        and not create_unfinished(r.path)
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        probed = list(ex.map(lambda r: probe_environment(r.path), todo))
    return [
        Finding("environment-missing", r.name, "; ".join(problems))
        for r, problems in zip(todo, probed, strict=True)
        if problems
    ]


def cmd_environment(args: argparse.Namespace, cfg: Config) -> int:
    """Check every active repo's development environment.

    With --fix, run the setup task of each repo that has a gap and verify it again.

    Returns:
        0 when no repo has a gap left, else 1.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    only = scope_names(st, args.repos, args.space)
    findings = environment_findings(st, only)
    if args.fix:
        for f in findings:
            r = st.local[f.repo]
            res = setup_environment(r.path, _env_synth(cfg, r))
            if res["problems"]:
                f.status, f.error = "failed", "; ".join(res["problems"])
            else:
                f.status = "fixed"
    data: dict[str, object] = {
        "findings": [f.as_dict() for f in findings],
        "open": sum(f.status in {"open", "failed"} for f in findings),
        "fixed": sum(f.status == "fixed" for f in findings),
    }
    emit(
        args,
        data,
        lambda: "\n".join(
            [f"{len(findings)} repos with an environment gap ({data['fixed']} fixed)"]
            + [
                f"  [{f.kind}] {f.repo}: {f.detail} ({f.status})" + (f": {f.error}" if f.error else "")
                for f in findings
            ],
        ),
    )
    return 1 if data["open"] else 0


# beads setup -------------------------------------------------------------------------------------
# Creating a repo includes its beads setup: the `.beads` config files committed, its database on
# the shared server, its entry in the control repo's beads fleet list, and a `.gitignore` that
# covers the beads runtime and database files and the standard ignores for its template kind.

BEADS_GITIGNORE = (
    ".dolt/",
    "*.db",
    ".beads-credential-key",
    ".beads/proxieddb/",
    ".beads/issues.jsonl",
    "*.gate.lock*",
)
# Tool caches every repo ignores: each checker writes its cache in the folder it runs from, the root.
TOOL_CACHE_GITIGNORE = (".ruff_cache/", ".mypy_cache/", ".pytest_cache/")
BEADS_TRACKED = (
    ".beads/config.yaml",
    ".beads/metadata.json",
    ".beads/.gitignore",
    ".beads/README.md",
)
BEADS_REQUIRED = BEADS_TRACKED[:3]
BEADS_SCRIPTS = PLUGIN_ROOT / "skills" / "polyrepo-beads" / "scripts"
BD_ARGV = ("env", "BD_ALLOW_REMOTE_MIGRATE=1", "bd", "-C")
BEADS_HOOK_CHECKS = ("Git Hooks", "Pending Migrations", "Hooks Path")
BEADS_HOOK_SUPPRESSIONS = ("git-hooks", "pending-migrations", "hooks-path")
BD_TIMEOUT = 300
BD_SLOW_TIMEOUT = 1800
RUN_TIMED_OUT = 124


def _ignore_key(line: str) -> str:
    return line.strip().rstrip("/")


def _template_ignore_lines(cfg: Config, r: LocalRepo) -> list[str]:
    """Return the ignore lines of the `.gitignore` of the template this repo's kind is built from.

    Returns:
        The non-comment lines; empty when the repo matches no template.

    """
    troot, tset = _templates(cfg)
    kind, _how, _answers = _template_for(cfg, r, _map(tset.get("kinds") or {}, "templates kinds"))
    f = troot / kind / ".gitignore" if kind else None
    if f is None or not f.is_file():
        return []
    return [ln.strip() for ln in f.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def gitignore_missing(cfg: Config, r: LocalRepo) -> list[str]:
    """List the ignore lines the repo's `.gitignore` lacks: the beads ones and its kind's standard ones.

    Returns:
        The missing lines, in order.

    """
    f = r.path / ".gitignore"
    have = {_ignore_key(ln) for ln in f.read_text().splitlines()} if f.is_file() else set()
    want = [*BEADS_GITIGNORE, *TOOL_CACHE_GITIGNORE, *_template_ignore_lines(cfg, r)]
    out: list[str] = []
    for w in want:
        if _ignore_key(w) not in have and w not in out:
            out.append(w)
    return out


def ensure_gitignore(cfg: Config, r: LocalRepo) -> list[str]:
    """Append the missing ignore lines to the repo's `.gitignore`.

    Returns:
        The lines added.

    """
    miss = gitignore_missing(cfg, r)
    if not miss:
        return []
    f = r.path / ".gitignore"
    text = f.read_text() if f.is_file() else ""
    sep = "" if not text or text.endswith("\n") else "\n"
    f.write_text(
        f"{text}{sep}\n# Beads runtime and database files, and the standard ignores (polyrepo)\n"
        + "\n".join(miss)
        + "\n",
    )
    return miss


def _beads_prefix(cfg: Config) -> str:
    """Read the fleet's issue prefix from the control repo's beads config.

    Returns:
        The prefix.

    Raises:
        PolyrepoError: when the control repo has none.

    """
    cp = run(["bd", "config", "get", "issue_prefix"], cwd=fleet_file(cfg).parent.parent)
    prefix = cp.stdout.strip()
    if cp.returncode != 0 or not prefix:
        msg = "could not read issue_prefix from the beads config of the control repo"
        raise PolyrepoError(msg)
    return prefix


def _beads_port() -> int:
    return int(os.environ.get("ATW_BEADS_PORT") or 3308)


def _server_databases() -> set[str]:
    """Return the database names on the shared Dolt server.

    Returns:
        The names.

    Raises:
        PolyrepoError: when the server cannot be listed.

    """
    cp = run(
        [
            "env",
            f"BEADS_SHARED_PORT={_beads_port()}",
            "uv",
            "run",
            "--quiet",
            str(BEADS_SCRIPTS / "beads_server.py"),
            "list",
        ],
        timeout=120,
    )
    if cp.returncode != 0:
        msg = f"could not list the shared Dolt server's databases: {_last_line(cp)}"
        raise PolyrepoError(msg)
    return {ln.strip() for ln in cp.stdout.splitlines() if ln.strip()}


@dataclasses.dataclass(frozen=True)
class _BeadsTarget:
    """Where a repo's beads live: its folder, issue prefix, sync remote, database and server port."""

    path: Path
    prefix: str
    remote: str
    db: str
    port: int


BEADS_CONFIG = ".beads/config.yaml"
ORPHAN_REMOTE_LINE = re.compile(r"^# (?:sync\.)?remote: ")
"""A comment line `bd` leaves at column 0 holding a remote it replaced."""
SYNC_REMOTE_LINE = re.compile(r"^(?P<indent>[ \t]+)remote:")
"""The `remote:` line inside the beads config's `sync:` block."""
BLOCK_INDENT = re.compile(r"^(?P<indent>[ \t]+)[^ \t#]")
"""An indented key line of a YAML block, whose indent the block's other keys share."""
BEADS_REMOTE_SUBJECT = "chore(beads): point the sync remote at the repository"


def beads_remote_url(cfg: Config, name: str, origin: str | None) -> str:
    """Return the beads sync remote a repo must have: its GitHub repository, in the `git+https` form `bd` writes.

    Returns:
        `git+https://github.com/<owner>/<repo>.git` of the repo's origin; of the owner's repo of
        that name when origin is no GitHub URL.

    """
    parsed = parse_github_url(origin)
    url = f"https://github.com/{parsed[0]}/{parsed[1]}.git" if parsed else cfg.github_url(name)
    return f"git+{url}"


def _beads_sync_remote(path: Path) -> str | None:
    """Read `sync.remote` from a repo's beads config.

    Returns:
        The remote, or None when the file or the key is missing or the file is not YAML.

    """
    try:
        text = (path / BEADS_CONFIG).read_text()
    except OSError:
        return None
    return _sync_remote_of(text)


def _sync_remote_of(text: str) -> str | None:
    """Read `sync.remote` from the text of a beads config.

    Returns:
        The remote, or None when the key is missing or the text is not YAML.

    """
    try:
        data: object = YAML(typ="safe").load(text)
    except YAMLError:
        return None
    sync = data.get("sync") if isinstance(data, dict) else None
    remote = sync.get("remote") if isinstance(sync, dict) else None
    return remote if isinstance(remote, str) and remote else None


def _dolt_remotes(path: Path) -> dict[str, str]:
    """List the Dolt remotes registered in a repo's beads database.

    Returns:
        Each remote's name with its URL.

    Raises:
        PolyrepoError: when `bd dolt remote list` fails or prints no JSON list.

    """
    cp = _bd(path, "dolt", "remote", "list", "--json", timeout=60)
    if cp.returncode != 0:
        msg = f"{path.name}: bd dolt remote list failed: {_last_line(cp)}"
        raise PolyrepoError(msg)
    try:
        rows: object = json.loads(cp.stdout or "[]")
    except ValueError as exc:
        msg = f"{path.name}: bd dolt remote list printed no JSON: {exc}"
        raise PolyrepoError(msg) from exc
    if not isinstance(rows, list):
        msg = f"{path.name}: bd dolt remote list printed no JSON list"
        raise PolyrepoError(msg)
    return {str(row["name"]): str(row.get("url") or "") for row in rows if isinstance(row, dict) and row.get("name")}


def _orphan_remote_lines(path: Path, want: str) -> list[str]:
    """Return the orphan remote comment lines of a repo's beads config that name another repository.

    Returns:
        The lines, without their line ends.

    """
    try:
        text = (path / BEADS_CONFIG).read_text()
    except OSError:
        return []
    return _orphan_lines_of(text, want)


def _orphan_lines_of(text: str, want: str) -> list[str]:
    """Return the orphan remote comment lines of a beads config's text that name another repository.

    Returns:
        The lines, without their line ends.

    """
    return [
        ln
        for ln in text.splitlines()
        if ORPHAN_REMOTE_LINE.match(ln) and not same_github_repo(ln.split(":", 1)[1].strip().strip('"'), want)
    ]


def beads_remote_problem(path: Path, want: str) -> str | None:
    """Say how a repo's beads remotes differ from its GitHub repository, if they do.

    The config's `sync.remote`, the Dolt remote `origin` and any orphan remote comment line are
    compared with the repository, whatever the URL form (`git+` or not).

    A PolyrepoError from listing the Dolt remotes propagates.

    Returns:
        One sentence naming each stale value; None when every one names the repository.

    """
    stale: list[str] = []
    sync = _beads_sync_remote(path)
    if not same_github_repo(sync, want):
        stale.append(f"sync.remote is {sync or 'missing'}")
    origin = _dolt_remotes(path).get("origin")
    if not same_github_repo(origin, want):
        stale.append(f"the Dolt remote origin is {origin or 'missing'}")
    orphans = _orphan_remote_lines(path, want)
    if orphans:
        stale.append(f"{len(orphans)} orphan remote comment line(s) name another repository")
    return f"{'; '.join(stale)}; the repository is {want}" if stale else None


def repoint_beads_remote(path: Path, want: str) -> list[str]:
    """Point a repo's beads sync remote and Dolt remote `origin` at its repository, and drop orphan lines.

    `bd dolt remote add` rewrites `sync.remote` in `.beads/config.yaml` itself; a remote that
    already reads exactly `want` in both places is left alone.

    Returns:
        One line per step taken.

    Raises:
        GitFailedError: when a `bd` step fails, or the config does not name `want` afterwards.

    """
    steps: list[str] = []
    try:
        origin = _dolt_remotes(path).get("origin")
    except PolyrepoError as exc:
        raise GitFailedError(str(exc)) from exc
    if origin != want or _beads_sync_remote(path) != want:
        if origin is not None:
            must(_bd(path, "dolt", "remote", "remove", "origin", timeout=60))
        must(_bd(path, "dolt", "remote", "add", "origin", want, timeout=60))
        steps.append(f"pointed the beads sync remote and the Dolt remote origin at {want}")
    if _orphan_remote_lines(path, want):
        f = path / BEADS_CONFIG
        kept = [ln for ln in f.read_text().splitlines(keepends=True) if not ORPHAN_REMOTE_LINE.match(ln)]
        f.write_text("".join(kept))
        steps.append("removed the orphan remote comment lines")
    if _beads_sync_remote(path) != want:
        msg = f"{path.name}: {BEADS_CONFIG} sync.remote is {_beads_sync_remote(path)}, not {want}"
        raise GitFailedError(msg)
    return steps


def _beads_config_with_remote(text: str, want: str) -> str:
    """Return a beads config's text with `sync.remote` naming `want` and no orphan remote comment lines.

    The orphan lines go only when one of them names another repository, as `repoint_beads_remote`
    drops them; a `sync.remote` that already names `want` is left as written.

    Returns:
        The new text; the same text when nothing needs to change.

    """
    lines = text.splitlines(keepends=True)
    if _orphan_lines_of(text, want):
        lines = [ln for ln in lines if not ORPHAN_REMOTE_LINE.match(ln)]
    kept = "".join(lines)
    return kept if _sync_remote_of(kept) == want else "".join(_with_remote_line(lines, want))


def _in_yaml_block(line: str) -> bool:
    """Say whether a line, without its line end, still belongs to the top-level key above it.

    Returns:
        True for a blank, indented or comment line.

    """
    return not line or line[0] in " \t#"


def _with_remote_line(lines: list[str], want: str) -> list[str]:
    """Set the `remote:` line of the top-level `sync:` block to `want`, adding the line or the block.

    Returns:
        The config's lines, with their line ends.

    """
    stripped = [ln.rstrip() for ln in lines]
    remote_line = f'remote: "{want}"\n'
    if "sync:" not in stripped:
        tail = "" if not lines or lines[-1].endswith("\n") else "\n"
        return [*lines, f"{tail}sync:\n    {remote_line}"]
    start = stripped.index("sync:") + 1
    block = list(itertools.takewhile(_in_yaml_block, stripped[start:]))
    indent = next((m["indent"] for m in map(BLOCK_INDENT.match, block) if m), "    ")
    found = next((start + i for i, ln in enumerate(block) if SYNC_REMOTE_LINE.match(ln)), None)
    if found is None:
        return [*lines[:start], f"{indent}{remote_line}", *lines[start:]]
    return [*lines[:found], f"{indent}{remote_line}", *lines[found + 1 :]]


def _beads_remote_tree(want: str, primary: Path) -> TreeFn:
    """Make the sync tree function that lands a beads config whose `sync.remote` names `want`.

    In each tree the config is brought to `want` by `_beads_config_with_remote` and committed; a
    tree whose config is already that text and committed is current. A tree with no beads config
    needs nothing. `primary` is the primary tree, whose hooks a commit in a linked worktree runs.

    Returns:
        The tree function `_land_sync` runs on each branch.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        f = tree / BEADS_CONFIG
        if not f.is_file():
            return {"state": "current"}
        cur = f.read_text()
        target = _beads_config_with_remote(cur, want)
        res: dict[str, object] = {"state": _beads_config_state(tree, cur, target), "paths": [BEADS_CONFIG]}
        if _sync_remote_of(target) != want:
            return {**res, "status": "failed", "detail": f"{BEADS_CONFIG}: sync.remote cannot be set to {want}"}
        if res["state"] == "current" or not write:
            return res
        return {**res, **_commit_beads_config(tree, target, hooks_config(git, primary, tree))}

    return tree_fn


def _beads_config_state(tree: Path, cur: str, target: str) -> str:
    """Classify a tree's beads config against the text it should have, on disk and committed.

    Returns:
        `current` when the file and its committed copy are both the target, else `beads-remote-stale`.

    """
    committed = git_out(tree, "show", f"HEAD:{BEADS_CONFIG}")
    in_place = cur == target and committed == target.strip()
    return "current" if in_place else "beads-remote-stale"


def _commit_beads_config(tree: Path, target: str, git_config: Sequence[str]) -> dict[str, object]:
    """Write the beads config's target text in a tree and commit it on the branch checked out there.

    Returns:
        Nothing when it committed, else the failed status and its detail.

    """
    (tree / BEADS_CONFIG).write_text(target)
    try:
        _commit_paths(tree, [BEADS_CONFIG], BEADS_REMOTE_SUBJECT, force=True, git_config=git_config)
    except GitFailedError as exc:
        git(tree, "reset", "-q", "--", BEADS_CONFIG)
        return {"status": "failed", "detail": str(exc)}
    return {}


def _land_beads_remote(cfg: Config, r: LocalRepo, run_mode: RunMode, want: str) -> dict[str, object]:
    """Land, or plan, a repo's beads config with `sync.remote` naming `want`, as the syncs land theirs.

    `.beads/config.yaml` is tier 2: a primary tree on the default branch takes it there; one on the
    integration branch takes it on the default branch in a separate worktree and on the integration
    branch in the primary tree (`_land_sync`).

    Returns:
        {repo, state, ...}; in two-branch mode with `branches`.

    """
    return _land_sync(cfg, r, run_mode, _beads_remote_tree(want, r.path))


def _beads_landing_line(result: Mapping[str, object], *, write: bool) -> str:
    """Say in one line what landing the beads config did, or would do, on each branch.

    Returns:
        `.beads/config.yaml <landed|NOT landed|plan>: <branch>: <outcome>; ...`.

    """
    branches = result.get("branches")
    outs = branches if isinstance(branches, dict) else {"primary tree": result}
    parts = [f"{branch}: {_landing_outcome(out)}" for branch, out in outs.items() if isinstance(out, dict)]
    verdict = ("landed" if landed(result, write=True) else "NOT landed") if write else "plan"
    return f"{BEADS_CONFIG} {verdict}: {'; '.join(parts)}"


def _landing_outcome(out: Mapping[str, object]) -> str:
    """Name a branch's landing outcome: its action, status, commit and detail, else its state.

    Returns:
        The outcome, comma-separated.

    """
    words = [str(out[key]) for key in ("action", "status", "commit", "detail") if out.get(key)]
    return ", ".join(words) or str(out.get("state"))


def _beads_files(t: _BeadsTarget, *, shared: bool) -> None:
    """Write `.beads/config.yaml` and `.beads/metadata.json` in shared-server or embedded mode.

    A `project_id` already in the metadata is kept.
    """
    beads = t.path / ".beads"
    beads.mkdir(mode=0o700, exist_ok=True)
    cfgtext = f'issue-prefix: "{t.prefix}"\nsync:\n    remote: "{t.remote}"\n'
    meta: dict[str, object] = {"database": "dolt", "backend": "dolt"}
    if shared:
        cfgtext += f"dolt:\n    shared-server: true\n    port: {t.port}\n    database: {t.db}\n"
        meta.update(dolt_mode="server", dolt_server_port=t.port, dolt_database=t.db)
    else:
        meta.update(dolt_mode="embedded")
    try:
        old = json.loads((beads / "metadata.json").read_text())
    except OSError, ValueError:
        old = {}
    if shared and old.get("project_id"):
        meta["project_id"] = old["project_id"]
    (beads / "config.yaml").write_text(cfgtext)
    (beads / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")


def _bd(path: Path, *args: str, timeout: int = BD_TIMEOUT) -> subprocess.CompletedProcess[str]:
    return run([*BD_ARGV, str(path), *args], timeout=timeout)


def _run_slow(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one slow, idempotent step of the beads setup, and once more when it times out.

    A rerun picks the step up where the timeout stopped it, so a slow clone needs no manual rerun.

    Returns:
        The last attempt's completed process.

    """
    cp = run(argv, timeout=BD_SLOW_TIMEOUT)
    return run(argv, timeout=BD_SLOW_TIMEOUT) if cp.returncode == RUN_TIMED_OUT else cp


def _first_branch_commit(cfg: Config, name: str, t: _BeadsTarget) -> str:
    """Make the first commit of a repo that has none, so its default branch can be pushed.

    The branch starts with the repo's beads config. Staged files are not this setup's to commit.

    Returns:
        A line naming what was committed.

    Raises:
        GitFailedError: when other files are staged, or the commit fails.

    """
    path, b = t.path, cfg.default_branch
    if git(path, "diff", "--cached", "--quiet").returncode != 0:
        msg = f"{name} has no commit and has staged files: commit them on {b}, then run beads-setup again"
        raise GitFailedError(msg)
    if not (path / BEADS_CONFIG).is_file():
        _beads_files(t, shared=True)
    must(git(path, "add", "-f", "--", BEADS_CONFIG))
    message = f"chore(beads): start {b} with the beads config so the Dolt remote can push"
    must(git(path, "commit", "-m", message, timeout=300))
    return "committed the beads config as the first commit"


def _publish_default_branch(cfg: Config, name: str, t: _BeadsTarget) -> list[str]:
    """Give a GitHub repository with no branch its default branch.

    `bd dolt push` writes `refs/dolt/data` through git and refuses a remote with no branches,
    so the branch has to exist before the setup's first push.

    A failed first commit or push propagates as the GitFailedError that `must` raises.

    Returns:
        One line per step taken; none when origin already has a branch.

    """
    path, b = t.path, cfg.default_branch
    if git_out(path, "ls-remote", "--heads", "origin"):
        return []
    steps = [] if git_out(path, "rev-parse", "--verify", "-q", "HEAD") else [_first_branch_commit(cfg, name, t)]
    must(git(path, "push", "-u", "origin", b, timeout=120))
    return [*steps, f"pushed {b} to origin, which had no branch"]


def _create_beads_database(t: _BeadsTarget) -> list[str]:
    """Give the repo a database on the shared server, without `bd init`.

    `bd bootstrap` clones the repo's `refs/dolt/data` into the shared server when the remote
    has it. When it has not, bootstrap creates a fresh database only as an embedded store, so
    the repo is bootstrapped in embedded mode, given the fleet prefix, pushed to
    `refs/dolt/data`, and bootstrapped again in shared-server mode, which clones it. A failed
    step propagates as the GitFailedError that `must` raises.

    Returns:
        One line per step taken.

    """
    path = t.path
    steps: list[str] = []
    remote_has = git_out(path, "ls-remote", "origin", "refs/dolt/data")
    if not remote_has:
        _beads_files(t, shared=False)
        must(_run_slow([*BD_ARGV, str(path), "bootstrap", "--yes"]))
        must(_run_slow([*BD_ARGV, str(path), "rename-prefix", f"{t.prefix}-", "--repair"]))
        must(_run_slow([*BD_ARGV, str(path), "dolt", "push"]))
        shutil.rmtree(path / ".beads" / "embeddeddolt", ignore_errors=True)
        steps.append("created the database (embedded) and pushed it to refs/dolt/data")
    _beads_files(t, shared=True)
    must(_run_slow([*BD_ARGV, str(path), "bootstrap", "--yes"]))
    steps.append(f"cloned refs/dolt/data into the shared server as {t.db}")
    return steps


def _unstage(repo: Path, pattern: str) -> None:
    """Take the staged entries matching a pattern (an index-only change) out of the index."""
    names = git(repo, "diff", "--cached", "--name-only", "--", pattern).stdout.split()
    for n in names:
        git(repo, "rm", "--cached", "-q", "-f", "--", n)


def beads_setup(
    cfg: Config,
    r: LocalRepo,
    trailer: str | None = None,
) -> dict[str, object]:
    """Bring one repo to the canonical beads state, commit and push it.

    Gives it a database when the shared server has none, repairs identity, prefix and mode
    (`bd doctor --fix` and the polyrepo-beads `converge-repo.sh`), completes its `.gitignore`,
    and commits `.beads/` config files and the `.gitignore` on the default branch. When the
    environment lacks what a step needs, the step's PolyrepoError propagates.

    Returns:
        {"repo", "steps": [...], "committed": bool, "pushed": bool}.

    Raises:
        GitFailedError: when a step fails.

    """
    path, name, b = r.path, r.name, cfg.default_branch
    if git_out(path, "symbolic-ref", "--short", "-q", "HEAD") != b:
        msg = f"{name} is not on {b}"
        raise GitFailedError(msg)
    prefix, port, remote = _beads_prefix(cfg), _beads_port(), beads_remote_url(cfg, name, r.origin_url)
    head = git_out(path, "rev-parse", "HEAD")
    try:
        db = json.loads((path / ".beads" / "metadata.json").read_text()).get(
            "dolt_database",
        )
    except OSError, ValueError:
        db = None
    t = _BeadsTarget(path, prefix, remote, db or name.replace("-", "_"), port)
    steps = _beads_converge(cfg, name, t)
    steps.extend(repoint_beads_remote(path, remote))
    _unstage(path, "*.gate.lock*")
    added = ensure_gitignore(cfg, r)
    if added:
        steps.append(f"added {len(added)} lines to .gitignore")
    return _beads_commit(cfg, name, path, steps, (trailer, head))


def _beads_doctor_check(value: object) -> None:
    """Validate a doctor check and reject any remaining Beads hook repair.

    Args:
        value: One check from the doctor's JSON output.

    Raises:
        PolyrepoError: If the check is malformed or could select a hook repair.

    """
    check = _map(value, "the beads doctor check")
    name = _str(check.get("name"), "the beads doctor check name")
    status = _str(check.get("status"), "the beads doctor check status")
    if not name or status not in {"ok", "warning", "error"}:
        msg = f"Unknown beads doctor status {status!r} for {name}"
        raise PolyrepoError(msg)
    if name in BEADS_HOOK_CHECKS and status != "ok":
        msg = f"Refusing beads doctor repair: {name} is {status}; Beads Git hooks must remain absent"
        raise PolyrepoError(msg)


def _beads_doctor_preflight(path: Path) -> None:
    """Require valid diagnostics with no remaining Beads hook repair candidates.

    Args:
        path: Repository to diagnose without applying fixes.

    Raises:
        PolyrepoError: If diagnostics are malformed or select a hook repair.

    """
    result = _run_slow([*BD_ARGV, str(path), "doctor", "--json"])
    if result.returncode not in {0, 1}:
        msg = f"Beads doctor failed for {path}: {result.stderr.strip() or result.returncode}"
        raise PolyrepoError(msg)
    try:
        payload: object = json.loads(result.stdout)
    except ValueError as error:
        msg = f"Invalid beads doctor JSON for {path}"
        raise PolyrepoError(msg) from error
    checks = _seq(_map(payload, "the beads doctor result").get("checks"), "the beads doctor checks")
    if not checks:
        msg = f"Beads doctor returned no checks for {path}"
        raise PolyrepoError(msg)
    for check in checks:
        _beads_doctor_check(check)


def _beads_converge(cfg: Config, name: str, t: _BeadsTarget) -> list[str]:
    """Give the repo its database and config files, and converge its identity when it lacks one.

    Returns:
        One line per step taken.

    Raises:
        GitFailedError: when the repo still has no project_id after convergence.

    """
    path = t.path
    steps = _publish_default_branch(cfg, name, t)
    meta_f = path / ".beads" / "metadata.json"

    def project_id() -> str | None:
        try:
            meta: object = json.loads(meta_f.read_text())
            pid: object = meta.get("project_id") if isinstance(meta, dict) else None
            return pid if isinstance(pid, str) else None
        except OSError, ValueError:
            return None

    on_server = t.db in _server_databases()
    files_ok = (path / ".beads" / "config.yaml").is_file() and meta_f.is_file()
    if not on_server:
        steps.extend(_create_beads_database(t))
    elif not files_ok:
        _beads_files(t, shared=True)
        steps.append("wrote the missing .beads config files")
    if not (on_server and files_ok and project_id()):
        for slug in BEADS_HOOK_SUPPRESSIONS:
            must(_bd(path, "config", "set", f"doctor.suppress.{slug}", "true"))
        _beads_doctor_preflight(path)
        _run_slow([*BD_ARGV, str(path), "doctor", "--fix", "--yes"])
        _bd(path, "vc", "commit", "-m", "chore: record project identity")
        env = f"{CONTROL_REPO_ENV}={fleet_file(cfg).parent.parent}"
        conv = ["env", env, "bash", str(BEADS_SCRIPTS / "converge-repo.sh"), str(path)]
        must(_run_slow([*conv, "--clean"]))
        steps.append("converged to the shared-server canonical state")
        if not project_id():
            msg = f"{name}: metadata.json has no project_id after convergence"
            raise GitFailedError(msg)
    return steps


def _beads_commit(
    cfg: Config,
    name: str,
    path: Path,
    steps: list[str],
    trailer_head: tuple[str | None, str | None],
) -> dict[str, object]:
    """Commit the repo's beads config files and `.gitignore` on the default branch, and push.

    `trailer_head` is the commit message trailer and the HEAD before the setup: a commit `bd`
    made itself since then (it commits `.beads/config.yaml` when a remote changes) is pushed too.
    A failed git step propagates as the GitFailedError that `must` raises.

    Returns:
        {"repo", "steps": [...], "committed": bool, "pushed": bool}.

    """
    paths = [p for p in (*BEADS_TRACKED, ".gitignore") if (path / p).is_file()]
    must(git(path, "add", "-f", "--", *paths))
    res: dict[str, object] = {
        "repo": name,
        "steps": steps,
        "committed": False,
        "pushed": False,
    }
    trailer, head = trailer_head
    if git(path, "diff", "--cached", "--quiet", "--", *paths).returncode == 0:
        if git_out(path, "rev-parse", "HEAD") != head:
            must(git(path, "pull", "--rebase", "--autostash", "--quiet", timeout=120))
            must(git(path, "push", "origin", cfg.default_branch, timeout=120))
            res["pushed"] = True
        return res
    msg = f"chore(beads): set up beads for {name}"
    if trailer:
        msg += f"\n\n{trailer}"
    cp = git(path, "commit", "-m", msg, "--", *paths, timeout=300)
    if cp.returncode != 0:
        must(git(path, "add", "-f", "--", *paths))
        must(git(path, "commit", "-m", msg, "--", *paths, timeout=300))
    res["committed"] = True
    must(git(path, "pull", "--rebase", "--autostash", "--quiet", timeout=120))
    must(git(path, "push", "origin", cfg.default_branch, timeout=120))
    res["pushed"] = True
    return res


def _beads_remote_findings(cfg: Config, r: LocalRepo) -> list[Finding]:
    """Check that a repo's beads sync remote and Dolt remote name its GitHub repository.

    Returns:
        One `beads-remote-stale` finding when a remote names another repository or cannot be read.

    """
    try:
        stale = beads_remote_problem(r.path, beads_remote_url(cfg, r.name, r.origin_url))
    except PolyrepoError as exc:
        stale = str(exc)
    return [Finding("beads-remote-stale", r.name, stale, fix=f"beads-setup {r.name}")] if stale else []


def beads_setup_findings(st: State, space: str | None = None) -> list[Finding]:
    """Check that every active repo (or every active repo of one app space) carries its beads setup.

    The setup is its config files committed, its entry in the fleet list, and a complete
    `.gitignore`. `create` sets up a repo whose creation is unfinished.

    Returns:
        One finding per gap. The database on the server is the beads audit's check.

    """
    cfg = st.cfg
    control = os.path.normpath(fleet_file(cfg).parent.parent)
    listed = fleet_paths(cfg)
    out: list[Finding] = []
    for name, r in sorted(st.local.items(), key=lambda kv: kv[0].lower()):
        if (
            st.lifecycle(name) in LIFECYCLES_INACTIVE
            or os.path.normpath(r.path) == control
            or (space and r.space != space)
            or create_unfinished(r.path)
        ):
            continue
        missing = [p for p in BEADS_REQUIRED if not (r.path / p).is_file()]
        if missing:
            out.append(
                Finding("beads-config-missing", name, f"missing {', '.join(missing)}"),
            )
        else:
            out.extend(_beads_remote_findings(cfg, r))
            loose = [p for p in BEADS_REQUIRED if git(r.path, "ls-files", "--error-unmatch", "--", p).returncode != 0]
            if loose:
                out.append(
                    Finding(
                        "beads-config-uncommitted",
                        name,
                        f"not tracked by git: {', '.join(loose)}",
                    ),
                )
        if os.path.normpath(r.path) not in listed:
            out.append(
                Finding(
                    "beads-not-in-fleet",
                    name,
                    "not in the control repo's beads fleet list (repos.additional)",
                ),
            )
        gi = gitignore_missing(cfg, r)
        if gi:
            out.append(
                Finding(
                    "gitignore-incomplete",
                    name,
                    f".gitignore lacks {', '.join(gi)}",
                ),
            )
    return out


def cmd_beads_setup(args: argparse.Namespace, cfg: Config) -> int:
    """Check every active repo's beads setup (--check), or set up repos.

    The repos set up are the named ones or, with --all, every active repo that has a gap or
    no database on the server. Neither repos, --all nor --check propagates the PolyrepoError
    of `_beads_setup_names`.

    Returns:
        0 when nothing is left open, else 1.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    findings = beads_setup_findings(st, args.space)
    if args.check:
        data: dict[str, object] = {
            "findings": [f.as_dict() for f in findings],
            "open": len(findings),
        }
        emit(
            args,
            data,
            lambda: "\n".join(
                [f"{len(findings)} beads setup gaps"] + [f"  [{f.kind}] {f.repo}: {f.detail}" for f in findings],
            ),
        )
        return 1 if findings else 0
    names = _beads_setup_names(args, cfg, st, findings)
    results, log = _beads_setup_run(args, cfg, st, names)
    if log:
        note_change(cfg, "polyrepo beads-setup", log)
    data = {
        "repos": results,
        "open": sum("error" in x for x in results),
        "fixed": sum("error" not in x and not x.get("dry_run") for x in results),
    }
    finish_records(cfg, data)
    emit(
        args,
        data,
        lambda: "\n".join(
            f"{x['repo']}: " + str(x.get("error") or ("would set up" if x.get("dry_run") else "set up"))
            for x in results
        ),
    )
    return 1 if data["open"] else 0


def _beads_setup_names(
    args: argparse.Namespace,
    cfg: Config,
    st: State,
    findings: list[Finding],
) -> list[str]:
    """Choose the repos beads-setup works on: the named ones, or with --all every gap.

    With --all, a repo is chosen when it has a setup gap or no database on the server. A repo
    whose creation is unfinished is never chosen, and naming one propagates the PolyrepoError of
    `_refuse_unfinished`.

    Returns:
        The repo names.

    Raises:
        PolyrepoError: when neither repos nor --all is given.

    """
    if args.repos:
        wanted = st.resolve(args.repos)
        _refuse_unfinished([st.local[n] for n in wanted if n in st.local])
        return wanted
    if not args.all:
        msg = "give repo names, --all, or --check"
        raise PolyrepoError(msg)
    dbs = _server_databases()
    control = os.path.normpath(fleet_file(cfg).parent.parent)
    gaps = {f.repo for f in findings}
    names: list[str] = []
    for n, r in sorted(st.local.items(), key=lambda kv: kv[0].lower()):
        if (
            st.lifecycle(n) in LIFECYCLES_INACTIVE
            or os.path.normpath(r.path) == control
            or (args.space and r.space != args.space)
            or create_unfinished(r.path)
        ):
            continue
        try:
            db = json.loads((r.path / ".beads" / "metadata.json").read_text())
            db = db.get("dolt_database")
        except OSError, ValueError:
            db = None
        if n in gaps or (db or n.replace("-", "_")) not in dbs:
            names.append(n)
    return names


def _beads_setup_run(
    args: argparse.Namespace,
    cfg: Config,
    st: State,
    names: list[str],
) -> tuple[list[dict[str, object]], list[str]]:
    """Set up beads in each named repo, then add the set-up repos to the fleet list in one write.

    Returns:
        (one result per repo, plus one for a failed fleet list write; the lines for the commit message).

    """
    results: list[dict[str, object]] = []
    log: list[str] = []
    fleet_adds: list[Path] = []
    for n in names:
        r = st.local[n]
        if args.dry_run:
            results.append({"repo": n, "dry_run": True})
            continue
        try:
            res = beads_setup(cfg, r, args.trailer)
            if (r.path / ".beads").is_dir():
                fleet_adds.append(r.path)
        except (GitFailedError, PolyrepoError, OSError) as exc:
            res = {"repo": n, "error": str(exc)}
        results.append(res)
        if "error" not in res:
            log.append(
                f"{n}: beads set up ({'; '.join(_strs(res['steps'], 'steps')) or 'already set up'})",
            )
    if fleet_adds:
        # One write for the whole run: the fleet watcher restarts on each list change.
        try:
            log.extend(f"beads fleet list: {c}" for c in fleet_edit(cfg, add=fleet_adds))
        except (PolyrepoError, OSError) as exc:
            results.append({"repo": "(beads fleet list)", "error": str(exc)})
    return results, log


# clone -----------------------------------------------------------------------------------------


def _clone_dest(cfg: Config, name: str) -> Path:
    """Return the one folder a clone of this repo belongs in, from the config's placement.

    A by-type space whose config maps no folder to the name's type holds the clone directly;
    `Config.placement_missing` reports that missing entry.

    Args:
        cfg: The project settings.
        name: The repository name.

    Returns:
        The destination path: for a type the config places outside the root
        (`placement.outside_root`), that folder; else the app space, then the folder the config
        places its type in.

    Raises:
        PolyrepoError: when its app space folder does not exist.

    """
    outside = cfg.outside_root_folder(name)
    if outside is not None:
        return outside / name
    space = cfg.expected_space(name)
    space_dir = cfg.root / space
    if not space_dir.is_dir():
        msg = f"no app space folder {space_dir}"
        raise PolyrepoError(msg)
    sub = cfg.placement_folder(space, cfg.deprecated_base(name))
    return space_dir / sub / name if sub else space_dir / name


def _placement_missing_of(cfg: Config, name: str) -> str | None:
    """Report the placement entry the config lacks for a repository name, if any.

    Returns:
        The missing entry, stated with the fix; None when nothing is missing.

    """
    return cfg.placement_missing(cfg.expected_space(name), cfg.deprecated_base(name))


def _placement_lines(res: dict[str, object]) -> list[str]:
    """Return the report line of a missing placement entry recorded in a result.

    Returns:
        One line when the result records a missing entry, else none.

    """
    missing = res.get("placement_missing")
    return [f"missing placement entry: {missing}"] if isinstance(missing, str) and missing else []


def clones_on_disk(cfg: Config, name: str) -> list[Path]:
    """Find every clone of this repo already on disk, by folder name or by origin URL (discovery).

    Returns:
        The paths of those clones.

    """
    local, dups = discover(cfg)
    found = {r.path for n, r in local.items() if n.lower() == name.lower()}
    for n, paths in dups:
        if n.lower() == name.lower():
            found.update(paths)
    wanted = cfg.github_url(name)
    for r in local.values():
        if same_github_repo(git_out(r.path, "remote", "get-url", "origin"), wanted):
            found.add(r.path)
    return sorted(found)


def _one_clone(cfg: Config, name: str) -> Path | None:
    """Find the one folder an existing repo is in, from discovery.

    Returns:
        The clone's path, or None when the repo is not on disk.

    Raises:
        PolyrepoError: when the repo is on disk more than once.

    """
    here = clones_on_disk(cfg, name)
    if len(here) > 1:
        msg = f"{name} is on disk more than once: " + ", ".join(str(p) for p in here)
        raise PolyrepoError(msg)
    return here[0] if here else None


def cmd_path(args: argparse.Namespace, cfg: Config) -> int:
    """Report the folder an existing repo is in, from discovery: its folder name or its origin URL.

    Returns:
        0 when the repo is on disk, 1 when it is not.

    """
    name = args.repo
    found = _one_clone(cfg, name)
    res: dict[str, object] = {"repo": name, "path": str(found) if found else None}
    emit(args, res, lambda: f"{name}: {found}" if found else f"{name}: not on disk")
    return 0 if found else 1


def cmd_clone(args: argparse.Namespace, cfg: Config) -> int:
    """Clone a repo that is not on disk into the folder its name and project give it.

    A repo already on disk is reported where discovery finds it, wherever that is. A new clone of
    an active repo gets its re-index git hook and GitNexus group entry, and is queued for a
    background re-index.

    Returns:
        0 when the repo is cloned or is already on disk; 1 when its GitNexus setup failed.

    Raises:
        PolyrepoError: when the repo is on disk more than once, does not exist on GitHub, or the
            clone fails.

    """
    name = args.repo
    found = _one_clone(cfg, name)
    if found is not None:
        here: dict[str, object] = {"repo": name, "path": str(found), "cloned": False, "placement_missing": None}
        emit(args, here, lambda: f"{name}: already at {found}")
        return 0
    dest = _clone_dest(cfg, name)
    res: dict[str, object] = {
        "repo": name,
        "path": str(dest),
        "cloned": False,
        "placement_missing": _placement_missing_of(cfg, name),
    }
    if dest.exists():
        msg = f"{dest} exists and is not a git clone"
        raise PolyrepoError(msg)
    if GitHub(cfg, use_cache=False).resolve(name) is None:
        msg = f"{cfg.owner}/{name} does not exist on GitHub"
        raise PolyrepoError(msg)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cp = run(["git", "clone", cfg.github_url(name), str(dest)], timeout=600)
    if cp.returncode != 0:
        msg = f"git clone failed: {_last_line(cp)}"
        raise PolyrepoError(msg)
    res["cloned"] = True
    failures: list[str] = []
    if not cfg.is_deprecated_name(name):
        failures = gitnexus_register(cfg, dest, name)
        if (err := gitnexus_queue(cfg, [dest])) is not None:
            failures.append(err)
    if failures:
        res["gitnexus_error"] = "; ".join(failures)
    emit(
        args,
        res,
        lambda: "\n".join(
            [
                f"{name}: cloned to {dest}" + (f"; GitNexus setup failed: {res['gitnexus_error']}" if failures else ""),
                *_placement_lines(res),
            ],
        ),
    )
    return 1 if failures else 0


# rename ----------------------------------------------------------------------------------------


def rename(
    st: State,
    old: str,
    new: str,
    extra_fields: dict[str, object] | None = None,
    dry_run: bool = False,
) -> list[str]:
    """Rename a repo on GitHub and on disk together, repoint origin, and rename its manifest entry.

    The one rename operation: `rename`, `deprecate` and reconcile's name-parity repair all
    run it. It finds the local clone under either name and the GitHub repo through its
    origin (following GitHub's rename redirects), so it also completes a rename that only
    one side has made. It refuses, with the PolyrepoError of `_rename_plan`, when the new
    name matches no naming pattern (a deprecation's name, made from the old one, is not
    checked), another GitHub repo has it, the target folder exists, or
    the local default branch is not known to be pushed. A name starting with `deprecated-`
    makes the entry deprecated, dated today unless it already has a date.

    Returns:
        The steps planned (dry run) or done.

    Raises:
        GitFailedError: when a step fails part way; the message names the steps done.

    """
    plan = _rename_plan(st, old, new, extra_fields)
    if dry_run:
        return [*plan.steps, *_beads_rename_plan(st.cfg, plan)]
    done: list[str] = []
    try:
        _rename_moves(st.cfg, new, plan, done)
    except (GitFailedError, OSError) as exc:
        so_far = f" (done before it stopped: {'; '.join(done)})" if done else ""
        msg = f"{exc}{so_far}"
        raise GitFailedError(msg) from exc
    _rename_record(st, old, new, plan, done)
    return done


def _beads_rename_plan(cfg: Config, plan: _RenamePlan) -> list[str]:
    """Plan landing the renamed repo's beads config, on the branches its primary tree calls for.

    Returns:
        One line naming each branch's planned action; nothing when the clone has no beads config.

    """
    if plan.r is None or not (plan.r.path / BEADS_CONFIG).is_file():
        return []
    planned = _land_beads_remote(cfg, plan.r, "dry-run", f"git+{plan.url}")
    return [_beads_landing_line(planned, write=False)]


@dataclasses.dataclass
class _RenamePlan:
    """What a rename will do: the clone and GitHub repo it moves, and the entry it writes."""

    r: LocalRepo | None
    rec: GhRepo | None
    new_path: Path | None
    url: str
    fields: dict[str, object]
    active: bool
    steps: list[str]


def _rename_plan(
    st: State,
    old: str,
    new: str,
    extra_fields: dict[str, object] | None,
) -> _RenamePlan:
    """Check that a rename can proceed and plan its steps.

    Returns:
        The plan.

    Raises:
        PolyrepoError: when the rename cannot proceed as it stands.

    """
    cfg, man = st.cfg, st.manifest
    if old == new:
        msg = f"{old} is already named {new}"
        raise PolyrepoError(msg)
    if not cfg.is_valid_name(new):
        msg = f"{new} is refused: {cfg.naming_problem(new)}"
        raise PolyrepoError(msg)
    r = st.local.get(old) or st.local.get(new)
    parsed = parse_github_url(r.origin_url) if r else None
    rec = st.gh.resolve(parsed[1] if parsed else old)
    taken = st.gh.holder(new)
    if taken is not None and (rec is None or taken["name"] != rec["name"]):
        msg = f"{cfg.owner}/{new} already exists on GitHub"
        raise PolyrepoError(msg)
    deprecating = cfg.is_deprecated_name(new)
    url = cfg.github_url(new)
    steps: list[str] = []
    if rec and rec["name"] != new:
        steps.append(f"rename the GitHub repo {cfg.owner}/{rec['name']} to {new}")
    new_path = _rename_local_steps(cfg, r, new, url, steps) if r else None
    entry = man.entries().get(old) or man.entries().get(new) or CommentedMap()
    fields, lc = _rename_fields(cfg, new, entry, extra_fields)
    steps.append(
        f"manifest: entry {new}, " + ", ".join(f"{k} {v}" for k, v in fields.items()),
    )
    active = lc not in LIFECYCLES_INACTIVE
    if active and not deprecating and new_path:
        steps.append(
            f"GitNexus: remove the group member and index of {old}, add {new} at "
            f"{repo_group_path(cfg, new_path)} and queue its re-index",
        )
    if r and new_path:
        steps.append(
            "beads fleet list (repos.additional): "
            + (
                f"point the entry at {new_path}, or add it when it has a .beads folder"
                if active
                else f"remove {r.path}"
            ),
        )
    return _RenamePlan(r, rec, new_path, url, fields, active, steps)


def _renamed_path(cfg: Config, path: Path, new: str) -> Path:
    """Return the folder a clone belongs in once renamed: where the new name places it.

    A name goes in its app space's placement folder for its type, as a clone of it would, so a
    rename that changes the space also moves the clone there. A deprecated name keeps the
    clone's parent folder.

    Returns:
        The clone's path after the rename.

    """
    if cfg.is_deprecated_name(new):
        return path.with_name(new)
    return _clone_dest(cfg, new)


def _rename_local_steps(cfg: Config, r: LocalRepo, new: str, url: str, steps: list[str]) -> Path:
    """Check the local clone can move to its new name, appending its steps.

    Returns:
        The clone's path after the rename.

    Raises:
        PolyrepoError: when main is not known to be pushed or the new folder exists.

    """
    if r.fetch_error:
        msg = f"{r.name}: git fetch failed ({r.fetch_error}); cannot confirm {cfg.default_branch} is pushed"
        raise PolyrepoError(msg)
    if r.ahead:
        msg = f"{r.name}: {cfg.default_branch} is {r.ahead} commit(s) ahead of origin; push it first"
        raise PolyrepoError(msg)
    new_path = _renamed_path(cfg, r.path, new)
    if new_path != r.path:
        if new_path.exists():
            msg = f"{new_path} already exists"
            raise PolyrepoError(msg)
        steps.append(f"move {r.path} to {new_path}")
    if not cfg.is_deprecated_name(new) and (missing := _placement_missing_of(cfg, new)) is not None:
        steps.append(f"missing placement entry: {missing}")
    if r.origin_url != url:
        steps.append(f"point origin at {url}")
    if (r.path / BEADS_CONFIG).is_file():
        steps.append(
            f"beads: point the sync remote and the Dolt remote origin at git+{url}; land {BEADS_CONFIG} "
            "as the syncs land theirs",
        )
    return new_path


def _rename_fields(
    cfg: Config,
    new: str,
    entry: dict[str, object],
    extra_fields: dict[str, object] | None,
) -> tuple[dict[str, object], str]:
    """Work out the renamed entry's fields and lifecycle.

    Returns:
        (the fields, the lifecycle).

    """
    lc = str(entry.get("lifecycle") or "active")
    if cfg.is_deprecated_name(new):
        lc = "deprecated"
    elif lc in LIFECYCLES_INACTIVE:
        lc = "active"
    fields = entry_fields(cfg, new, lc, extra_fields)
    if lc == "deprecated":
        fields["deprecated_on"] = entry.get("deprecated_on") or today()
    return fields, lc


def _rename_moves(cfg: Config, new: str, plan: _RenamePlan, done: list[str]) -> None:
    """Rename the GitHub repo, move the clone and repoint origin, appending each step done.

    A failed git or gh step propagates as the GitFailedError that `must` raises; a failed
    move as OSError.
    """
    rec, r, new_path = plan.rec, plan.r, plan.new_path
    if rec and rec["name"] != new:
        must(
            run(
                [
                    "gh", "repo", "rename", new,
                    "--repo", f"{cfg.owner}/{rec['name']}", "--yes",
                ],
                timeout=120,
            ),
        )  # fmt: skip
        done.append(f"GitHub {rec['name']} renamed to {new}")
    if r and new_path:
        if new_path != r.path:
            new_path.parent.mkdir(parents=True, exist_ok=True)
            r.path.rename(new_path)
            done.append(f"moved {r.path} to {new_path}")
        point_origin(new_path, plan.url)
        done.append(f"origin set to {plan.url}")
        must(git(new_path, "worktree", "repair"))
        if (new_path / BEADS_CONFIG).is_file():
            want = f"git+{plan.url}"
            done.extend(repoint_beads_remote(new_path, want))
            moved = dataclasses.replace(r, name=new, path=new_path, origin_url=plan.url)
            done.append(_beads_landing_line(_land_beads_remote(cfg, moved, "write", want), write=True))


def _rename_record(st: State, old: str, new: str, plan: _RenamePlan, done: list[str]) -> None:
    """Write the renamed manifest entry, update the fleet list, and log the rename."""
    cfg, man = st.cfg, st.manifest
    if plan.rec and plan.rec["name"] != new:
        st.gh.note_rename(plan.rec["name"], new)
    if old in man.entries() and new not in man.entries():
        man.rename_entry(old, new)
    man.add_entry(new, {})
    for k, v in plan.fields.items():
        man.set_field(new, k, v)
    man.set_field(new, "local_path", None)
    man.save()
    if not cfg.is_deprecated_name(new) and plan.active and plan.new_path:
        done.extend(gitnexus_repoint(cfg, old, new, plan.new_path))
    if plan.r and plan.new_path:
        try:
            done.extend(
                f"beads fleet list: {c}" for c in fleet_after_rename(cfg, plan.r.path, plan.new_path, plan.active)
            )
        except (OSError, PolyrepoError) as exc:
            done.append(f"beads fleet list NOT updated: {exc}")
    note_change(
        cfg,
        f"polyrepo rename {old} to {new}",
        [*done, f"the manifest entry's repository is now {new}"],
    )
    st.gh.invalidate()


def _run_rename(
    args: argparse.Namespace,
    st: State,
    name: str,
    new: str,
    after: Callable[[dict[str, object], list[str]], bool] | None = None,
) -> int:
    """Run a rename for a command and report it.

    `after`, when given, runs once the rename is done (or planned, on a dry run), adds its
    own results to the report and steps, and returns False when it failed.

    Returns:
        0 on success, 1 when a step failed part way.

    """
    res: dict[str, object] = {"repo": name, "new_name": new, "dry_run": args.dry_run}
    try:
        steps: list[str] = rename(st, name, new, dry_run=args.dry_run)
        res["steps"] = steps
    except GitFailedError as exc:
        res["error"] = str(exc)
        emit(args, res, lambda: f"{name}: stopped: {res['error']}")
        return 1
    ok = after(res, steps) if after else True
    finish_records(st.cfg, res)
    head = f"dry run: rename {name} to {new}" if args.dry_run else f"{name}: renamed to {new}"
    emit(
        args,
        res,
        lambda: "\n".join(
            [head, *[f"  {s}" for s in steps], *_records_line(res)],
        ),
    )
    return 0 if ok else 1


def cmd_rename(args: argparse.Namespace, cfg: Config) -> int:
    """Rename a repo with every name it carries: the repository, its stacks and its Python names.

    The new name must match a naming pattern and end in a stack type. The repository moves on
    GitHub and on disk together, origin and the manifest follow, and the beads fleet list
    (`repos.additional`) is updated with the folder. The stack ids, the stack file names, the
    Python distribution and the import package are then brought to what the naming command
    gives the new name, and every import, dependency line and written reference to an old name
    in the other repositories is rewritten. Each repository that changes gets one worktree,
    one commit and one pull request opened with the project's PR command; the plan lists all
    of it first (`--dry-run` stops there). With no new name only the stack and Python names
    are brought into line, and `--also` brings those of further repositories into line in the
    same pull requests, so a repository that several names change still gets one.
    Anything else outside git, GitHub, the repositories and the steward's records that names the
    repo by its old name (workflow artifacts) is the caller's to update.

    Returns:
        0 on success, 1 when a step failed part way.

    """
    st = gather(cfg, fetch=True, use_cache=not args.no_cache)
    name, *others = st.resolve([args.repo, *args.also])
    new: str = args.new_name or name
    pairs = [(name, new), *[(o, o) for o in others]]

    def names(res: dict[str, object], steps: list[str]) -> bool:
        return _rename_names(st, args, pairs, res, steps)

    if new == name:
        return _run_names_only(args, st, [p[0] for p in pairs], names)
    return _run_rename(args, st, name, new, after=names)


def _run_names_only(
    args: argparse.Namespace,
    st: State,
    repos: list[str],
    names: Callable[[dict[str, object], list[str]], bool],
) -> int:
    """Bring the stack and Python names of one or more repos into line without renaming any repository.

    Returns:
        0 on success, 1 when a step failed.

    """
    steps: list[str] = []
    label = ", ".join(repos)
    res: dict[str, object] = {"repo": repos[0], "repos": repos, "dry_run": args.dry_run, "steps": steps}
    ok = names(res, steps)
    if not args.dry_run:
        note_change(st.cfg, f"polyrepo rename {label} (stack and Python names)", steps)
    finish_records(st.cfg, res)
    head = f"dry run: names of {label}" if args.dry_run else f"{label}: names"
    emit(args, res, lambda: "\n".join([head, *[f"  {s}" for s in steps], *_records_line(res)]))
    return 0 if ok else 1


# --------------------------------------------------------------------------------------------
# the names a rename covers besides the repository (name_sweep.py has the rules)

PR_COMMAND_ENV = "ATW_PR_COMMAND"
PR_TIMEOUT = 900
CHECK_TASKS = ("lint", "typecheck", "test")
APPLY_WORKERS = 4
CHECK_TIMEOUT = 3600
CHECK_TAIL_LINES = 15
TITLE_NAMES = 2
RENAME_BRANCH = "rename"
SHARED_BRANCH_SLUG = "python-layout"
KIND_NOUNS: dict[str, str] = {
    "repository": "repository",
    "stack": "stack",
    "stack-file": "stack file",
    "distribution": "Python distribution",
    "import-package": "Python package",
}


@dataclasses.dataclass
class _Subject:
    """One repository whose names change: the names, the paths that move, the clone, and whether it publishes."""

    old: str
    new: str
    path: Path
    changes: list[NameChange]
    moves: list[FileMove]
    notes: list[str]
    publishes: bool


@dataclasses.dataclass
class _NamesPlan:
    """The names a rename changes and every repository it touches."""

    subjects: list[_Subject]
    rules: list[Rule]
    edits: dict[str, list[FileEdit]]
    paths: dict[str, Path]
    held_back: dict[str, list[tuple[str, FileEdit]]]
    waits_on: dict[str, list[str]]
    keep_src: set[str] = dataclasses.field(default_factory=set)
    branch_slug: str = SHARED_BRANCH_SLUG

    def holders(self) -> list[str]:
        """Name the repositories whose names change, as they are called after the rename.

        Returns:
            The names, in the order they were given.

        """
        return [s.new for s in self.subjects]

    def slug(self) -> str:
        """Name the branch and worktree these changes share: the one repository's name, else a shared slug.

        Returns:
            The slug.

        """
        return self.subjects[0].new.lower() if len(self.subjects) == 1 else self.branch_slug


def _sweep_git(repo: Path, args: Sequence[str]) -> tuple[int, str, str]:
    """Run git for a name sweep.

    Returns:
        (exit status, stdout, stderr).

    """
    cp = git(repo, *args)
    return cp.returncode, cp.stdout, cp.stderr


def _rename_settings(cfg: Config) -> list[str]:
    """Read the paths a sweep never edits from the config's `rename` section.

    Returns:
        The fnmatch patterns of repository paths.

    """
    section = _map(cfg.raw.get("rename") or {}, "config rename")
    return _strs(section.get("sweep_exclude") or [], "rename.sweep_exclude")


def _pr_command() -> Path:
    """Read the project's PR command from `$ATW_PR_COMMAND`.

    Returns:
        The PR command's path, with `~` expanded.

    Raises:
        PolyrepoError: when `$ATW_PR_COMMAND` is unset or empty.

    """
    value = os.environ.get(PR_COMMAND_ENV)
    if not value:
        msg = f"{PR_COMMAND_ENV} is not set: set it to the command that opens the project's pull requests"
        raise PolyrepoError(msg)
    return Path(value).expanduser()


def _names_subjects(st: State, pairs: list[tuple[str, str]], *, dry_run: bool) -> tuple[list[_Subject], list[Rule]]:
    """Plan the names of each repository that changes, and the rewrites they call for.

    Returns:
        The subjects, and the rules of all of them.

    Raises:
        NameSweepError: when a repository has no local clone, a name cannot be planned, or its
            Taskfile cannot be read to tell whether it publishes a package.

    """
    cfg = st.cfg
    subjects: list[_Subject] = []
    rules: list[Rule] = []
    for old, new in pairs:
        held = st.local.get(old) or st.local.get(new)
        if held is None:
            msg = f"{old} has no local clone"
            raise NameSweepError(msg)
        path = held.path if dry_run or old == new else _renamed_path(cfg, held.path, new)
        before, after = cfg.repository_names(old), cfg.repository_names(new)
        facts = read_facts(_sweep_git, path, project_folders(before, after))
        changes, notes = plan_changes(old, facts, before, after, new)
        try:
            publishing = publishes(path)
        except TaskfileError as exc:
            msg = f"{old}: cannot tell whether it publishes a package: {exc}"
            raise NameSweepError(msg) from exc
        subjects.append(_Subject(old, new, path, changes, planned_moves(changes, facts), notes, publishing))
        rules.extend(build_rules(changes, new))
    return subjects, rules


def _names_plan(
    st: State,
    pairs: list[tuple[str, str]],
    skip: set[str],
    keep_src: set[str],
    *,
    dry_run: bool,
) -> _NamesPlan:
    """Plan the names that change and sweep every repository for the references.

    The repositories that change are swept under their new names; the others under their
    own. Archived and deprecated repositories are not swept. A repository named in `skip` is
    swept but never edited, so the plan can report what in it uses a renamed name. A repository
    whose edits use another repository's renamed package waits on it. A name that cannot be
    planned or a sweep that fails raises the NameSweepError of `name_sweep`.

    Returns:
        The plan.

    """
    subjects, rules = _names_subjects(st, pairs, dry_run=dry_run)
    excludes = _rename_settings(st.cfg)
    given = {n for pair in pairs for n in pair}
    paths: dict[str, Path] = {s.new: s.path for s in subjects}
    for name, r in st.local.items():
        if name not in given and st.lifecycle(name) not in LIFECYCLES_INACTIVE:
            paths[name] = r.path
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        swept = dict(
            zip(
                paths,
                ex.map(lambda n: sweep_repo(_sweep_git, SweepTarget(n, paths[n]), rules, excludes, write=False), paths),
                strict=True,
            ),
        )
    plan = _NamesPlan(subjects, rules, {}, paths, {}, {})
    plan.keep_src = keep_src
    _sort_edits(plan, swept, skip)
    for s in subjects:
        if s.moves and s.new not in skip:
            plan.edits.setdefault(s.new, [])
    hit = {label for found in plan.edits.values() for e in found for label in e.labels}
    for s in subjects:
        s.changes = [c for c in s.changes if c.kind != "stack" or change_label(c) in hit]
    plan.waits_on = _waits_on(plan)
    return plan


def _sort_edits(
    plan: _NamesPlan,
    swept: dict[str, list[FileEdit]],
    skip: set[str],
) -> None:
    """Sort what the sweep found into edits to make and edits held back, with the reason for each.

    A `--skip-repo` repository is only reported; a `--keep-src` repository is edited except for
    its files under `src/`.
    """
    for name, found in swept.items():
        if not found:
            continue
        if name in skip:
            plan.held_back.setdefault("skipped", []).extend((name, e) for e in found)
            continue
        kept = [e for e in found if name in plan.keep_src and e.path.startswith("src/")]
        if kept:
            plan.held_back.setdefault("kept", []).extend((name, e) for e in kept)
        if rest := [e for e in found if e not in kept]:
            plan.edits[name] = rest


def _waits_on(plan: _NamesPlan) -> dict[str, list[str]]:
    """Find the repositories whose edits use a name another repository publishes under a new name.

    Such a repository cannot install or import the new name until the other repository is
    released, so its pull request waits on it. Only a repository that publishes a package (its
    Taskfile declares `publish`) is released; one that publishes none is waited on by no one.

    Returns:
        For each waiting repository, the repositories it waits on.

    """
    published = {
        s.new: {
            change_label(c)
            for c in s.changes
            if c.kind == "import-package" or (c.kind == "distribution" and normalize(c.old) != normalize(c.new))
        }
        for s in plan.subjects
        if s.publishes
    }
    waits: dict[str, list[str]] = {}
    for name, found in plan.edits.items():
        used = {label for e in found for label in e.labels}
        if names := sorted(h for h, labels in published.items() if h != name and labels & used):
            waits[name] = names
    return waits


def _names_lines(plan: _NamesPlan) -> list[str]:
    """Write the plan as the lines the rename's steps carry.

    Returns:
        One line per name change, move, edited repository, pull request and repository left alone.

    """
    lines: list[str] = []
    for s in plan.subjects:
        lines.extend(f"name: {KIND_NOUNS[c.kind]} {c.old} -> {c.new}" for c in s.changes if c.kind != "repository")
        lines.extend(f"note: {n}" for n in s.notes)
        lines.extend(f"git mv {s.new}: {m.old} -> {m.new}" for m in s.moves)
    order = sorted(plan.edits, key=lambda n: (n not in plan.holders(), n.lower()))
    for name in order:
        found = plan.edits[name]
        files = ", ".join(f"{e.path} ({e.replacements})" for e in found[:FILES_SHOWN])
        more = f", and {len(found) - FILES_SHOWN} more" if len(found) > FILES_SHOWN else ""
        lines.append(f"edit {name}: {len(found)} file(s): {files}{more}")
    for name in order:
        line = f"pull request {name}: one worktree, one commit, opened with the project's PR command"
        if name in plan.waits_on:
            line += (
                f"; waits on {', '.join(plan.waits_on[name])}, whose new package exists only once it is published "
                "to CodeArtifact; its lock file is refreshed then, never edited"
            )
        lines.append(line)
    for why, rows in sorted(plan.held_back.items()):
        what = {
            "kept": "source kept as is by --keep-src",
        }.get(why, "named by --skip-repo")
        lines.extend(f"not edited ({what}) {name}: {e.path}" for name, e in rows)
    return lines


def _names_record(plan: _NamesPlan) -> dict[str, object]:
    """Write the plan as the JSON the rename reports under `names`.

    Returns:
        The changes, moves, edits per repository and the files left alone.

    """

    def rows(found: list[FileEdit]) -> list[dict[str, object]]:
        return [{"path": e.path, "replacements": e.replacements, "kinds": sorted(e.kinds)} for e in found]

    return {
        "changes": [
            {"repo": s.new, "kind": c.kind, "old": c.old, "new": c.new} for s in plan.subjects for c in s.changes
        ],
        "notes": [n for s in plan.subjects for n in s.notes],
        "moves": [{"repo": s.new, "old": m.old, "new": m.new} for s in plan.subjects for m in s.moves],
        "edits": {n: rows(found) for n, found in plan.edits.items()},
        "waits_on": plan.waits_on,
        "not_edited": {
            why: [{"repo": n, "path": e.path, "replacements": e.replacements, "lines": list(e.lines)} for n, e in held]
            for why, held in plan.held_back.items()
        },
    }


def _rename_names(
    st: State,
    args: argparse.Namespace,
    pairs: list[tuple[str, str]],
    res: dict[str, object],
    steps: list[str],
) -> bool:
    """Plan, and unless it is a dry run carry out, the stack and Python name changes of a rename.

    `pairs` is (old name, new name) for each repository whose names change.

    Returns:
        False when the plan failed or a repository's change did not reach a pull request.

    """
    try:
        plan = _names_plan(st, pairs, set(args.skip_repo or []), set(args.keep_src or []), dry_run=args.dry_run)
    except (NameSweepError, PolyrepoError) as exc:
        res["names_error"] = str(exc)
        steps.append(f"stack and Python names NOT planned: {exc}")
        return False
    plan.branch_slug = args.branch_slug or SHARED_BRANCH_SLUG
    lines = _names_lines(plan)
    steps.extend(lines or ["stack and Python names: already what the naming command gives, no reference to update"])
    res["names"] = _names_record(plan)
    if args.dry_run or not plan.edits:
        return True
    rows = _names_apply(st.cfg, plan, args)
    res["pull_requests"] = rows
    steps.extend(_pr_line(row) for row in rows)
    return all(row["status"] == "pr-opened" for row in rows)


def _pr_line(row: dict[str, object]) -> str:
    """Write one repository's outcome as a step line.

    Returns:
        The line.

    """
    head = f"{row['repo']}: {row['status']}"
    parts = [str(row[k]) for k in ("pr_url", "error") if row.get(k)]
    if row.get("waits_on"):
        parts.append(f"waits on {', '.join(str(w) for w in _seq(row['waits_on'], 'waits_on'))}")
    return head + (": " + "; ".join(parts) if parts else "")


def _names_apply(cfg: Config, plan: _NamesPlan, args: argparse.Namespace) -> list[dict[str, object]]:
    """Open one pull request for each repository that changes: those that wait on no one first.

    Returns:
        One row per repository: its status, pull request URL, worktree and any error.

    """
    settings = (_rename_settings(cfg), _pr_command())
    order = sorted(plan.edits, key=lambda n: (n in plan.waits_on, n not in plan.holders(), n.lower()))
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS) as ex:
        return list(ex.map(lambda name: _apply_repo(cfg, plan, name, settings, args), order))


def _apply_repo(
    cfg: Config,
    plan: _NamesPlan,
    name: str,
    settings: tuple[list[str], Path],
    args: argparse.Namespace,
) -> dict[str, object]:
    """Change one repository in a worktree on its own branch, check it, commit it and open its pull request.

    A repository that waits on the one holding a renamed package is not checked: its code
    imports a package that does not exist until that one is released.

    Returns:
        The row for this repository; `status` is `pr-opened` or the step that failed.

    """
    excludes, pr_command = settings
    if name in plan.keep_src:
        excludes = [*excludes, "src/*"]
    slug = plan.slug()
    worktree = plan.paths[name] / ".worktrees" / f"{RENAME_BRANCH}-{slug}"
    row: dict[str, object] = {"repo": name, "status": "failed", "waits_on": plan.waits_on.get(name)}
    _exclude_worktrees(plan.paths[name])
    for argv in (
        ["fetch", "origin", cfg.default_branch],
        [
            "worktree",
            "add",
            "--no-track",
            "-b",
            f"{RENAME_BRANCH}/{slug}",
            str(worktree),
            f"origin/{cfg.default_branch}",
        ],
    ):
        cp = git(plan.paths[name], *argv, timeout=FETCH_TIMEOUT if argv[0] == "fetch" else GIT_TIMEOUT)
        if cp.returncode != 0:
            row["error"] = f"git {argv[0]} failed: {_last_line(cp)}"
            return row
    row["worktree"] = str(worktree)
    if error := _stage_changes(plan, name, worktree, excludes, row):
        row["error"] = error
        return row
    failure = _run_checks(worktree, waiting=name in plan.waits_on)
    if failure:
        row["checks"] = failure
    title, body = _pr_text(plan, name)
    if failure:
        body += f"\n\nThe repository's checks failed before this pull request was opened:\n{failure}"
    _commit_and_open(worktree, (title, body), pr_command, args, row)
    return row


def _commit_and_open(
    worktree: Path,
    text: tuple[str, str],
    pr_command: Path,
    args: argparse.Namespace,
    row: dict[str, object],
) -> None:
    """Commit the staged changes with the text's subject and body, and open the pull request.

    The row gets `status` `pr-opened` (with `pr_url`), `commit-failed` or `pr-failed`.
    """
    title, body = text
    message = [body, args.trailer] if args.trailer else [body]
    for argv in (["add", "-A"], ["commit", "-m", title, *[x for m in message for x in ("-m", m)]]):
        cp = git(worktree, *argv)
        if cp.returncode != 0:
            row.update(status="commit-failed", error=_last_line(cp))
            return
    _open_pr(worktree, (title, body), (pr_command, args.pr_footer), row)


def _open_pr(
    worktree: Path,
    text: tuple[str, str],
    how: tuple[Path, str | None],
    row: dict[str, object],
) -> None:
    """Push the worktree's branch and open its pull request with the project's PR command.

    `text` is the title and body, `how` the PR command and a footer line for the body. The row gets
    `status` `pr-opened` (with `pr_url`) or `pr-failed`. The PR command prints the URL once the
    pull request exists, so a URL with a failing exit status is an open pull request whose `error`
    says what failed after it opened.
    """
    title, body = text
    pr_command, pr_footer = how
    footer = f"\n\n{pr_footer}" if pr_footer else ""
    cp = run([str(pr_command), "--title", title, "--body", body + footer], cwd=worktree, timeout=PR_TIMEOUT)
    url = cp.stdout.strip().splitlines()[0] if cp.stdout.strip() else ""
    if not url.startswith("https://"):
        row.update(status="pr-failed", error=_last_line(cp))
        return
    row.update(status="pr-opened", pr_url=url)
    if cp.returncode != 0:
        row.update(error=f"the PR command exited {cp.returncode}: {_last_line(cp)}")


def _stage_changes(
    plan: _NamesPlan,
    name: str,
    worktree: Path,
    excludes: list[str],
    row: dict[str, object],
) -> str | None:
    """Make one repository's changes in its worktree: the moves, the settings, the sweep, the import order.

    Returns:
        None when the changes are staged, else why they could not be made.

    """
    moved = False
    try:
        for s in (s for s in plan.subjects if s.new == name):
            apply_moves(_sweep_git, worktree, s.moves)
            moved = moved or any(m.new for m in s.moves)
        sweep_repo(_sweep_git, SweepTarget(name, worktree), plan.rules, excludes, write=True)
        if moved:
            row["settings"] = adjust_pyproject(worktree)
    except NameSweepError as exc:
        return str(exc)
    cp = git(worktree, "add", "-A")
    if cp.returncode == 0:
        row["ruff"] = _fix_changed_python(worktree)
    return None


def _pr_text(plan: _NamesPlan, name: str) -> tuple[str, str]:
    """Write the commit subject and the body for one repository's change.

    A repository whose own names change is titled by them; one that only follows another's
    new names says so.

    Returns:
        (the `type(scope): description` subject, the body).

    """
    own = [c for s in plan.subjects if s.new == name for c in s.changes]
    shown = [f"{KIND_NOUNS[c.kind]} {c.old} to {c.new}" for c in own]
    if shown:
        more = f" and {len(shown) - TITLE_NAMES} more" if len(shown) > TITLE_NAMES else ""
        title = f"refactor(names): rename {', '.join(shown[:TITLE_NAMES])}{more}"
    else:
        followed = plan.waits_on.get(name) or [h for h in plan.holders() if h != name]
        more = f" and {len(followed) - TITLE_NAMES} more" if len(followed) > TITLE_NAMES else ""
        title = f"refactor(names): follow the new names of {', '.join(followed[:TITLE_NAMES])}{more}"
    used = {label for e in plan.edits.get(name, []) for label in e.labels}
    lines = [
        f"- {s.new}: {KIND_NOUNS[c.kind]} {c.old} -> {c.new}"
        for s in plan.subjects
        for c in s.changes
        if s.new == name or change_label(c) in used
    ]
    if name in plan.waits_on:
        held = plan.waits_on[name]
        dists = sorted({c.new for s in plan.subjects if s.new in held for c in s.changes if c.kind == "distribution"})
        refresh = " ".join(f"--upgrade-package {d}" for d in dists or ["<library>"])
        lines.append(
            f"\nWaits on {', '.join(held)}: a new package name exists only once that library is published to "
            "CodeArtifact. Its lock file is not edited here; once the library is published, run "
            f"`uv lock {refresh}` on this branch. Never edit a pin, a lock file or a library version to get ahead "
            "of CodeArtifact.",
        )
    return title, "\n".join(lines)


def _fix_changed_python(worktree: Path) -> str:
    """Put the import order and format of the Python files the change touched right, with the repo's ruff settings.

    The new import names move a line among the groups `isort` keeps, and a longer name can
    pass the line length, so only the files the change touched are fixed (`I` rules and
    `ruff format`), and nothing else in the repository is reformatted.

    Returns:
        A short note of what ran.

    """
    cp = git(worktree, "diff", "--cached", "--name-only", "--diff-filter=AMR", "-z")
    files = [f for f in cp.stdout.split("\0") if f.endswith(".py")]
    if cp.returncode != 0 or not files:
        return "no Python files changed"
    ran: list[str] = []
    for argv in (
        ["uvx", "ruff", "check", "--select", "I", "--fix", "--fix-only", "--quiet", *files],
        ["uvx", "ruff", "format", "--quiet", *files],
    ):
        out = run(argv, cwd=worktree, timeout=CHECK_TIMEOUT)
        ran.append(f"{argv[2]} exit {out.returncode}")
    return ", ".join(ran)


def _run_checks(worktree: Path, *, waiting: bool = False) -> str | None:
    """Run the repository's own checks in the worktree, as its Taskfile declares them.

    The tasks are `lint` (ruff, and mypy where the Taskfile puts it there), `typecheck` and
    `test`. A repository that waits on a library's renamed package cannot install or import
    it until the library is released, so for it only `ruff check` runs, which needs no
    installed package.

    Returns:
        None when every check passed (or none is declared), else what failed.

    """
    if waiting:
        cp = run(["uvx", "ruff", "check", "--quiet", "."], cwd=worktree, timeout=CHECK_TIMEOUT)
        if cp.returncode != 0:
            tail = "\n".join((cp.stdout + cp.stderr).strip().splitlines()[-CHECK_TAIL_LINES:])
            return f"ruff check failed:\n{tail}"
        return None
    taskfile = worktree / "Taskfile.yml"
    declared = set(re.findall(r"(?m)^  ([a-z][\w-]*):\s*$", taskfile.read_text())) if taskfile.is_file() else set()
    for task in (t for t in CHECK_TASKS if t in declared):
        cp = run(["task", task], cwd=worktree, timeout=CHECK_TIMEOUT)
        if cp.returncode != 0:
            tail = "\n".join((cp.stdout + cp.stderr).strip().splitlines()[-CHECK_TAIL_LINES:])
            return f"task {task} failed:\n{tail}"
    return None


DEPRECATED_PR_COMMENT = "Closed: this repository is deprecated."


def open_prs(cfg: Config, repo: str) -> list[PullRequest]:
    """List a GitHub repo's open pull requests.

    When gh cannot list them, the GitFailedError that `must` raises propagates.

    Returns:
        One {number, title, url} per open pull request.

    Raises:
        PolyrepoError: when gh's answer is not a list of mappings.

    """
    cp = run(
        [
            "gh", "pr", "list", "--repo", f"{cfg.owner}/{repo}", "--state", "open",
            "--limit", "500", "--json", "number,title,url",
        ],
        timeout=120,
    )  # fmt: skip
    must(cp)
    prs: object = json.loads(cp.stdout or "[]")
    if not isinstance(prs, list):
        msg = f"gh pr list for {cfg.owner}/{repo} did not return a list"
        raise PolyrepoError(msg)
    return [parse_pull_request(p, repo, f"gh pr list for {cfg.owner}/{repo}") for p in prs]


def close_pr(cfg: Config, repo: str, number: int) -> str | None:
    """Close one pull request with the deprecation comment; its branch is kept.

    Returns:
        None when it closed, else gh's error.

    """
    cp = run(
        [
            "gh", "pr", "close", str(number), "--repo", f"{cfg.owner}/{repo}",
            "--comment", DEPRECATED_PR_COMMENT,
        ],
        timeout=120,
    )  # fmt: skip
    return None if cp.returncode == 0 else _last_line(cp)


def _close_repo_prs(cfg: Config, repo: str, dry_run: bool, res: dict[str, object], steps: list[str]) -> bool:
    """Close every open pull request of a repo, recording each in res["closed_prs"].

    Returns:
        False when the pull requests could not be listed or one did not close.

    """
    try:
        prs = open_prs(cfg, repo)
    except (GitFailedError, json.JSONDecodeError) as exc:
        pr_error = f"could not list open pull requests: {exc}"
        res["pr_error"] = pr_error
        steps.append(f"open pull requests NOT closed: {pr_error}")
        return False
    ok = True
    closed: list[dict[str, object]] = []
    for pr in prs:
        status: PrCloseStatus = "planned" if dry_run else "closed"
        error: str | None = None
        if not dry_run and (err := close_pr(cfg, repo, pr.number)):
            status, error, ok = "failed", err, False
        verb: dict[PrCloseStatus, str] = {"planned": "close", "closed": "closed", "failed": "FAILED to close"}
        steps.append(
            f"{verb[status]} pull request #{pr.number} {pr.title}" + (f": {error}" if error else ""),
        )
        row: dict[str, object] = {"number": pr.number, "title": pr.title, "url": pr.url, "status": status}
        if error:
            row["error"] = error
        closed.append(row)
    if not prs:
        steps.append("no open pull requests to close")
    res["closed_prs"] = closed
    return ok


def _worktrees(repo: Path) -> list[Worktree]:
    """List a clone's linked worktrees (not its main one).

    When git cannot list them, the GitFailedError that `must` raises propagates.

    Returns:
        One {path, locked, prunable} per linked worktree.

    """
    cp = git(repo, "worktree", "list", "--porcelain")
    must(cp)
    out: list[Worktree] = []
    for block in cp.stdout.strip().split("\n\n")[1:]:
        lines = block.splitlines()
        path = next(
            (ln[len("worktree ") :] for ln in lines if ln.startswith("worktree ")),
            None,
        )
        if path:
            out.append(
                Worktree(
                    path=Path(path),
                    locked=any(ln.startswith("locked") for ln in lines),
                    prunable=any(ln.startswith("prunable") for ln in lines),
                ),
            )
    return out


def clone_local_work(cfg: Config, repo: Path, origin_name: str) -> tuple[list[str], list[Path]]:
    """Find what would be lost if a clone were deleted: the one guard every clone deletion passes.

    The clone's `origin` must be the owner's GitHub repository named `origin_name`, and GitHub
    must hold a repository under exactly that name (not one it only redirects to). After
    `git fetch --prune origin`, every local branch must exist on origin and hold no commit
    origin lacks, and every worktree's HEAD must be on origin. The clone and every linked
    worktree must have no uncommitted changes or untracked files outside ignored paths, and the
    clone no stash.

    Returns:
        The reasons not to delete it (empty when nothing would be lost), and the linked
        worktrees that hold no such work, which may be removed.

    """
    reasons = _origin_missing(cfg, repo, origin_name)
    if reasons:
        return reasons, []
    try:
        wts = _worktrees(repo)
    except GitFailedError as exc:
        return [f"cannot list worktrees: {exc}"], []
    trees = [repo] + [w.path for w in wts if not w.prunable]
    for t in trees:
        reasons.extend(_tree_local_work(t))
    cp = git(repo, "stash", "list")
    if cp.returncode != 0:
        reasons.append(f"git stash list failed: {_last_line(cp)}")
    elif stashes := [ln for ln in cp.stdout.splitlines() if ln.strip()]:
        reasons.append(f"stash entries: {len(stashes)}")
    reasons.extend(_branch_local_work(repo))
    removable = [] if reasons else [w.path for w in wts]
    return reasons, removable


def _origin_missing(cfg: Config, repo: Path, origin_name: str) -> list[str]:
    """Check that a clone's origin is the GitHub repository `origin_name` and that it is current here.

    Returns:
        The reasons the clone may be the only copy; empty when origin is that repository and
        `git fetch --prune origin` brought its branches current.

    """
    want = f"{cfg.owner}/{origin_name}"
    cp = git(repo, "remote", "get-url", "origin")
    url = cp.stdout.strip() if cp.returncode == 0 else ""
    parsed = parse_github_url(url)
    if parsed is None:
        return [f"origin is {url or 'not set'}, not the GitHub repository {want}"]
    if f"{parsed[0]}/{parsed[1]}".lower() != want.lower():
        return [f"origin names {parsed[0]}/{parsed[1]}, not {want}"]
    view = run(["gh", "api", f"repos/{want}", "--jq", ".full_name"], timeout=60)
    if view.returncode != 0:
        return [f"no repository {want} on GitHub: {_last_line(view)}"]
    if view.stdout.strip().lower() != want.lower():
        return [f"GitHub has no repository {want}; it redirects to {view.stdout.strip()}"]
    fetched = git(repo, "fetch", "--prune", "origin", timeout=120)
    if fetched.returncode != 0:
        return [f"git fetch --prune origin failed: {_last_line(fetched)}"]
    return []


def _tree_local_work(t: Path) -> list[str]:
    """Find uncommitted or untracked files in one working tree, and commits of HEAD origin lacks.

    Returns:
        The reasons not to delete the tree.

    """
    reasons: list[str] = []
    cp = git(t, "status", "--porcelain=v1", "--untracked-files=normal")
    if cp.returncode != 0:
        reasons.append(f"{t}: git status failed: {_last_line(cp)}")
    elif files := [ln[3:] for ln in cp.stdout.splitlines() if ln.strip()]:
        reasons.append(
            f"{t}: {len(files)} uncommitted or untracked file(s): "
            + ", ".join(files[:FILES_SHOWN])
            + (" ..." if len(files) > FILES_SHOWN else ""),
        )
    cp = git(t, "rev-list", "--count", "HEAD", "--not", "--remotes=origin")
    if cp.returncode != 0:
        reasons.append(f"{t}: rev-list of HEAD failed: {_last_line(cp)}")
    elif cp.stdout.strip() not in {"", "0"}:
        reasons.append(f"{t}: HEAD has {cp.stdout.strip()} commit(s) that are not on origin")
    return reasons


def _branch_local_work(repo: Path) -> list[str]:
    """Find local branches that origin does not have, or that hold commits origin lacks.

    Returns:
        The reasons not to delete the clone.

    """
    reasons: list[str] = []
    cp = git(
        repo,
        "for-each-ref",
        "--format=%(refname:short)",
        "refs/heads",
    )
    if cp.returncode != 0:
        reasons.append(f"cannot list local branches: {_last_line(cp)}")
    for b in cp.stdout.split() if cp.returncode == 0 else []:
        if git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{b}").returncode != 0:
            reasons.append(f"branch {b} is not on origin")
            continue
        n = git(repo, "rev-list", "--count", f"refs/heads/{b}", "--not", "--remotes=origin")
        if n.returncode != 0:
            reasons.append(f"branch {b}: rev-list failed: {_last_line(n)}")
        elif n.stdout.strip() != "0":
            reasons.append(f"branch {b} has {n.stdout.strip()} commit(s) that are not on origin")
    return reasons


def delete_clone(
    cfg: Config,
    clone: Path,
    final: Path,
    dry_run: bool,
    res: dict[str, object],
) -> tuple[bool, list[str]]:
    """Delete a deprecated repo's local clone and its linked worktrees, when no work exists only in them.

    Otherwise the clone is left and the path to delete by hand is named.

    `clone` is where the clone is now and `final` where it is after the rename (the same
    path once the rename is done). `final` must be under the repository root (or directly in the folder the
    config places its type in outside the root), and its name
    must be a deprecated repository name, as the naming command reads it. The clone's GitHub
    origin must have the name of the clone's folder now, the repo's name (`clone_local_work`
    checks it and everything else that could be lost). Records the outcome in res["clone"]; the
    caller notes the steps of a deletion for the commit message.

    Returns:
        False when the clone was left in place or could not be deleted, and the steps taken or planned.

    """
    path, final = clone.resolve(), final.resolve()
    bad = (
        f"{final} is neither under {cfg.root} nor where config placement.outside_root places it"
        if not _deletable_place(cfg, final)
        else f"the naming command does not read {final.name} as a deprecated repository name"
        if not cfg.is_deprecated_name(final.name)
        else None
    )
    steps: list[str] = []
    reasons = [bad] if bad else []
    worktrees: list[Path] = []
    if not bad:
        reasons, worktrees = clone_local_work(cfg, path, path.name)
    if reasons:
        res["clone"] = {"path": str(final), "status": "refused", "reasons": reasons}
        steps.append(
            f"local clone NOT {'to be ' if dry_run else ''}deleted: {'; '.join(reasons)}; "
            f"once resolved, delete it by hand: {final}",
        )
        return False, steps
    if dry_run:
        res["clone"] = {
            "path": str(final),
            "status": "planned",
            "worktrees": [str(w) for w in worktrees],
        }
        steps.extend(f"remove linked worktree {w}" for w in worktrees)
        steps.append(f"delete the local clone {final}")
        return True, steps
    done: list[str] = []
    try:
        for w in worktrees:
            must(git(path, "worktree", "remove", "--force", "--force", str(w)))
            done.append(f"removed linked worktree {w}")
        must(git(path, "worktree", "prune"))
        shutil.rmtree(path)
    except (GitFailedError, OSError) as exc:
        res["clone"] = {"path": str(path), "status": "failed", "error": str(exc)}
        steps.extend(done)
        steps.append(
            f"local clone NOT deleted: {exc}; delete it by hand: {path}",
        )
        return False, steps
    done.append(f"deleted the local clone {path}")
    res["clone"] = {
        "path": str(path),
        "status": "deleted",
        "worktrees": [str(w) for w in worktrees],
    }
    steps.extend(done)
    return True, steps


def _deletable_place(cfg: Config, final: Path) -> bool:
    """Tell whether a clone's path is one `delete_clone` may delete a clone at.

    Returns:
        True for a path under the root other than the root, or one the config places outside it.

    """
    under_root = final.is_relative_to(cfg.root) and final != cfg.root
    return under_root or cfg.placed_outside_root(final)


def cmd_deprecate(args: argparse.Namespace, cfg: Config) -> int:
    """Deprecate a repo: rename it, close its pull requests, leave the GitNexus group, then delete its local clone.

    The rename to its deprecated- name dates the deprecation; every open pull request is
    closed with the deprecation comment; its GitNexus group member is removed and the group's
    contracts rebuilt, so a deprecated repo is never indexed with the fleet.

    The clone is deleted only when it holds no work that exists only on this machine
    (uncommitted or untracked files, a stash, commits on no remote branch, or such work in
    a linked worktree); otherwise it is left, the rest of the deprecation stands, and the
    path to delete by hand is reported. Its linked worktrees are removed with it.

    Returns:
        0 on success, 1 when a step failed part way, a pull request did not close, or the
        local clone was left in place.

    Raises:
        PolyrepoError: when the repo is already deprecated.

    """
    st = gather(cfg, fetch=True, use_cache=not args.no_cache)
    (name,) = st.resolve([args.repo])
    if cfg.is_deprecated_name(name):
        msg = f"{name} is already deprecated"
        raise PolyrepoError(msg)
    new = cfg.deprecated_name(name)
    r = st.local.get(name) or st.local.get(new)

    def after(res: dict[str, object], steps: list[str]) -> bool:
        ok = _close_repo_prs(cfg, name if args.dry_run else new, args.dry_run, res, steps)
        unregistered, group_steps = _unregister_steps(cfg, {name, new}, args.dry_run, res)
        steps.extend(group_steps)
        ok = ok and unregistered
        if r is None:
            steps.append("no local clone to delete")
            return ok
        final = r.path.with_name(new)
        clone = r.path if args.dry_run else final
        deleted, clone_steps = delete_clone(cfg, clone, final, args.dry_run, res)
        steps.extend(clone_steps)
        if deleted and not args.dry_run:
            note_change(cfg, f"polyrepo deprecate {final.name}: local clone", clone_steps)
        return deleted and ok

    return _run_rename(args, st, name, new, after=after)


# agents-sync ----------------------------------------------------------------------------------


PLUGIN_ROOT_TOKEN = "${CLAUDE_PLUGIN_ROOT}"  # ruff: ignore[hardcoded-password-string] - a plugin path placeholder, not a secret
PLUGIN_IMPORT = re.compile(r"^@\$\{CLAUDE_PLUGIN_ROOT\}/(\S+?)`?\s*$", re.MULTILINE)


@dataclasses.dataclass(frozen=True)
class AgentsBlock:
    """One marked block agents-sync owns in every repo's AGENTS.md."""

    marker: str
    text: str
    exclude: frozenset[str]
    exclude_spaces: frozenset[str] = frozenset()
    legacy: str = ""

    def render(self, name: str) -> str:
        """Return the block text for one repo: `{{repo}}` becomes the repo's name.

        Returns:
            The text to write.

        """
        return self.text.replace("{{repo}}", name)

    def legacy_pattern(self) -> re.Pattern[str] | None:
        """Return the regex of the older unmarked section this block replaces, if it has one.

        The older section is `<!-- <legacy>:start -->` to `<!-- <legacy>:end -->` with the
        blank lines after it.

        Returns:
            The compiled pattern, or None when the block replaces no older section.

        """
        if not self.legacy:
            return None
        m = re.escape(self.legacy)
        return re.compile(rf"<!-- {m}:start -->.*?<!-- {m}:end -->\n*", re.DOTALL)

    def pattern(self) -> re.Pattern[str]:
        """Return the regex matching this block, markers included, whatever its BEGIN note.

        Returns:
            The compiled pattern.

        """
        m = re.escape(self.marker)
        return re.compile(rf"<!-- BEGIN {m}\b.*?<!-- END {m} -->", re.DOTALL)


def _plugin_block_body(f: Path) -> str:
    """Render a plugin block source: drop its front matter and inline every plugin import.

    A line `@${CLAUDE_PLUGIN_ROOT}/<file>` is replaced by that plugin file's content, so the
    block names no installed-plugin path and no plugin version.

    Returns:
        The block body.

    Raises:
        PolyrepoError: when an imported file is missing or a plugin path is left in the body.

    """
    text = f.read_text(encoding="utf-8")
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5 :]

    def inline(m: re.Match[str]) -> str:
        src = PLUGIN_ROOT / m.group(1)
        if not src.is_file():
            msg = f"{f.name} imports {m.group(1)}, which is not in the plugin"
            raise PolyrepoError(msg)
        return src.read_text().strip()

    body = PLUGIN_IMPORT.sub(inline, text).strip()
    if PLUGIN_ROOT_TOKEN in body:
        msg = f"{f.name} still names {PLUGIN_ROOT_TOKEN} after its imports are inlined"
        raise PolyrepoError(msg)
    return body


def _agents_blocks(cfg: Config) -> list[AgentsBlock]:
    """Return every block agents-sync owns, in the order they appear in a new AGENTS.md.

    A block's content comes from `block_file` (relative to the config folder) or from
    `plugin_file` (relative to this plugin's root, rendered by _plugin_block_body).

    Returns:
        The blocks.

    Raises:
        PolyrepoError: when a block has no source or its source file is missing.

    """
    sc = _map(cfg.raw.get("agents_sync") or {}, "config agents_sync")
    specs = [_map(s, "agents_sync block") for s in _seq(sc.get("blocks") or [], "agents_sync blocks")]
    out = []
    for spec in specs:
        marker = str(spec.get("marker") or "")
        if spec.get("plugin_file"):
            f = PLUGIN_ROOT / str(spec["plugin_file"])
        elif spec.get("block_file"):
            f = (cfg.file.parent / str(spec["block_file"])).resolve()
        else:
            msg = f"agents_sync block {marker or '(unnamed)'} names no source file"
            raise PolyrepoError(msg)
        if not marker or not f.is_file():
            msg = f"agents_sync block {marker or '(unnamed)'}: {f} not found"
            raise PolyrepoError(msg)
        body = _plugin_block_body(f) if spec.get("plugin_file") else f.read_text().strip()
        note = str(spec.get("note") or "written by polyrepo agents-sync")
        out.append(
            AgentsBlock(
                marker,
                f"<!-- BEGIN {marker}: {note} -->\n{body}\n<!-- END {marker} -->",
                frozenset(_strs(spec.get("exclude") or [], "agents_sync exclude")),
                frozenset(_strs(spec.get("exclude_spaces") or [], "agents_sync exclude_spaces")),
                str(spec.get("legacy_marker") or ""),
            ),
        )
    if not out:
        msg = "agents_sync.blocks in the polyrepo config lists no block"
        raise PolyrepoError(msg)
    return out


def _blocks_for(blocks: list[AgentsBlock], name: str, space: str = "") -> list[AgentsBlock]:
    """Return the blocks a repo receives.

    Returns:
        The blocks whose exclude list does not name the repo and whose excluded spaces do not
        include the repo's app space.

    """
    return [b for b in blocks if name not in b.exclude and space not in b.exclude_spaces]


def _literal(text: str) -> Callable[[re.Match[str]], str]:
    """Build a re.sub replacement that inserts text as written, with no backslash expansion.

    Returns:
        A replacement function that ignores its match and returns text.

    """

    def replace(_m: re.Match[str]) -> str:
        return text

    return replace


def _with_blocks(text: str | None, blocks: list[AgentsBlock], name: str) -> str:
    """Put each block into AGENTS.md text: replace its marked copy, or append one.

    Returns:
        The new text.

    """
    out = f"# {name}\n" if text is None else text
    for b in blocks:
        rx = b.pattern()
        legacy = b.legacy_pattern()
        body = b.render(name)
        if rx.search(out):
            out = rx.sub(_literal(body), out, count=1)
            if legacy is not None:
                out = legacy.sub("", out)
        elif legacy is not None and legacy.search(out):
            out = legacy.sub(_literal(body + "\n\n"), out, count=1)
        else:
            out = out.rstrip("\n") + "\n\n" + body + "\n"
    return out


def _without_blocks(text: str, blocks: list[AgentsBlock]) -> str:
    """Return the text with every owned block removed, for comparing what else changed.

    Returns:
        The text outside the owned blocks.

    """
    for b in blocks:
        text = b.pattern().sub("", text)
        legacy = b.legacy_pattern()
        if legacy is not None:
            text = legacy.sub("", text)
    return text


def _with_trailer(message: str, trailer: str | None = None) -> str:
    """End a commit message with a trailer line: the one given, else POLYREPO_COMMIT_TRAILER.

    Returns:
        The message, with the trailer after a blank line unless the message has it already.

    """
    line = trailer or os.environ.get(COMMIT_TRAILER_ENV) or ""
    return message if not line or line in message else f"{message}\n\n{line}"


def _commit_paths(
    repo: Path,
    paths: list[str],
    message: str,
    force: bool = False,
    git_config: Sequence[str] = (),
) -> None:
    """Commit only these paths, re-staging once when a pre-commit hook rewrote them.

    With force, the paths are staged even inside an ignored folder (the beads fleet list
    is a tracked file under the gitignored `.beads/`). `git_config` holds git options put before
    `add` and `commit` (for a linked worktree, the primary tree's hook folder). The message ends
    with the trailer line of POLYREPO_COMMIT_TRAILER when it is set. When the commit still fails,
    the GitFailedError that `must` raises propagates.
    """
    message = _with_trailer(message)
    add = ["add", "-f", "--"] if force else ["add", "--"]
    must(git(repo, *git_config, *add, *paths))
    cp = git(repo, *git_config, "commit", "-m", message, "--", *paths, timeout=300)
    if cp.returncode != 0:
        must(git(repo, *git_config, *add, *paths))
        must(git(repo, *git_config, "commit", "-m", message, "--", *paths, timeout=300))


AGENTS_SYNC_SUBJECT = "docs(agents): sync the shared instruction blocks"
AGENTS_SYNC_ADVANCED = frozenset({"up-to-date", "rebased", "fast-forwarded"})


def _run_mode(args: argparse.Namespace) -> RunMode:
    """Read a sync command's --check and --dry-run options.

    Returns:
        `dry-run`, `check`, or `write` when neither is given.

    """
    if args.dry_run:
        return "dry-run"
    return "check" if args.check else "write"


def _fetch_fresh(cfg: Config, repo: Path) -> str | None:
    """Fetch origin unless it was fetched within the freshness window.

    Returns:
        None on success or when the last fetch is fresh, else the last line of git's error.

    """
    return None if fetch_is_fresh(repo, cfg.ttl) else fetch_origin(repo)


def _land_sync(cfg: Config, r: LocalRepo, run_mode: RunMode, tree_fn: TreeFn) -> dict[str, object]:
    """Land, check or dry-run one sync in one repo, on the branches its primary tree's branch calls for.

    A primary tree on the default branch takes the sync there, as committed and pushed from that tree.
    One on the integration branch (`product_branch_policy.integration_branch`) takes it on the default
    branch in a separate worktree and on the integration branch in the primary tree (branch_landing.py).

    Returns:
        {repo, state, ...}; in two-branch mode with `branches`.

    """
    landing = Landing(
        git=git,
        repo=r.path,
        name=r.name,
        default_branch=cfg.default_branch,
        integration_branch=cfg.integration_branch,
        sync_subjects=frozenset(SYNC_SUBJECTS),
        fetch=lambda: _fetch_fresh(cfg, r.path),
        advance_primary=lambda: _advance_for_sync(cfg, r),
        advance_release=lambda: _advance_stop(cfg, _advance_branch(r, cfg.default_branch, {"repo": r.name})),
    )
    return {"repo": r.name, **land(landing, run_mode, tree_fn)}


def _sync_one(
    cfg: Config,
    r: LocalRepo,
    blocks: list[AgentsBlock],
    run_mode: RunMode,
    trailer: str | None,
) -> dict[str, object]:
    """Bring one repo's AGENTS.md blocks current, committed on main and pushed.

    AGENTS.md is tier 2 in every repository, tooling for building the product, so the blocks are
    committed directly on main whatever the repo's tier: no branch and no pull request. When the
    primary tree is on the integration branch, the same blocks are committed on it too (`_land_sync`).

    Returns:
        {repo, state} plus, when it wrote, the status and any detail.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        f = tree / "AGENTS.md"
        cur = f.read_text() if f.is_file() else None
        want = _with_blocks(cur, blocks, r.name)
        res: dict[str, object] = {"state": _agents_state(cur, want, blocks), "paths": ["AGENTS.md"]}
        if res["state"] == "current" or not write:
            return res
        if cur is not None and _edited_outside_blocks(tree, cur, blocks):
            return {**res, "status": "skipped", "detail": "AGENTS.md has uncommitted changes outside the synced blocks"}
        return {**res, **_commit_agents(tree, (cur, want), trailer, hooks_config(git, r.path, tree))}

    return _land_sync(cfg, r, run_mode, tree_fn)


def _ff_past_dirty_files(r: LocalRepo, branch: str) -> bool:
    """Fast-forward the checked-out main to origin/main while the tree has uncommitted changes.

    Git refuses the merge when an incoming change touches a file with uncommitted changes, and then
    nothing is moved; the uncommitted files are never changed or committed by this.

    Returns:
        True when main now equals origin/main, else False.

    """
    cp = git(r.path, "merge", "--ff-only", "--quiet", f"refs/remotes/origin/{branch}")
    return cp.returncode == 0


def _advance_for_sync(cfg: Config, r: LocalRepo) -> dict[str, object] | None:
    """Fetch origin and bring the primary tree's main up to origin/main before a commit.

    Returns:
        None when main is at or past origin/main, else {status, detail} saying why it was not
        brought up (fetch failed, no origin, dirty tree, conflict).

    """
    if not git_out(r.path, "remote", "get-url", "origin"):
        return {"status": "skipped", "detail": "no origin"}
    err = fetch_origin(r.path)
    if err:
        return _advance_stop(cfg, {"status": "fetch-failed", "detail": err})
    moved = _advance_branch(r, cfg.default_branch, {"repo": r.name, "path": str(r.path)})
    if moved["status"] == "dirty" and moved.get("ahead") == 0 and _ff_past_dirty_files(r, cfg.default_branch):
        return None
    return _advance_stop(cfg, moved)


def _advance_stop(cfg: Config, moved: dict[str, object]) -> dict[str, object] | None:
    """Read the outcome of bringing main up to origin/main.

    Returns:
        None when main is at or past origin/main, else {status, detail} saying why it was not.

    """
    if moved["status"] in AGENTS_SYNC_ADVANCED:
        return None
    detail = "; ".join(s for s in (str(moved["status"]), str(moved.get("detail") or "")) if s)
    return {"status": "skipped", "detail": f"main not brought up to origin/{cfg.default_branch}: {detail}"}


def _commit_agents(
    tree: Path,
    texts: tuple[str | None, str],
    trailer: str | None,
    git_config: Sequence[str],
) -> dict[str, object]:
    """Write the new AGENTS.md in a tree and commit it on the branch checked out there.

    `texts` is the file's current text (None when it has none) and the text it should have. A file
    that is new gets its `CLAUDE.md` symlink in the same commit. On failure the tree is put back.

    Returns:
        Nothing when it committed, else the failed status and its detail.

    """
    cur, want = texts
    f = tree / "AGENTS.md"
    f.write_text(want)
    paths = ["AGENTS.md"]
    claude = tree / "CLAUDE.md"
    if cur is None and not claude.exists() and not claude.is_symlink():
        claude.symlink_to("AGENTS.md")
        paths.append("CLAUDE.md")
    try:
        _commit_paths(tree, paths, _with_trailer(AGENTS_SYNC_SUBJECT, trailer), git_config=git_config)
    except GitFailedError as exc:
        git(tree, "reset", "-q", "--", *paths)
        if cur is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(cur)
        if "CLAUDE.md" in paths:
            claude.unlink(missing_ok=True)
        return {"status": "failed", "detail": str(exc)}
    return {}


def _agents_state(cur: str | None, want: str, blocks: list[AgentsBlock]) -> str:
    """Classify a repo's AGENTS.md against the text it should have.

    Returns:
        current, missing-file, outdated or missing-block.

    """
    if cur == want:
        return "current"
    if cur is None:
        return "missing-file"
    if all(b.pattern().search(cur) for b in blocks):
        return "outdated"
    return "missing-block"


def _edited_outside_blocks(repo: Path, cur: str, blocks: list[AgentsBlock]) -> bool:
    """Say whether AGENTS.md has uncommitted changes outside the synced blocks.

    Returns:
        True when it is modified and differs from HEAD outside the blocks, or HEAD has none.

    """
    if not git_out(repo, "status", "--porcelain", "--", "AGENTS.md"):
        return False
    head = git(repo, "show", "HEAD:AGENTS.md")
    return head.returncode != 0 or _without_blocks(head.stdout, blocks) != _without_blocks(cur, blocks)


def cmd_agents_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Write the owned blocks into every repo's AGENTS.md, committing and pushing each repo.

    Every repo is committed on main and pushed, whatever its tier: AGENTS.md is tier 2 in every
    repository. A repo whose primary tree is on the integration branch is also committed on that
    branch (see `_land_sync`).

    Returns:
        0 when every repo is current (or was brought current and pushed) on every branch, else 1.

    """
    blocks = _agents_blocks(cfg)
    repos = [
        (r, own)
        for r in _local_repos(cfg, args.repo, args.space)
        if not cfg.is_deprecated_name(r.name) and (own := _blocks_for(blocks, r.name, r.space))
    ]
    run_mode = _run_mode(args)
    write = run_mode == "write"
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        results = list(
            ex.map(lambda rb: _sync_one(cfg, rb[0], rb[1], run_mode, args.trailer), repos),
        )
    bad = [x for x in results if not landed(x, write=write)]
    counts: dict[str, int] = {}
    for x in results:
        counts[str(x["state"])] = counts.get(str(x["state"]), 0) + 1

    def text() -> str:
        lines = [
            f"{len(results)} repos: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())),
        ]
        for x in results:
            if x["state"] == "current":
                continue
            st_ = str(x.get("status", x.get("action", "")))
            detail = str(x.get("detail", ""))
            lines.append(
                f"  {x['repo']}: {x['state']}{'  ' + st_ if st_ else ''}{'  ' + detail if detail else ''}",
            )
        return "\n".join(lines)

    emit(args, {"repos": results, "counts": counts, "not_current": len(bad)}, text)
    return 1 if bad else 0


# hooks-sync -----------------------------------------------------------------------------------
# The config's `hooks_sync.block_file` is a Claude Code settings fragment whose `hooks` every repo
# registers in its own `.claude/settings.json`. A handler the block owns is identified by the script
# path that follows the environment variable in a block command (`"$VAR/ops/x.sh"` owns `ops/x.sh`),
# so a repo's older registration of the same script, through any variable, is replaced; every other
# key, event, matcher group and handler a repo has is kept. The block's `retired` list names scripts
# whose handlers are removed from every repo. With `hooks_sync.script_source`, each owned script's
# master copy is that folder's file at the same path, and every repo gets its own copy, so its hooks
# run from the repo itself (`$CLAUDE_PROJECT_DIR/<path>`) and point back to no other repository.

CLAUDE_SETTINGS = ".claude/settings.json"
HOOKS_SYNC_SUBJECT = "chore(claude): sync the shared hook registrations"
HOOK_SCRIPT_PATH = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/([^\s\"']+)")

type HookGroup = dict[str, object]
type HookEvents = dict[str, list[HookGroup]]


@dataclasses.dataclass(frozen=True)
class HooksBlock:
    """The hook registrations hooks-sync owns in every repo's .claude/settings.json."""

    events: HookEvents
    owned: frozenset[str]
    exclude: frozenset[str]
    exclude_spaces: frozenset[str]
    retired: frozenset[str] = frozenset()
    scripts: tuple[tuple[str, Path], ...] = ()

    def applies_to(self, name: str, space: str) -> bool:
        """Say whether a repo receives the block.

        Returns:
            True unless the repo or its app space is excluded.

        """
        return name not in self.exclude and space not in self.exclude_spaces

    def owns(self, handler: object) -> bool:
        """Say whether a repo's hook handler is one the block owns.

        Returns:
            True when the handler's command names a script path the block registers.

        """
        if not isinstance(handler, dict):
            return False
        command = str(handler.get("command") or "")
        return any(f"/{path}" in command for path in self.owned | self.retired)

    def script_copies(self, repo: Path) -> dict[str, Copy]:
        """Return the owned scripts the repo's copy of lacks or holds stale, with their master's content.

        Returns:
            Repository-relative path to the copy it should hold; empty when every copy is current or
            the block names no script source.

        """
        return {rel: c for rel, master in self.scripts if (c := tooling_copy_of(master, repo / rel)) is not None}


def _hook_events(value: object, what: str) -> HookEvents:
    """Validate a settings `hooks` value: event name to a list of matcher groups.

    Returns:
        The events, each group a mapping with a `hooks` list.

    Raises:
        PolyrepoError: when the value is not shaped as Claude Code hooks.

    """
    events = _map(value or {}, what)
    out: HookEvents = {}
    for event, groups in events.items():
        out[event] = [_map(g, f"{what} {event} group") for g in _seq(groups, f"{what} {event}")]
    bad = [e for e, gs in out.items() for g in gs if not isinstance(g.get("hooks"), list)]
    if bad:
        msg = f"{what}: a group under {', '.join(sorted(set(bad)))} has no hooks list"
        raise PolyrepoError(msg)
    return out


def _hooks_block(cfg: Config) -> HooksBlock | None:
    """Read the hook block the config names.

    Returns:
        The block, or None when the config has no `hooks_sync` section.

    Raises:
        PolyrepoError: when the block file is missing, unreadable or owns no script.

    """
    raw = cfg.raw.get("hooks_sync")
    if raw is None:
        return None
    spec = _map(raw, "config hooks_sync")
    f = (cfg.file.parent / str(spec.get("block_file") or "")).resolve()
    if not spec.get("block_file") or not f.is_file():
        msg = f"hooks_sync.block_file not found: {f}"
        raise PolyrepoError(msg)
    try:
        parsed: object = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"hooks_sync block {f} is not valid JSON: {exc}"
        raise PolyrepoError(msg) from exc
    events = _hook_events(_map(parsed, "hooks block").get("hooks"), "hooks block")
    commands = [
        str(_map(h, "hook").get("command") or "")
        for gs in events.values()
        for g in gs
        for h in _seq(g["hooks"], "hooks")
    ]
    owned = frozenset(m.group(1) for c in commands if (m := HOOK_SCRIPT_PATH.search(c)))
    if len(owned) == 0 or len({c for c in commands if HOOK_SCRIPT_PATH.search(c)}) != len(commands):
        msg = f"hooks_sync block {f}: every command must run a script through an environment variable path"
        raise PolyrepoError(msg)
    retired = frozenset(_strs(_map(parsed, "hooks block").get("retired") or [], "hooks block retired"))
    scripts: list[tuple[str, Path]] = []
    if spec.get("script_source"):
        source = (cfg.file.parent / str(spec["script_source"])).resolve()
        for rel in sorted(owned):
            master = source / rel
            if not master.is_file():
                msg = f"hooks_sync: the block runs {rel}, but its master copy {master} does not exist"
                raise PolyrepoError(msg)
            scripts.append((rel, master))
    return HooksBlock(
        events,
        owned,
        frozenset(_strs(spec.get("exclude") or [], "hooks_sync exclude")),
        frozenset(_strs(spec.get("exclude_spaces") or [], "hooks_sync exclude_spaces")),
        retired,
        tuple(scripts),
    )


def _strip_owned(groups: list[HookGroup], block: HooksBlock) -> list[HookGroup]:
    """Return the groups with every handler the block owns removed; emptied groups stay in place.

    Returns:
        New group mappings.

    """
    return [{**g, "hooks": [h for h in _seq(g["hooks"], "hooks") if not block.owns(h)]} for g in groups]


def _merge_group(groups: list[HookGroup], add: HookGroup) -> None:
    """Add a block group's handlers to the repo's group with the same matcher, or append the group."""
    same = next((g for g in groups if g.get("matcher", "") == add.get("matcher", "")), None)
    if same is None:
        groups.append(json.loads(json.dumps(add)))
        return
    same["hooks"] = [*_seq(same["hooks"], "hooks"), *json.loads(json.dumps(add["hooks"]))]


def _with_hooks(settings: dict[str, object], block: HooksBlock) -> dict[str, object]:
    """Merge the block's hooks into a settings object, keeping every other key and hook.

    Returns:
        The new settings object.

    """
    current = _hook_events(settings.get("hooks"), CLAUDE_SETTINGS + " hooks")
    events: HookEvents = {event: _strip_owned(groups, block) for event, groups in current.items()}
    for event, groups in block.events.items():
        target = events.setdefault(event, [])
        for g in groups:
            _merge_group(target, g)
    kept = {e: [g for g in gs if g["hooks"]] for e, gs in events.items()}
    return {**settings, "hooks": {e: gs for e, gs in kept.items() if gs}}


def _settings_text(path: Path, block: HooksBlock) -> tuple[str | None, str]:
    """Read a repo's settings file and build the text it should have.

    Returns:
        (current text or None when the file is missing, wanted text).

    Raises:
        PolyrepoError: when the file is not a JSON object or its hooks are malformed.

    """
    cur = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        parsed: object = json.loads(cur) if cur is not None else {}
    except json.JSONDecodeError as exc:
        msg = f"{CLAUDE_SETTINGS} is not valid JSON: {exc}"
        raise PolyrepoError(msg) from exc
    merged = _with_hooks(_map(parsed, CLAUDE_SETTINGS), block)
    if cur is not None and json.loads(cur) == merged:
        return cur, cur
    return cur, json.dumps(merged, indent=2, ensure_ascii=False) + "\n"


def write_hooks(cfg: Config, dest: Path, name: str, space: str) -> bool:
    """Merge the hook block into a repo's settings file on disk, committing nothing (used by create).

    Returns:
        True when the file was written, False when the project has no block or the repo is excluded.

    """
    block = _hooks_block(cfg)
    if block is None or not block.applies_to(name, space):
        return False
    path = dest / CLAUDE_SETTINGS
    cur, want = _settings_text(path, block)
    copies = block.script_copies(dest)
    apply_tooling(dest, copies)
    if cur == want:
        return bool(copies)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(want, encoding="utf-8")
    return True


def _hooks_sync_one(
    cfg: Config,
    r: LocalRepo,
    block: HooksBlock,
    run_mode: RunMode,
    trailer: str | None,
) -> dict[str, object]:
    """Bring one repo's hook registrations current, committed on main and pushed.

    `.claude/` is tier 2 in every repository, so the change is committed on main whatever the repo's
    tier, and also on the integration branch when the primary tree is on it (`_land_sync`). A tree
    whose settings file or a hook script has uncommitted changes is skipped.

    Returns:
        {repo, state, scripts} plus, when it wrote, the status and any detail.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        path = tree / CLAUDE_SETTINGS
        try:
            cur, want = _settings_text(path, block)
        except PolyrepoError as exc:
            return {"state": "invalid", "status": "skipped", "detail": str(exc)}
        copies = block.script_copies(tree)
        state = "current" if cur == want and not copies else ("missing-file" if cur is None else "outdated")
        scripts = sorted(copies)
        res: dict[str, object] = {"state": state, "scripts": scripts, "paths": [CLAUDE_SETTINGS, *scripts]}
        if state == "current" or not write:
            return res
        if git_out(tree, "status", "--porcelain", "--", CLAUDE_SETTINGS, *copies):
            return {**res, "status": "skipped", "detail": f"{CLAUDE_SETTINGS} or a hook script has uncommitted changes"}
        return {**res, **_commit_hooks(tree, (cur, want), trailer, copies, hooks_config(git, r.path, tree))}

    return _land_sync(cfg, r, run_mode, tree_fn)


def _commit_hooks(
    tree: Path,
    texts: tuple[str | None, str],
    trailer: str | None,
    copies: dict[str, Copy],
    git_config: Sequence[str],
) -> dict[str, object]:
    """Write the settings file and the hook script copies in a tree and commit them on its branch.

    Returns:
        Nothing when it committed, else the failed status and its detail.

    """
    cur, want = texts
    path = tree / CLAUDE_SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(want, encoding="utf-8")
    paths = [CLAUDE_SETTINGS, *apply_tooling(tree, copies)]
    try:
        _commit_paths(tree, paths, _with_trailer(HOOKS_SYNC_SUBJECT, trailer), git_config=git_config)
    except GitFailedError as exc:
        _undo_written(tree, paths[1:])
        git(tree, "reset", "-q", "--", CLAUDE_SETTINGS)
        if cur is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(cur, encoding="utf-8")
        return {"status": "failed", "detail": str(exc)}
    return {}


def cmd_hooks_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Merge the shared hook registrations into every repo's .claude/settings.json.

    Returns:
        0 when every repo is current (or was brought current and pushed), else 1.

    Raises:
        PolyrepoError: when the config has no `hooks_sync` section.

    """
    block = _hooks_block(cfg)
    if block is None:
        msg = "the polyrepo config has no hooks_sync section"
        raise PolyrepoError(msg)
    repos = [
        r
        for r in _local_repos(cfg, args.repo, args.space)
        if not cfg.is_deprecated_name(r.name) and block.applies_to(r.name, r.space)
    ]
    run_mode = _run_mode(args)
    write = run_mode == "write"
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        results = list(ex.map(lambda r: _hooks_sync_one(cfg, r, block, run_mode, args.trailer), repos))
    bad = [x for x in results if not landed(x, write=write)]
    counts: dict[str, int] = {}
    for x in results:
        counts[str(x["state"])] = counts.get(str(x["state"]), 0) + 1

    def text() -> str:
        head = f"{len(results)} repos: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        rows = [
            f"  {x['repo']}: {x['state']}  {x.get('status', x.get('action', ''))}  {x.get('commit', '')}  "
            f"{x.get('detail', '')}".rstrip()
            for x in results
            if x["state"] != "current"
        ]
        return "\n".join([head, *rows])

    emit(args, {"repos": results, "counts": counts, "not_current": len(bad)}, text)
    return 1 if bad else 0


# checks-sync ----------------------------------------------------------------------------------
# The config's `checks_sync.spec_file` names the project's canonical code checks: one pin per tool,
# the common pre-commit fragment and, per technology, the canonical configuration files, the pre-commit
# fragment and the configurations they replace. checks_sync.py plans what each repository receives
# from the technologies the tech-stacks scan finds in it; this section commits and pushes it. Everything
# written is tier 2 (configuration and hooks), so it is committed on main whatever the repo's tier,
# and on the integration branch too when the primary tree is on it (`_land_sync`).

VERSIONS_COPY_PATH = ".skillspoke/versions.yaml"
CHECKS_SYNC_SUBJECT = "chore(checks): sync the canonical checker configurations"
CHECKS_HOOK_SUBJECT = "chore(checks): run the canonical checks from the commit hook"
PRE_COMMIT_INSTALL_TIMEOUT = 300
FORMAT_TIMEOUT = 600
# The runner's formatting hooks, by technology: (technology, hook id, the suffixes it takes, or None for
# every file). In commit mode the runner writes the formatting in place (ruff check --fix and
# ruff format; prettier --write --ignore-unknown, which honours the repo's .prettierignore).
FORMAT_HOOKS: tuple[tuple[str, str, frozenset[str] | None], ...] = (
    ("python", "python-ruff", frozenset({".py", ".pyi"})),
    ("typescript", "ts-prettier", None),
    ("javascript", "js-prettier", None),
)


def _checks_technologies(dest: Path) -> frozenset[str]:
    """Read the technologies the repo's synced `checks.json` names.

    Returns:
        The technologies; none when the repo has no readable `checks.json`.

    """
    spec_path = dest / CHECKS_JSON
    if not spec_path.is_file():
        return frozenset()
    try:
        parsed: object = json.loads(spec_path.read_text())
    except json.JSONDecodeError:
        return frozenset()
    technologies = parsed.get("technologies") if isinstance(parsed, dict) else None
    return frozenset(s for s in technologies if isinstance(s, str)) if isinstance(technologies, list) else frozenset()


def format_rendered(dest: Path) -> list[str]:
    """Run the repo's own formatters over its uncommitted files once, before the first commit (create).

    Each formatting hook of a technology the synced `checks.json` names runs through the synced
    `.code-checks/run.py` in commit mode, the mode that writes, over the files git would commit.
    A finding a formatter cannot fix is reported, not raised: the commit hook reports it again.

    Returns:
        One problem per hook that left findings or could not run; empty when all came out clean.

    """
    runner = dest / RUNNER_MARK
    if not runner.is_file():
        return []
    listing = git_out(dest, "ls-files", "--others", "--exclude-standard", "-z") or ""
    files = [f for f in listing.split("\0") if f]
    technologies = _checks_technologies(dest)
    hooks = [(hook, suffixes) for technology, hook, suffixes in FORMAT_HOOKS if technology in technologies]
    problems: list[str] = []
    for hook, suffixes in hooks:
        targets = [f for f in files if suffixes is None or Path(f).suffix in suffixes]
        if not targets:
            continue
        cp = run([sys.executable, str(runner), "commit", hook, *targets], cwd=dest, timeout=FORMAT_TIMEOUT)
        if cp.returncode != 0:
            problems.append(f"{hook}: {_last_line(cp)}")
    return problems


@dataclasses.dataclass(frozen=True)
class ChecksSync:
    """The project's checks spec and the repos and spaces that do not receive it."""

    spec: ChecksSpec
    exclude: frozenset[str]
    exclude_spaces: frozenset[str]
    tooling: ToolingSpec | None

    def managed(self, name: str) -> tuple[str, ...]:
        """List the paths a sync writes into a repo: its shared tooling copies and the canonical checker files.

        The scan reads none of them as evidence of a technology, so a copy of shared tooling (a script
        in another language) or a checker file the sync itself wrote never puts a technology's checks
        into a repo that holds none of its own sources.

        Returns:
            Repository-relative files and folders.

        """
        tooling = self.tooling
        copies = (
            [entry.target for entry in tooling.files if name not in entry.exclude]
            if tooling is not None and name not in tooling.exclude
            else []
        )
        canonical = [dest for technology in self.spec.technologies.values() for dest in technology.files]
        return tuple(sorted({*copies, *canonical}))

    def applies_to(self, name: str, space: str) -> bool:
        """Say whether a repo receives the canonical checks.

        Returns:
            True unless the repo or its app space is excluded.

        """
        return name not in self.exclude and space not in self.exclude_spaces


def _checks_sync(cfg: Config) -> ChecksSync | None:
    """Read the checks spec the config names.

    Returns:
        The spec, or None when the config has no `checks_sync` section.

    Raises:
        PolyrepoError: when the spec file is missing or invalid.

    """
    raw = cfg.raw.get("checks_sync")
    if raw is None:
        return None
    section = _map(raw, "config checks_sync")
    spec_file = (cfg.file.parent / str(section.get("spec_file") or "")).resolve()
    if not section.get("spec_file") or not spec_file.is_file():
        msg = f"checks_sync.spec_file not found: {spec_file}"
        raise PolyrepoError(msg)
    try:
        spec = load_checks_spec(spec_file)
    except ChecksSpecError as exc:
        raise PolyrepoError(str(exc)) from exc
    return ChecksSync(
        spec,
        frozenset(_strs(section.get("exclude") or [], "checks_sync exclude")),
        frozenset(_strs(section.get("exclude_spaces") or [], "checks_sync exclude_spaces")),
        _tooling_spec(cfg),
    )


def _checks_plan(sync: ChecksSync, path: Path, name: str) -> RepoPlan:
    """Scan a working tree's technologies and plan its canonical checks.

    Returns:
        The plan.

    Raises:
        PolyrepoError: when the tree cannot be scanned or a repository file cannot be parsed.

    """
    scan = scan_repository(name, path, _git_output, sync.managed(name))
    if scan.error:
        raise PolyrepoError(scan.error)
    try:
        return plan_repository(path, [technology.name for technology in scan.technologies], sync.spec, _git_output)
    except ChecksSpecError as exc:
        raise PolyrepoError(str(exc)) from exc


def _install_pre_commit(path: Path) -> str | None:
    """Install the pre-commit hook in a primary tree (worktrees share it).

    Returns:
        None on success, else the reason it failed.

    """
    found = shutil.which("pre-commit")
    argv = [found, "install"] if found else ["uvx", "pre-commit@latest", "install"]
    try:
        cp = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv, no shell
            argv,
            cwd=path,
            capture_output=True,
            text=True,
            timeout=PRE_COMMIT_INSTALL_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"pre-commit install failed: {exc}"
    return None if cp.returncode == 0 else f"pre-commit install failed: {_last_line(cp)}"


def write_checks(cfg: Config, dest: Path, name: str, space: str) -> bool:
    """Write the canonical checks into a new repo and install its commit hook, committing nothing (create).

    Runs after `git init`, so the scan can list the rendered files.

    Returns:
        True when files were written, False when the project has no spec or the repo is excluded.

    Raises:
        PolyrepoError: when the plan cannot be made or the hook cannot be installed.

    """
    sync = _checks_sync(cfg)
    if sync is None or not sync.applies_to(name, space):
        return False
    plan = _checks_plan(sync, dest, name)
    apply_changes(dest, plan.changes)
    failure = _install_pre_commit(dest) if plan.install_pre_commit else None
    if failure:
        raise PolyrepoError(failure)
    return bool(plan.changes)


def _committable(tree: Path, changes: Sequence[FileChange]) -> list[str]:
    """Name the changed paths a commit can carry: not ignored, and present or tracked.

    A tracked path inside an ignored folder (a beads hook under `.beads/`) is kept, so the commit
    stages these paths with `git add -f`.

    Returns:
        The paths.

    """
    paths = [c.path for c in changes]
    ignored = set((git_out(tree, "check-ignore", "--", *paths) or "").splitlines())
    tracked = set((git_out(tree, "ls-files", "--", *paths) or "").splitlines())
    return [c.path for c in changes if c.path not in ignored and (c.wanted is not None or c.path in tracked)]


def _commit_changes(
    tree: Path,
    changes: Sequence[FileChange],
    message: tuple[str, str | None],
    git_config: Sequence[str],
) -> dict[str, object] | None:
    """Write these planned files and commit them on the tree's branch, putting them back on failure.

    `message` is the subject and the trailer line.

    Returns:
        None when they were committed or there was nothing to commit, else the failed status and its detail.

    """
    if not changes:
        return None
    apply_changes(tree, changes)
    paths = _committable(tree, changes)
    if not paths:
        return None
    try:
        _commit_paths(tree, paths, _with_trailer(*message), force=True, git_config=git_config)
    except GitFailedError as exc:
        git(tree, "reset", "-q", "--", *paths)
        restore_changes(tree, changes)
        return {"status": "failed", "detail": str(exc)}
    return None


def _commit_checks(
    tree: Path,
    plan: RepoPlan,
    trailer: str | None,
    git_config: Sequence[str],
) -> dict[str, object] | None:
    """Commit the planned files on the tree's branch, then the commit hook that runs them.

    The hook goes in its own later commit, so the commit that brings the canonical checks is
    made before they run on commit, as it is where `pre-commit install` writes the hook outside
    the tree.

    Returns:
        None when they were committed, else the failed status and its detail.

    """
    files = [c for c in plan.changes if not c.hook]
    hooks = [c for c in plan.changes if c.hook]
    files_failure = _commit_changes(tree, files, (CHECKS_SYNC_SUBJECT, trailer), git_config)
    return files_failure or _commit_changes(tree, hooks, (CHECKS_HOOK_SUBJECT, trailer), git_config)


def _checks_result(plan: RepoPlan) -> dict[str, object]:
    """Describe a tree's plan.

    Returns:
        {state, technologies} plus the changed paths, the removed paths, the notes and the technologies
        with no canonical checks.

    """
    res: dict[str, object] = {"state": plan.state, "technologies": list(plan.technologies)}
    extra = {
        "changes": [c.path for c in plan.changes],
        "removed": [c.path for c in plan.changes if c.wanted is None],
        "notes": list(plan.notes),
        "unchecked": list(plan.unchecked),
        "install_pre_commit": plan.install_pre_commit,
    }
    return {**res, **{key: value for key, value in extra.items() if value}}


def _for_linked_worktree(plan: RepoPlan) -> RepoPlan:
    """Keep, of a plan made in a linked worktree (the temporary `main` worktree), only the files to commit.

    The hook belongs to the primary tree, which every worktree shares, and a relative hook folder
    would put the planned write under the worktree's own `.beads/`, which a worktree never changes.
    The notes are dropped too: a fresh worktree has no installed Node packages, so its TypeScript and
    ESLint checks cannot run, and what the notes ask for is the repository's tier 1 work, which the
    primary tree's plan reports.

    Returns:
        The plan without hook changes, notes or installing pre-commit.

    """
    return dataclasses.replace(
        plan,
        changes=tuple(c for c in plan.changes if not c.hook),
        notes=(),
        install_pre_commit=False,
    )


def _checks_sync_one(
    cfg: Config,
    r: LocalRepo,
    sync: ChecksSync,
    run_mode: RunMode,
    trailer: str | None,
) -> dict[str, object]:
    """Bring one repo's canonical checks current, committed on main and pushed.

    Each branch is planned from the technologies its own tree holds (`_land_sync`). A tree with
    uncommitted changes in a planned path is skipped. In the primary tree the pre-commit hook is
    installed after the commit when it is not; a linked worktree leaves the hook alone.

    Returns:
        {repo, state, ...} plus, when it wrote, the status and any detail.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        try:
            plan = _checks_plan(sync, tree, r.name)
        except PolyrepoError as exc:
            return {"state": "invalid", "status": "skipped", "detail": str(exc)}
        plan = plan if tree == r.path else _for_linked_worktree(plan)
        res = _checks_result(plan)
        if not write or plan.state == "current":
            return res
        failure = _sync_checks_files(tree, plan, trailer, hooks_config(git, r.path, tree)) if plan.changes else None
        if failure is not None:
            return {**res, **failure}
        installed = _install_pre_commit(tree) if plan.install_pre_commit else None
        return {**res, "status": "failed", "detail": installed} if installed else res

    return _land_sync(cfg, r, run_mode, tree_fn)


def _sync_checks_files(
    tree: Path,
    plan: RepoPlan,
    trailer: str | None,
    git_config: Sequence[str],
) -> dict[str, object] | None:
    """Commit the planned files in a tree, unless a planned path has uncommitted changes.

    Returns:
        None when they were committed, else the status and its detail.

    """
    if git_out(tree, "status", "--porcelain", "--", *[c.path for c in plan.changes]):
        return {"status": "skipped", "detail": "a planned path has uncommitted changes"}
    return _commit_checks(tree, plan, trailer, git_config)


def cmd_checks_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Give every repo the canonical code checks of the technologies it holds.

    Returns:
        0 when every repo is current (or was brought current and pushed), else 1.

    Raises:
        PolyrepoError: when the config has no `checks_sync` section.

    """
    sync = _checks_sync(cfg)
    if sync is None:
        msg = "the polyrepo config has no checks_sync section"
        raise PolyrepoError(msg)
    repos = [
        r
        for r in _local_repos(cfg, args.repo, args.space)
        if not cfg.is_deprecated_name(r.name) and sync.applies_to(r.name, r.space)
    ]
    run_mode = _run_mode(args)
    write = run_mode == "write"
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        results = list(ex.map(lambda r: _checks_sync_one(cfg, r, sync, run_mode, args.trailer), repos))
    bad = [x for x in results if not landed(x, write=write)]
    counts: dict[str, int] = {}
    for x in results:
        counts[str(x["state"])] = counts.get(str(x["state"]), 0) + 1

    def row(x: dict[str, object]) -> list[str]:
        status = x.get("status", x.get("action", ""))
        head = f"  {x['repo']}: {x['state']}  {status}  {x.get('commit', '')}  {x.get('detail', '')}"
        notes = [f"      {note}" for note in _strs(x.get("notes") or [], "notes")]
        unchecked = _strs(x.get("unchecked") or [], "unchecked")
        return [
            head.rstrip(),
            *notes,
            *([f"      code with no canonical checks: {', '.join(unchecked)}"] if unchecked else []),
        ]

    def text() -> str:
        head = f"{len(results)} repos: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        return "\n".join([head, *[line for x in results if x["state"] != "current" for line in row(x)]])

    emit(args, {"repos": results, "counts": counts, "not_current": len(bad)}, text)
    return 1 if bad else 0


# versions -------------------------------------------------------------------------------------
# The config's `versions_sync.spec_file` names the central version file (versions_spec.py holds its
# schema and loader). `versions-resolve` fills it in, `versions-sync` writes it into every repo,
# `versions-update` runs both, `versions-list` prints it and `versions-tools` brings this machine's
# tools to it. The doctor's `versions` check is `versions-sync --check`.


@dataclasses.dataclass(frozen=True)
class VersionsConfig:
    """The central version file, where each repo holds its copy, and the repos and spaces that receive none."""

    spec_file: Path
    copy_path: str
    exclude: frozenset[str]
    exclude_spaces: frozenset[str]

    def applies_to(self, name: str, space: str) -> bool:
        """Say whether a repo receives the version rules.

        Returns:
            True unless the repo or its app space is excluded.

        """
        return name not in self.exclude and space not in self.exclude_spaces

    def load(self) -> VersionsSpec:
        """Read and check the central version file.

        Returns:
            Its typed view.

        Raises:
            PolyrepoError: when the file is missing or breaks its schema.

        """
        try:
            return load_versions_spec(self.spec_file)
        except VersionsSpecError as exc:
            raise PolyrepoError(str(exc)) from exc


def _versions_config(cfg: Config) -> VersionsConfig:
    """Read the config's `versions_sync` section.

    Returns:
        The section.

    Raises:
        PolyrepoError: when the config has no `versions_sync` section or its spec file is missing.

    """
    raw = cfg.raw.get("versions_sync")
    if raw is None:
        msg = "the polyrepo config has no versions_sync section"
        raise PolyrepoError(msg)
    section = _map(raw, "config versions_sync")
    spec_file = (cfg.file.parent / str(section.get("spec_file") or "")).resolve()
    if not section.get("spec_file") or not spec_file.is_file():
        msg = f"versions_sync.spec_file not found: {spec_file}"
        raise PolyrepoError(msg)
    return VersionsConfig(
        spec_file,
        _str(section.get("copy_path") or VERSIONS_COPY_PATH, "versions_sync copy_path"),
        frozenset(_strs(section.get("exclude") or [], "versions_sync exclude")),
        frozenset(_strs(section.get("exclude_spaces") or [], "versions_sync exclude_spaces")),
    )


VERSIONS_RESOLVE_SUBJECT = "chore(versions): resolve the latest versions and Lambda runtimes"


def _versions_repos(cfg: Config, vc: VersionsConfig, names: list[str] | None = None) -> list[RepoVersions]:
    """Scan every repo that receives the version rules, with its recorded tier.

    A repo whose manifest entry records no tier counts as `product`, the stricter tier.

    Returns:
        What each repo declares, sorted by name.

    Raises:
        PolyrepoError: when a repo's tracked files or manifests cannot be read.

    """
    local = _local_repos(cfg, names)
    entries = Manifest(cfg.manifest, GitHub(cfg, use_cache=True)).entries()
    chosen = [r for r in local if not cfg.is_deprecated_name(r.name) and vc.applies_to(r.name, r.space)]

    def one(r: LocalRepo) -> RepoVersions:
        entry = entries.get(r.name)
        tier = str(entry.get("tier") or "product") if entry is not None else "product"
        return scan_versions(r.name, r.path, tier)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
            return list(ex.map(one, chosen))
    except FleetScanError as exc:
        raise PolyrepoError(str(exc)) from exc


def _commit_control_file(path: Path, subject: str, body: list[str]) -> dict[str, object]:
    """Commit one control-repo file on the branch its tree is on, then pull --rebase and push.

    Returns:
        {"status": "clean" | "pushed" | "failed", "commit"?: str, "error"?: str}.

    """
    top = git_out(path.parent, "rev-parse", "--show-toplevel")
    if top is None:
        return {"status": "failed", "error": f"{path.parent} is not in a git repo"}
    root = Path(top)
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    if not git(root, "status", "--porcelain=v1", "--", rel).stdout.strip():
        return {"status": "clean"}
    message = subject + ("\n\n" + "\n".join(f"- {line}" for line in body) if body else "")
    try:
        _commit_paths(root, [rel], message)
        must(git(root, "pull", "--rebase", "--autostash", "--quiet", timeout=120))
        must(git(root, "push", timeout=120))
    except GitFailedError as exc:
        return {"status": "failed", "error": str(exc)}
    return {"status": "pushed", "commit": git_out(root, "rev-parse", "--short", "HEAD") or ""}


def _resolution_lines(res: Resolution) -> list[str]:
    runtimes = ", ".join(f"{family} {identifier}" for family, identifier in res.selected_runtimes.items())
    return [
        f"selected Lambda runtimes: {runtimes}",
        *(f"added row {name}" for name in res.added_rows),
        *(f"resolver cap {cap}" for cap in res.caps),
        *(f"removed resolver cap {name}" for name in res.removed_caps),
        *([f"no proof needed (no repository uses): {', '.join(res.skipped_proofs)}"] if res.skipped_proofs else []),
    ]


def cmd_versions_resolve(args: argparse.Namespace, cfg: Config) -> int:
    """Fill in the central version file from the registries, AWS and the proofs, then commit and push it.

    With --dry-run the file is resolved but not written.

    Returns:
        0 when the file was resolved (and pushed, or was already current), else 1.

    Raises:
        PolyrepoError: when the config or file is invalid or a resolver step fails.

    """
    vc = _versions_config(cfg)
    vc.load()
    repos = _versions_repos(cfg, vc)
    doc = read_versions_document(vc.spec_file)
    try:
        res = resolve_versions(doc, repos, cfg.file.parent.parent)
    except VersionsResolveError as exc:
        raise PolyrepoError(str(exc)) from exc
    lines = _resolution_lines(res)
    landing: dict[str, object] = {"status": "dry-run"}
    if not args.dry_run:
        write_versions_document(vc.spec_file, doc)
        landing = _commit_control_file(vc.spec_file, VERSIONS_RESOLVE_SUBJECT, lines)
    data: dict[str, object] = {"repos": len(repos), "changes": lines, **landing}
    emit(args, data, lambda: "\n".join([f"versions-resolve over {len(repos)} repos: {landing['status']}", *lines]))
    return 0 if landing["status"] in {"dry-run", "clean", "pushed"} else 1


# versions-sync ---------------------------------------------------------------------------------

VERSIONS_SYNC_SUBJECT = "chore(versions): sync the central version file"
VERSIONS_FRAGMENTS_SUBJECT = "chore(versions): move the pre-commit hook revs to the central version file"
VERSIONS_PR_TITLE = "chore(versions): bring versions and lock files to the central version file"
VERSIONS_BRANCH_PREFIX = "versions/"
VERSIONS_LOCK_TIMEOUT = 1800
LOCK_FILE_NAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "packages.lock.json",
        "Gemfile.lock",
        "go.sum",
        "Cargo.lock",
        "gradle.lockfile",
        "gradle-wrapper.properties",
    },
)


@dataclasses.dataclass(frozen=True)
class VersionsSync:
    """Everything one versions-sync run writes from: the config, the central file and its text."""

    config: VersionsConfig
    spec: VersionsSpec
    central: str
    families: Callable[[Path, RepoVersions, VersionsSpec], list[FileChange]]
    trailer: str | None

    def tier2(self, tree: Path, repo: RepoVersions) -> list[FileChange]:
        """Plan what a repository takes on its primary branch: part A, and part B too in a tier 2 repository.

        Returns:
            The changes.

        """
        part_a = plan_part_a(tree, self.central, self.config.copy_path, self.spec)
        return part_a if repo.tier == VERSIONS_PRODUCT else [*part_a, *self.tier1(tree, repo)]

    def tier1(self, tree: Path, repo: RepoVersions) -> list[FileChange]:
        """Plan part B: the manifests, version files, workflows and Taskfiles.

        Returns:
            The changes.

        Raises:
            PolyrepoError: when a repository file cannot be parsed or a release cannot be read.

        """
        try:
            return plan_part_b(tree, repo, self.spec, self.families)
        except VersionsSyncError as exc:
            msg = f"{repo.name}: {exc}"
            raise PolyrepoError(msg) from exc

    def locks(self, tree: Path, repo: RepoVersions) -> list[tuple[str, list[str]]]:
        """Name the commands that regenerate the repository's lock files, in order.

        Returns:
            (repository-relative folder, argv) pairs.

        """
        return [*python_node_locks(tree, repo), *family_locks(repo, self.spec)]


def _versions_sync(cfg: Config, trailer: str | None) -> VersionsSync:
    """Read the config and the central file for a versions-sync run.

    Returns:
        The run's inputs.

    """
    vc = _versions_config(cfg)
    spec = vc.load()
    fleet = {r.name: r.path for r in _local_repos(cfg)}
    return VersionsSync(vc, spec, vc.spec_file.read_text(encoding="utf-8"), plan_families(fleet), trailer)


def _run_locks(tree: Path, commands: Sequence[tuple[str, list[str]]]) -> str | None:
    """Run the lock commands in the tree, stopping at the first that fails.

    Returns:
        None when all succeeded, else the failing command and its last output line.

    """
    for folder, argv in commands:
        cp = run(argv, cwd=tree / folder, timeout=VERSIONS_LOCK_TIMEOUT)
        if cp.returncode != 0:
            return f"{' '.join(argv)} in {folder} failed: {_last_line(cp)}"
    return None


def _changed_locks(tree: Path) -> list[str]:
    """List the lock files the lock commands changed or created in the tree.

    Returns:
        Their repository-relative paths.

    """
    lines = (git_out(tree, "status", "--porcelain=v1", "--untracked-files=all") or "").splitlines()
    paths = [line[3:].split(" -> ")[-1] for line in lines]
    return [p for p in paths if p.rsplit("/", 1)[-1] in LOCK_FILE_NAMES]


def _write_versions(
    tree: Path,
    changes: list[FileChange],
    locks: Sequence[tuple[str, list[str]]],
    message: str,
    git_config: Sequence[str],
) -> dict[str, object] | None:
    """Write the planned files, regenerate the lock files and commit them all on the tree's branch.

    Returns:
        None when committed, else the failed status and its detail (the planned files put back).

    """
    apply_changes(tree, changes)
    failure = _run_locks(tree, locks)
    paths = sorted({*_committable(tree, changes), *_changed_locks(tree)})
    if failure is None and paths:
        try:
            _commit_paths(tree, paths, message, force=True, git_config=git_config)
        except GitFailedError as exc:
            failure = str(exc)
    if failure is None:
        return None
    git(tree, "reset", "-q", "--", *paths)
    git(tree, "checkout", "-q", "--", *[p for p in paths if git_out(tree, "ls-files", "--", p)])
    restore_changes(tree, changes)
    return {"status": "failed", "detail": failure}


def _versions_sync_one(
    cfg: Config,
    r: LocalRepo,
    tier: str,
    sync: VersionsSync,
    run_mode: RunMode,
) -> dict[str, object]:
    """Land part A (and, in a tier 2 repository, part B) on the branches the primary tree calls for.

    Returns:
        {repo, state, ...} as `_land_sync` reports it.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        try:
            repo = scan_versions(r.name, tree, tier)
            changes = sync.tier2(tree, repo)
        except (FleetScanError, PolyrepoError) as exc:
            return {"state": "invalid", "status": "skipped", "detail": str(exc)}
        paths = [c.path for c in changes]
        res: dict[str, object] = {"state": "out-of-date" if changes else "current", "paths": paths}
        if not write or not changes:
            return res
        if git_out(tree, "status", "--porcelain", "--", *paths):
            return {**res, "status": "skipped", "detail": "a planned path has uncommitted changes"}
        locks = sync.locks(tree, repo) if tier != VERSIONS_PRODUCT else []
        message = _with_trailer(VERSIONS_SYNC_SUBJECT, sync.trailer)
        failure = _write_versions(tree, changes, locks, message, hooks_config(git, r.path, tree))
        return {**res, **failure} if failure else res

    return _land_sync(cfg, r, run_mode, tree_fn)


def _versions_pr(cfg: Config, r: LocalRepo, sync: VersionsSync, pr: tuple[Path, str | None]) -> dict[str, object]:
    """Open a product repository's part B as one pull request on `versions/<date>`, from its integration branch.

    A repository with nothing to change gets no branch; one that already has today's branch is skipped.

    Returns:
        {status, ...}: `current`, `skipped`, `failed`, `commit-failed`, `pr-failed` or `pr-opened` with `pr_url`.

    """
    base = cfg.integration_branch or cfg.default_branch
    branch = f"{VERSIONS_BRANCH_PREFIX}{dt.date.today().isoformat()}"
    if git(r.path, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").returncode == 0:
        return {"status": "skipped", "detail": f"the branch {branch} already exists"}
    worktree = r.path / ".worktrees" / branch.replace("/", "-")
    _exclude_worktrees(r.path)
    for argv in (
        ["fetch", "origin", base],
        ["worktree", "add", "--no-track", "-b", branch, str(worktree), f"origin/{base}"],
    ):
        cp = git(r.path, *argv, timeout=FETCH_TIMEOUT if argv[0] == "fetch" else GIT_TIMEOUT)
        if cp.returncode != 0:
            return {"status": "failed", "detail": f"git {argv[0]} failed: {_last_line(cp)}"}
    row: dict[str, object] = {"branch": branch, "worktree": str(worktree)}
    try:
        repo = scan_versions(r.name, worktree, VERSIONS_PRODUCT)
        changes = sync.tier1(worktree, repo)
    except (FleetScanError, PolyrepoError) as exc:
        changes, row["detail"] = [], str(exc)
    if not changes:
        git(r.path, "worktree", "remove", "--force", str(worktree))
        git(r.path, "branch", "-D", branch)
        return {**row, "status": "failed" if row.get("detail") else "current"}
    failure = _write_versions(
        worktree,
        changes,
        sync.locks(worktree, repo),
        _with_trailer(VERSIONS_PR_TITLE, sync.trailer),
        (),
    )
    if failure is not None:
        return {**row, **failure}
    body = "Brings the manifests, language version files, workflows and lock files to `.skillspoke/versions.yaml`."
    _open_pr(worktree, (VERSIONS_PR_TITLE, body), pr, row)
    return row


def _sync_fragments(sync: VersionsSync, cfg: Config) -> dict[str, object]:
    """Move the control repository's pre-commit fragments to the central hook revs, so checks-sync agrees.

    Returns:
        The commit's landing status, or `clean`.

    """
    checks = _checks_sync(cfg)
    if checks is None:
        return {"status": "clean"}
    spec = checks.spec
    fragments = [spec.common_pre_commit, *(t.pre_commit for t in spec.technologies.values() if t.pre_commit)]
    revs = hook_revs(sync.spec)
    changed = [f for f in fragments if (text := f.read_text(encoding="utf-8")) != update_revs(text, revs)]
    for fragment in changed:
        fragment.write_text(update_revs(fragment.read_text(encoding="utf-8"), revs), encoding="utf-8")
    statuses = [_commit_control_file(f, VERSIONS_FRAGMENTS_SUBJECT, []) for f in changed]
    return next((s for s in statuses if s["status"] == "failed"), {"status": "pushed" if changed else "clean"})


def _versions_findings(sync: VersionsSync, repos: Sequence[RepoVersions]) -> list[VersionsFinding]:
    """Collect the doctor's findings: runtime literals outside shared-cdk-lib, a trailing family, a stale file.

    Returns:
        The findings; `notice` findings are not errors.

    """
    literals = [f for repo in repos for f in runtime_literals(repo.path, repo)]
    return [*central_findings(sync.spec), *literals]


def _versions_sync_repo(
    cfg: Config,
    sync: VersionsSync,
    target: tuple[LocalRepo, RepoVersions],
    run_mode: RunMode,
    pr: tuple[Path, str | None] | None,
) -> dict[str, object]:
    """Sync one repository: part A on its primary branch, then a product repository's part B pull request.

    In --check and --dry-run a product repository's part B is planned on its primary tree.

    Returns:
        The repository's row.

    """
    r, repo = target
    row = _versions_sync_one(cfg, r, repo.tier, sync, run_mode)
    if repo.tier != VERSIONS_PRODUCT:
        return row
    if pr is None:
        try:
            pending = [c.path for c in sync.tier1(repo.path, repo)]
        except PolyrepoError as exc:
            return {**row, "tier1": {"status": "failed", "detail": str(exc)}}
        return {**row, "tier1": {"status": "out-of-date" if pending else "current", "paths": pending}}
    return {**row, "tier1": _versions_pr(cfg, r, sync, pr)}


def _versions_row_done(row: Mapping[str, object], *, write: bool) -> bool:
    tier1 = row.get("tier1")
    tier1_ok = not isinstance(tier1, dict) or tier1.get("status") in {"current", "pr-opened", "skipped"}
    return landed(row, write=write) and tier1_ok


def _versions_row_lines(row: Mapping[str, object]) -> list[str]:
    head = f"  {row['repo']}: {row['state']}  {row.get('status', '')}  {row.get('commit', '')}  {row.get('detail', '')}"
    tier1 = row.get("tier1")
    if not isinstance(tier1, dict) or tier1.get("status") == "current":
        return [head.rstrip()]
    detail = tier1.get("pr_url") or tier1.get("detail") or ", ".join(_strs(tier1.get("paths") or [], "paths"))
    return [head.rstrip(), f"      tier 1: {tier1.get('status')}  {detail}".rstrip()]


def _create_versions(cfg: Config, name: str, res: dict[str, object]) -> None:
    """Run versions-sync on a repository `create` just made, recording its row or its failure in res."""
    if not cfg.raw.get("versions_sync"):
        return
    try:
        sync = _versions_sync(cfg, None)
        repos = _versions_repos(cfg, sync.config, [name])
        local = {r.name: r for r in _local_repos(cfg, [name])}
        rows = [_versions_sync_repo(cfg, sync, (local[r.name], r), "write", (_pr_command(), None)) for r in repos]
    except PolyrepoError as exc:
        res["versions_error"] = str(exc)
        return
    res["versions"] = rows
    bad = [row for row in rows if not _versions_row_done(row, write=True)]
    if bad:
        res["versions_error"] = "; ".join(_versions_row_lines(row)[0].strip() for row in bad)


def cmd_versions_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Write the central version file's rules into every repository.

    Part A (the copy of the central file and the pre-commit revs) lands on the primary branch as
    checks-sync lands its files; a tier 2 repository takes part B there too. A product repository
    takes part B as one pull request opened with `$ATW_PR_COMMAND`. With --check it also reports
    the doctor's findings: Lambda runtime literals outside shared-cdk-lib, a family whose
    selected runtime trails the generally available one (a notice), and a stale central file.

    Returns:
        0 when every repository is current (or was brought current) and no finding is an error, else 1.

    """
    sync = _versions_sync(cfg, args.trailer)
    run_mode = _run_mode(args)
    write = run_mode == "write"
    fragments = _sync_fragments(sync, cfg) if write else {"status": "not-run"}
    pr = (_pr_command(), args.pr_footer) if write else None
    repos = _versions_repos(cfg, sync.config, args.repo)
    local = {r.name: r for r in _local_repos(cfg, args.repo)}
    targets = [(local[repo.name], repo) for repo in repos]
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        rows = list(ex.map(lambda target: _versions_sync_repo(cfg, sync, target, run_mode, pr), targets))
    findings = [] if write else _versions_findings(sync, repos)
    errors = [f for f in findings if f.kind != "notice"]
    bad = [row for row in rows if not _versions_row_done(row, write=write)]
    data = {
        "repos": rows,
        "fragments": fragments,
        "not_current": len(bad),
        "findings": [dataclasses.asdict(f) for f in findings],
    }

    def text() -> str:
        lines = [f"{len(rows)} repos, {len(bad)} not current; pre-commit fragments: {fragments['status']}"]
        lines += [line for row in rows if row in bad or row.get("tier1") for line in _versions_row_lines(row)]
        lines += [f"  {f.kind}: {f.subject}: {f.detail}" for f in findings]
        return "\n".join(lines)

    emit(args, data, text)
    return 1 if bad or errors or fragments["status"] == "failed" else 0


def cmd_versions_update(args: argparse.Namespace, cfg: Config) -> int:
    """Run versions-resolve, then versions-sync.

    Returns:
        1 when either fails, else 0.

    """
    resolved = cmd_versions_resolve(argparse.Namespace(**{**vars(args), "dry_run": False}), cfg)
    if resolved != 0:
        return resolved
    sync_args = {**vars(args), "check": False, "dry_run": False, "repo": None, "space": None}
    return cmd_versions_sync(argparse.Namespace(**sync_args), cfg)


def cmd_versions_tools(args: argparse.Namespace, cfg: Config) -> int:
    """Bring this machine's tools and language toolchains to the central version file.

    Each row with an `install` command is checked with its `version_command` and installed when it
    differs; a row of a Lambda runtime family no fleet repository builds is skipped. With --check
    nothing is installed.

    Returns:
        0 when every needed tool is current (or was installed), else 1.

    """
    vc = _versions_config(cfg)
    spec = vc.load()
    families = {family for repo in _versions_repos(cfg, vc) for family in repo.families}
    states = tool_states(spec, families, write=not args.check)
    bad = [s for s in states if s.action in {"failed", "out-of-date", "unresolved"}]

    def text() -> str:
        rows = [
            f"  {s.name}: {s.action}  installed {s.installed or '-'}  wanted {s.wanted}  {s.detail}" for s in states
        ]
        return "\n".join([f"{len(states)} tools, {len(bad)} not current", *(r.rstrip() for r in rows)])

    emit(args, {"tools": [dataclasses.asdict(s) for s in states], "not_current": len(bad)}, text)
    return 1 if bad else 0


def cmd_versions_list(args: argparse.Namespace, cfg: Config) -> int:
    """Print the central file's Lambda families and entries as tables.

    Returns:
        0.

    """
    spec = _versions_config(cfg).load()
    families = [
        {"family": str(c.family), "ga": c.ga, "selected": c.selected} for c in spec.constraints if c.family is not None
    ]
    entries = [
        {
            "name": e.name,
            "ecosystem": e.ecosystem,
            "kind": str(e.kind),
            "rule": e.rule or e.constraint or "",
            "latest": e.latest or "",
            "selected": e.selected or "",
            "origin": e.origin,
        }
        for e in spec.entries
    ]

    def table(rows: Sequence[Mapping[str, object]]) -> list[str]:
        keys = list(rows[0]) if rows else []
        widths = {k: max(len(k), *(len(str(row[k])) for row in rows)) for k in keys}
        lines = ["  ".join(k.ljust(widths[k]) for k in keys).rstrip()]
        return [*lines, *("  ".join(str(row[k]).ljust(widths[k]) for k in keys).rstrip() for row in rows)]

    emit(
        args,
        {"resolved_at": spec.resolved_at, "families": families, "entries": entries},
        lambda: "\n".join([f"resolved at {spec.resolved_at}", *table(families), "", *table(entries)]),
    )
    return 0


# GitHub API ----------------------------------------------------------------------------------

GH_API_TIMEOUT = 60


def _gh_json(*args: str) -> object:
    """Run `gh api` and parse its JSON; a gh failure propagates as the GitFailedError that `must` raises.

    Returns:
        The parsed output.

    """
    cp = run(["gh", "api", *args], timeout=GH_API_TIMEOUT)
    must(cp)
    return json.loads(cp.stdout or "null")


def _tier_of(entry: Mapping[str, object] | None) -> str | None:
    """Read a manifest entry's tier.

    Returns:
        The tier, or None when there is no entry or it records none.

    """
    tier = entry.get("tier") if entry is not None else None
    return str(tier) if tier is not None else None


# GitNexus ---------------------------------------------------------------------------------
# Every repo has GitNexus: `.gitnexusrc`, the `.gitnexus` ignore rule, the six skills in
# `.claude/skills/gitnexus/` and the GITNEXUS block in AGENTS.md (an agents-sync block), which are
# committed; and, local to the machine, the re-index git hook in its `.git/config` and a member
# entry in the GitNexus group, at the group path equal to its clone's path under the root. The
# sources are files of the control repo named by the config's `gitnexus` section. Re-indexing is
# `gitnexus-reindex.sh` (the one pinned GitNexus version), queued in the background by the fleet
# script, which the git hook and the session-start check run.

GITNEXUS_RC = ".gitnexusrc"
GITNEXUS_SKILLS = ".claude/skills/gitnexus"
GITNEXUS_IGNORE = ".gitnexus"
GITNEXUS_INDEX_TIMEOUT = 3600
GITNEXUS_FILE_KEYS = ("rc_file", "reindex_script", "pinned_script", "fleet_script", "git_hook_file", "group_file")
GITNEXUS_SYNC_SUBJECT = "chore(gitnexus): install the pinned GitNexus configuration and skills"


@dataclasses.dataclass(frozen=True)
class GitNexusSources:
    """The control repo files every repo's GitNexus setup is copied from or run through."""

    rc: Path
    skills: Path
    reindex: Path
    pinned: Path
    fleet: Path
    hook: GitHookSpec
    group: str


def _gitnexus_sources(cfg: Config) -> GitNexusSources:
    """Resolve the config's `gitnexus` section to the source files.

    Returns:
        The sources.

    Raises:
        PolyrepoError: when a key is missing, its file or folder does not exist, or a file is malformed.

    """
    gc = _map(cfg.raw.get("gitnexus") or {}, "config gitnexus")
    found: dict[str, Path] = {}
    for key in ("skills_dir", *GITNEXUS_FILE_KEYS):
        v = gc.get(key)
        if not isinstance(v, str) or not v:
            msg = f"config gitnexus.{key} is missing"
            raise PolyrepoError(msg)
        f = (cfg.file.parent / v).resolve()
        if not (f.is_dir() if key == "skills_dir" else f.is_file()):
            msg = f"config gitnexus.{key}: {f} not found"
            raise PolyrepoError(msg)
        found[key] = f
    try:
        hook, group = load_git_hook(found["git_hook_file"]), read_group_name(found["group_file"])
    except GitNexusSetupError as exc:
        raise PolyrepoError(str(exc)) from exc
    return GitNexusSources(
        found["rc_file"],
        found["skills_dir"],
        found["reindex_script"],
        found["pinned_script"],
        found["fleet_script"],
        hook,
        group,
    )


def _gitnexus_plan(src: GitNexusSources, repo: Path) -> dict[str, bytes]:
    """Return the files a repo needs written for its GitNexus setup, path to new content.

    Returns:
        Repo-relative path to content; empty when the repo is complete.

    """
    plan: dict[str, bytes] = {}
    rc = repo / GITNEXUS_RC
    if not rc.is_file():
        plan[GITNEXUS_RC] = src.rc.read_bytes()
    gi = repo / ".gitignore"
    cur = gi.read_text(encoding="utf-8") if gi.is_file() else ""
    if not any(ln.strip().rstrip("/").lstrip("/") == GITNEXUS_IGNORE for ln in cur.splitlines()):
        plan[".gitignore"] = (
            (cur.rstrip("\n") + f"\n\n# GitNexus index data\n{GITNEXUS_IGNORE}/\n").lstrip("\n").encode()
        )
    for f in sorted(src.skills.rglob("*")):
        if not f.is_file() or f.name == ".DS_Store":
            continue
        rel = f"{GITNEXUS_SKILLS}/{f.relative_to(src.skills).as_posix()}"
        dest = repo / rel
        if not dest.is_file() or dest.read_bytes() != f.read_bytes():
            plan[rel] = f.read_bytes()
    return plan


def gitnexus_install(cfg: Config, repo: Path) -> list[str]:
    """Write a repo's missing or outdated GitNexus files (no commit).

    Returns:
        The repo-relative paths written.

    """
    plan = _gitnexus_plan(_gitnexus_sources(cfg), repo)
    for rel, data in plan.items():
        dest = repo / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return sorted(plan)


def gitnexus_index(cfg: Config, repo: Path) -> str | None:
    """Index one repo with the pinned GitNexus, through the control repo's reindex script.

    Returns:
        None on success, else the failure text.

    """
    cp = run([str(_gitnexus_sources(cfg).reindex), str(repo)], timeout=GITNEXUS_INDEX_TIMEOUT)
    return None if cp.returncode == 0 else f"gitnexus-reindex.sh exited {cp.returncode}: {_last_line(cp)}"


def repo_group_path(cfg: Config, repo: Path) -> str:
    """Return a repository's GitNexus group path.

    A clone under the repository root has its path under the root; a clone the config places
    outside the root (`placement.outside_root`) has its app space and its name, `<space>/<name>`.

    Returns:
        The group path.

    """
    resolved = repo.resolve()
    if resolved.is_relative_to(cfg.root):
        return group_path(cfg.root, resolved)
    return f"{cfg.expected_space(resolved.name)}/{resolved.name}"


def gitnexus_register(cfg: Config, repo: Path, name: str) -> list[str]:
    """Register a repo's machine-local GitNexus setup: the re-index git hook and its group member entry.

    Used by create and clone; gitnexus-sync brings every repo current the same way.

    Returns:
        What failed; empty on success.

    """
    src = _gitnexus_sources(cfg)
    failures: list[str] = []
    try:
        if not hook_current(repo, src.hook) and (err := install_hook(repo, src.hook)) is not None:
            failures.append(err)
        plan = plan_group(group_members(src.pinned, src.group), {repo_group_path(cfg, repo): name}, prune=False)
        failures.extend(apply_group(src.pinned, src.group, plan) if not plan.current else [])
    except GitNexusSetupError as exc:
        failures.append(str(exc))
    return failures


def gitnexus_unregister(cfg: Config, names: set[str], dry_run: bool) -> tuple[list[str], list[str]]:
    """Remove a retired repo's members from the GitNexus group, rebuild its contracts and delete its index.

    A member is the repo's when its registry name or the last segment of its group path is one
    of `names` (the repo's name before and after its deprecation rename), compared without case:
    a deprecated name does not keep the case of the name it was made from.

    Returns:
        The group paths removed (or, on a dry run, to remove), and what failed.

    """
    try:
        src = _gitnexus_sources(cfg)
        current = group_members(src.pinned, src.group)
    except (GitNexusSetupError, PolyrepoError) as exc:
        return [], [str(exc)]
    folded = {n.lower() for n in names}
    gone = sorted(
        p for p, n in (current or {}).items() if n.lower() in folded or p.rsplit("/", 1)[-1].lower() in folded
    )
    if not gone or dry_run:
        return gone, []
    failures = apply_group(src.pinned, src.group, GroupPlan(exists=True, add={}, remove=gone))
    if not failures and (err := sync_group(src.pinned, src.group)) is not None:
        failures.append(err)
    for registry_name in sorted({current[p] for p in gone} if current else set()):
        if (err := remove_index(src.pinned, registry_name)) is not None:
            failures.append(err)
    return gone, failures


def _unregister_steps(
    cfg: Config,
    names: set[str],
    dry_run: bool,
    res: dict[str, object],
) -> tuple[bool, list[str]]:
    """Take a deprecated or archived repo out of the GitNexus group, recording it in res["gitnexus_group"].

    Returns:
        False when a removal failed, and the step lines.

    """
    gone, failures = gitnexus_unregister(cfg, names, dry_run)
    error = "; ".join(failures)
    status = "failed" if failures else "planned" if dry_run else "done"
    res["gitnexus_group"] = {"remove": gone, "status": status, "error": error or None}
    if failures:
        return False, [f"GitNexus group member NOT removed: {error}"]
    verb = "remove" if dry_run else "removed"
    return True, [f"{verb} GitNexus group member {p}" for p in gone]


def gitnexus_repoint(cfg: Config, old: str, new: str, path: Path) -> list[str]:
    """Move a renamed repo's GitNexus setup to its new name and path, and queue its re-index.

    The member and the index registered under the old name are removed, the git hook (which moved
    with the clone's `.git/config`) is checked and the member is added at the new group path; the
    re-index builds the index afresh at the new path.

    Returns:
        The step lines; a failure is a line starting "GitNexus NOT".

    """
    gone, failures = gitnexus_unregister(cfg, {old}, dry_run=False)
    failures.extend(gitnexus_register(cfg, path, new))
    if not failures and (err := gitnexus_queue(cfg, [path])) is not None:
        failures.append(err)
    if failures:
        return [f"GitNexus NOT moved to {new}: {'; '.join(failures)}"]
    added = repo_group_path(cfg, path)
    return [*(f"removed GitNexus group member {p} and its index" for p in gone),
            f"added GitNexus group member {added}, re-index queued"]  # fmt: skip


def gitnexus_queue(cfg: Config, repos: list[Path]) -> str | None:
    """Queue repos for a background re-index through the control repo's fleet script.

    Returns:
        None on success, else what failed.

    """
    return enqueue_reindex(_gitnexus_sources(cfg).fleet, repos)


def _gitnexus_hook_one(src: GitNexusSources, r: LocalRepo, write: bool) -> dict[str, object]:
    """Bring one repo's re-index git hook current; it lives in `.git/config`, so nothing is committed.

    Returns:
        {hook} plus a hook_detail when installing it failed.

    """
    try:
        if hook_current(r.path, src.hook):
            return {"hook": "current"}
        if not write:
            return {"hook": "missing"}
        err = install_hook(r.path, src.hook)
    except GitNexusSetupError as exc:
        err = str(exc)
    return {"hook": "installed"} if err is None else {"hook": "failed", "hook_detail": err}


def _gitnexus_sync_one(cfg: Config, src: GitNexusSources, r: LocalRepo, run_mode: RunMode) -> dict[str, object]:
    """Bring one repo's GitNexus files and git hook current, committing and pushing the files when writing.

    The files are landed on main, and on the integration branch too when the primary tree is on it
    (`_land_sync`); the re-index git hook lives in the primary tree's `.git/config`, so it is never
    committed.

    Returns:
        {repo, state, files, hook} plus, when it wrote, the status and any detail.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        plan = _gitnexus_plan(src, tree)
        res: dict[str, object] = {"state": "outdated" if plan else "current", "files": sorted(plan)}
        if not plan or not write:
            return res
        if git_out(tree, "status", "--porcelain", "--", *plan):
            return {**res, "status": "skipped", "detail": "files to write have uncommitted changes"}
        for rel, data in plan.items():
            dest = tree / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        try:
            _commit_paths(tree, sorted(plan), GITNEXUS_SYNC_SUBJECT, git_config=hooks_config(git, r.path, tree))
        except GitFailedError as exc:
            _undo_written(tree, sorted(plan))
            return {**res, "status": "failed", "detail": str(exc)}
        return res

    res = _land_sync(cfg, r, run_mode, tree_fn)
    hook = _gitnexus_hook_one(src, r, run_mode == "write")
    stale_hook = hook["hook"] in {"missing", "failed"}
    return {**res, **hook, **({"state": "outdated"} if stale_hook and res["state"] == "current" else {})}


def _gitnexus_group_sync(
    cfg: Config,
    src: GitNexusSources,
    repos: list[LocalRepo],
    write: bool,
    prune: bool,
) -> dict[str, object]:
    """Bring the GitNexus group's members to the repos, and rebuild its contracts after a change.

    Returns:
        {name, state, add, remove} plus, when it wrote, the status and any detail.

    """
    wanted = {repo_group_path(cfg, r.path): r.name for r in repos}
    try:
        plan: GroupPlan = plan_group(group_members(src.pinned, src.group), wanted, prune)
    except GitNexusSetupError as exc:
        return {"name": src.group, "state": "invalid", "add": [], "remove": [], "status": "failed", "detail": str(exc)}
    res: dict[str, object] = {
        "name": src.group,
        "state": "current" if plan.current else ("missing" if not plan.exists else "outdated"),
        "add": sorted(plan.add),
        "remove": plan.remove,
    }
    if plan.current or not write:
        return res
    failures = apply_group(src.pinned, src.group, plan)
    if not failures and (err := sync_group(src.pinned, src.group)) is not None:
        failures.append(err)
    if failures:
        return {**res, "status": "failed", "detail": "; ".join(failures)}
    return {**res, "status": "updated"}


def cmd_gitnexus_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Give every repo its GitNexus configuration, skills, re-index git hook and group membership.

    The files are committed and pushed in each repo; the git hook and the group are local to the
    machine. The group is pruned of members that are no repo only when every repo is considered
    (no --repo and no --space). With write, every repo whose index is not current is queued for a
    background re-index.

    Returns:
        0 when every repo and the group are current (or were brought current), else 1.

    """
    src = _gitnexus_sources(cfg)
    repos = [r for r in _local_repos(cfg, args.repo, args.space) if not cfg.is_deprecated_name(r.name)]
    run_mode = _run_mode(args)
    write = run_mode == "write"
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        results = list(ex.map(lambda r: _gitnexus_sync_one(cfg, src, r, run_mode), repos))
    group = _gitnexus_group_sync(cfg, src, repos, write, prune=not args.repo and not args.space)
    queued = gitnexus_queue(cfg, [r.path for r in repos]) if write else None
    bad = [x for x in results if not landed(x, write=write) or x.get("hook") in {"failed", "missing"}]
    group_bad = group["state"] != "current" and not (write and group.get("status") == "updated")

    def text() -> str:
        lines = [f"{len(results)} repos, {len([x for x in results if x['state'] != 'current'])} not current"]
        for x in results:
            if x["state"] == "current":
                continue
            what = str(x.get("status", x.get("action", "would update"))) if x.get("files") else ""
            hook = f"git hook {x['hook']}" if x["hook"] != "current" else ""
            detail = f"{x.get('detail', '')} {x.get('hook_detail', '')}".strip()
            lines.append(f"  {x['repo']}: {' '.join(s for s in (what, hook, detail) if s)}")
        added, removed = _strs(group["add"], "add"), _strs(group["remove"], "remove")
        lines.append(
            f"group {group['name']}: {group['state']} {group.get('status', '')} "
            f"(add {len(added)}, remove {len(removed)}) {group.get('detail', '')}".rstrip(),
        )
        if queued:
            lines.append(f"queueing the re-index failed: {queued}")
        return "\n".join(lines)

    emit(args, {"repos": results, "group": group, "queue_error": queued, "not_current": len(bad)}, text)
    return 1 if bad or group_bad or queued else 0


# tooling-sync ---------------------------------------------------------------------------------
# The config's `tooling_sync.files` names the tooling the control repo holds the master copy of and
# copies into every repo (tooling_sync.py plans it), so each repo is self-contained: it runs its own
# GitNexus scripts, its own project skills and, for a library, its own release script, and nothing in
# it points back to the control repo. Everything copied is tier 2 tooling, committed on main (and on
# the integration branch when the primary tree is on it, `_land_sync`).

TOOLING_SYNC_SUBJECT = "chore(tooling): sync the repository's own copies of the shared tooling"
SYNC_SUBJECTS = (
    AGENTS_SYNC_SUBJECT,
    HOOKS_SYNC_SUBJECT,
    CHECKS_SYNC_SUBJECT,
    CHECKS_HOOK_SUBJECT,
    TOOLING_SYNC_SUBJECT,
    GITNEXUS_SYNC_SUBJECT,
    BEADS_REMOTE_SUBJECT,
    VERSIONS_SYNC_SUBJECT,
)
"""The subjects of the commits the syncs and a rename's beads config make.

An integration branch ahead of origin only by these is pushed.
"""


def _tooling_spec(cfg: Config) -> ToolingSpec | None:
    """Read the config's `tooling_sync` section.

    Returns:
        The spec, or None when the config has none.

    Raises:
        PolyrepoError: when the section is malformed.

    """
    try:
        return load_tooling_spec(cfg.raw.get("tooling_sync"), cfg.file.parent)
    except ToolingSyncError as exc:
        raise PolyrepoError(str(exc)) from exc


def _tooling_plan(cfg: Config, spec: ToolingSpec, repo: Path, name: str) -> dict[str, Copy]:
    """Plan one repo's tooling copies, asking the naming command for its type only when an entry needs it.

    Returns:
        Repository-relative path to the copy it should hold.

    """
    repo_type = cfg.repository_type(name) if spec.typed else None
    return plan_tooling(spec, repo, name, repo_type)


def _undo_written(repo: Path, paths: list[str]) -> None:
    """Put back the files a failed commit would have changed: tracked ones from HEAD, new ones removed."""
    if not paths:
        return
    git(repo, "reset", "-q", "--", *paths)
    tracked = set((git_out(repo, "ls-files", "-z", "--", *paths) or "").split("\0")) - {""}
    if tracked:
        git(repo, "checkout", "-q", "--", *sorted(tracked))
    for rel in set(paths) - tracked:
        (repo / rel).unlink(missing_ok=True)


def write_tooling(cfg: Config, dest: Path, name: str, space: str) -> list[str]:
    """Write a new repo's tooling copies, committing nothing (used by create).

    Returns:
        The repository-relative paths written.

    """
    spec = _tooling_spec(cfg)
    if spec is None or not spec.applies_to(name, space):
        return []
    return apply_tooling(dest, _tooling_plan(cfg, spec, dest, name))


def _tooling_sync_one(
    cfg: Config,
    spec: ToolingSpec,
    r: LocalRepo,
    run_mode: RunMode,
    trailer: str | None,
) -> dict[str, object]:
    """Bring one repo's tooling copies current, committed on main and pushed.

    The copies are landed on main, and on the integration branch too when the primary tree is on it
    (`_land_sync`). A tree whose files to write have uncommitted changes is skipped.

    Returns:
        {repo, state, files} plus, when it wrote, the status, commit and any detail.

    """

    def tree_fn(tree: Path, _branch: str, write: bool) -> dict[str, object]:
        copies = _tooling_plan(cfg, spec, tree, r.name)
        res: dict[str, object] = {"state": "outdated" if copies else "current", "files": sorted(copies)}
        if not copies or not write:
            return res
        if git_out(tree, "status", "--porcelain", "--", *copies):
            return {**res, "status": "skipped", "detail": "files to write have uncommitted changes"}
        paths = apply_tooling(tree, copies)
        return {**res, **_commit_tooling(tree, paths, trailer, hooks_config(git, r.path, tree))}

    return _land_sync(cfg, r, run_mode, tree_fn)


def _commit_tooling(tree: Path, paths: list[str], trailer: str | None, git_config: Sequence[str]) -> dict[str, object]:
    """Commit the written tooling copies on the tree's branch, putting them back on failure.

    Returns:
        Nothing when it committed, else the failed status and its detail.

    """
    try:
        _commit_paths(tree, paths, _with_trailer(TOOLING_SYNC_SUBJECT, trailer), git_config=git_config)
    except GitFailedError as exc:
        _undo_written(tree, paths)
        return {"status": "failed", "detail": str(exc)}
    return {}


def cmd_tooling_sync(args: argparse.Namespace, cfg: Config) -> int:
    """Copy the control repo's shared tooling into every repo, committing and pushing each repo.

    Returns:
        0 when every repo is current (or was brought current and pushed), else 1.

    Raises:
        PolyrepoError: when the config has no `tooling_sync` section.

    """
    spec = _tooling_spec(cfg)
    if spec is None:
        msg = "the polyrepo config has no tooling_sync section"
        raise PolyrepoError(msg)
    repos = [
        r
        for r in _local_repos(cfg, args.repo, args.space)
        if not cfg.is_deprecated_name(r.name) and spec.applies_to(r.name, r.space)
    ]
    run_mode = _run_mode(args)
    write = run_mode == "write"
    with concurrent.futures.ThreadPoolExecutor(max_workers=APPLY_WORKERS if write else WORKERS) as ex:
        results = list(ex.map(lambda r: _tooling_sync_one(cfg, spec, r, run_mode, args.trailer), repos))
    bad = [x for x in results if not landed(x, write=write)]

    def text() -> str:
        rows = [
            f"  {x['repo']}: {x.get('status', x.get('action', 'would update'))}  {x.get('commit', '')}  "
            f"{', '.join(_strs(x['files'], 'files'))}  {x.get('detail', '')}".rstrip()
            for x in results
            if x["state"] != "current"
        ]
        return "\n".join([f"{len(results)} repos, {len(rows)} not current", *rows])

    emit(args, {"repos": results, "not_current": len(bad)}, text)
    return 1 if bad else 0


# control-pointers -----------------------------------------------------------------------------
# Every repo is self-contained: the control repo may reach out to it, never the reverse.
# control_pointers.py finds each tracked line of a repo that names the control repo's variables,
# writes its path, or climbs to it (the config's `control_pointers`); the records the config's
# `rename.sweep_exclude` lists are not searched.


def _control_pointer_rows(cfg: Config, r: LocalRepo, control: Path) -> list[dict[str, object]]:
    """Scan one repo for pointers back to the control repo.

    Returns:
        One finding row per pointer, or one `scan-failed` row.

    """
    spec = _map(cfg.raw.get("control_pointers") or {}, "config control_pointers")
    variables = _strs(spec.get("variables") or [], "control_pointers variables")
    exclude = _strs(_map(cfg.raw.get("rename") or {}, "config rename").get("sweep_exclude") or [], "sweep_exclude")
    pats = control_pointer_patterns(control, variables, control_pointer_environment())
    try:
        hits: list[Pointer] = control_pointer_scan(r.path, control, pats, variables, exclude)
    except ControlPointerError as exc:
        return [{"repo": r.name, "kind": "scan-failed", "detail": str(exc), "status": "open"}]
    return [
        {
            "repo": r.name,
            "kind": "control-pointer",
            "path": h.path,
            "line": h.line,
            "detail": f"{h.path}:{h.line} points back to the control repo: {h.text[:160]}",
            "status": "open",
        }
        for h in hits
    ]


def cmd_control_pointers(args: argparse.Namespace, cfg: Config) -> int:
    """Report every tracked line of a repo that points back to the control repo.

    Returns:
        0 when no repo points back, else 1.

    """
    control = cfg.file.parent.parent.resolve()
    repos = [
        r
        for r in _local_repos(cfg, args.repo, args.space)
        if not cfg.is_deprecated_name(r.name) and r.path.resolve() != control
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        rows = [row for found in ex.map(lambda r: _control_pointer_rows(cfg, r, control), repos) for row in found]
    by_repo: dict[str, int] = {}
    for row in rows:
        by_repo[str(row["repo"])] = by_repo.get(str(row["repo"]), 0) + 1

    def text() -> str:
        head = f"{len(repos)} repos, {len(rows)} pointer(s) back to the control repo in {len(by_repo)} repo(s)"
        return "\n".join([head, *(f"  {row['repo']}: {row['detail']}" for row in rows)])

    emit(args, {"repos": len(repos), "findings": rows, "by_repo": by_repo}, text)
    return 1 if rows else 0


# tech-stacks ----------------------------------------------------------------------------------


def _tech_stack_targets(cfg: Config, wanted: list[str] | None, space: str | None) -> list[tuple[str, Path]]:
    """List the active clones under the root to scan.

    Args:
        cfg: The project settings.
        wanted: Repository names to keep, compared without case; None keeps every one.
        space: The app space to keep; None keeps every space.

    Returns:
        (name, path) for each clone.

    Raises:
        PolyrepoError: When a wanted name is no active clone.

    """
    by_name = {
        r.name.lower(): (r.name, r.path) for r in _local_repos(cfg, None, space) if not cfg.is_deprecated_name(r.name)
    }
    if not wanted:
        return sorted(by_name.values(), key=lambda item: item[0].lower())
    unknown = [w for w in wanted if w.lower() not in by_name]
    if unknown:
        msg = f"no active clone named {', '.join(unknown)}"
        raise PolyrepoError(msg)
    return [by_name[w.lower()] for w in wanted]


def _git_output(root: Path, args: Sequence[str]) -> str | None:
    """Run git in a folder for the tech-stack scan.

    Args:
        root: The folder.
        args: The git arguments.

    Returns:
        The stripped output, or None when git fails.

    """
    return git_out(root, *args)


def cmd_tech_stacks(args: argparse.Namespace, cfg: Config) -> int:
    """Report each repository's tech stacks and checker configurations, or a summary of them all.

    Returns:
        0, or 1 when a repository could not be scanned.

    """
    targets = _tech_stack_targets(cfg, args.repo, args.space)
    sync = _checks_sync(cfg)

    def scan(target: tuple[str, Path]) -> RepoScan:
        return scan_repository(target[0], target[1], _git_output, sync.managed(target[0]) if sync else ())

    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        scans = list(ex.map(scan, targets))
    failed = any(scan.error for scan in scans)
    if args.summary:
        summary = summarize(scans)
        emit(args, dataclasses.asdict(summary), lambda: summary_markdown(summary))
        return 1 if failed else 0
    data = {"count": len(scans), "repos": [dataclasses.asdict(scan) for scan in scans]}
    emit(args, data, lambda: "\n".join(scan_markdown(scan) for scan in scans))
    return 1 if failed else 0


# templates-check ------------------------------------------------------------------------------


def _read_yaml(f: Path) -> dict[str, object]:
    if not f.is_file():
        return {}
    try:
        d = YAML(typ="safe").load(f.read_text(encoding="utf-8"))
    except OSError, YAMLError:
        return {}
    return _map(d, str(f)) if isinstance(d, dict) else {}


def _template_for(
    cfg: Config,
    r: LocalRepo,
    kinds: Mapping[str, object],
) -> tuple[str | None, str | None, dict[str, object]]:
    """Decide which template a repo was built from: Copier answers, then repo.status.yaml, then the type of its name.

    The type is the type token the naming command reads in the name.

    Returns:
        (template, how it was decided, Copier answers).

    """
    answers = _read_yaml(r.path / ".copier-answers.yml")
    src = str(answers.get("_src_path") or "").rstrip("/")
    if src and Path(src).name in kinds:
        return Path(src).name, "copier-answers", answers
    stype = _read_yaml(r.path / "repo.status.yaml").get("service_type")
    for t, k in kinds.items():
        if stype and stype in _seq(_map(k or {}, "template kind").get("status_types") or [], "status_types"):
            return t, "repo.status.yaml", answers
    for t, k in kinds.items():
        if cfg.repository_type(r.name) in _kind_types(k):
            return t, "name", answers
    return None, None, answers


def _template_files(tdir: Path, ignore: list[str]) -> dict[str, str]:
    """Map each file a template renders at a fixed path to its source in the template.

    Returns:
        rendered path → template source path.

    """
    out: dict[str, str] = {}
    for p in sorted(tdir.rglob("*")):
        if not p.is_file():
            continue
        src = p.relative_to(tdir).as_posix()
        if src == "copier.yml" or "_copier_conf" in src:
            continue
        rel = src.removesuffix(".jinja")
        if "{{" in rel or any(fnmatch.fnmatch(rel, g) for g in ignore):
            continue
        out[rel] = src
    return out


def _commit_time(repo: Path, rel: str) -> int | None:
    s = git_out(repo, "log", "-1", "--format=%ct", "--", rel)
    return int(s) if s else None


def _compare_to_template(
    cfg: Config,
    r: LocalRepo,
    tdir: Path,
    files: dict[str, str],
    answers: dict[str, object],
) -> TemplateComparison:
    """Render the template as this repo would have been rendered and compare file by file.

    Returns:
        The repo, its files' (state, repo commit time) by path, and the render error if any.

    """
    given = {k: str(v) for k, v in answers.items() if not k.startswith("_")}
    try:
        data = {**_template_data(cfg, r.name, tdir), **given}
    except PolyrepoError as exc:
        return TemplateComparison(repo=r.name, files={}, error=str(exc))
    out: dict[str, tuple[str, int | None]] = {}
    with tempfile.TemporaryDirectory(prefix="polyrepo-tc-") as tmp:
        rendered = Path(tmp) / r.name
        cp = _copier_render(cfg, tdir, rendered, data)
        if cp.returncode != 0:
            return TemplateComparison(repo=r.name, files={}, error=_last_line(cp))
        for rel in files:
            t, mine = rendered / rel, r.path / rel
            if not t.is_file():
                continue
            if not mine.is_file():
                out[rel] = ("missing", None)
            elif t.read_bytes() == mine.read_bytes():
                out[rel] = ("same", None)
            else:
                out[rel] = ("differs", _commit_time(r.path, rel))
    return TemplateComparison(repo=r.name, files=out, error=None)


def _check_template(
    cfg: Config,
    tdir: Path,
    members: list[tuple[LocalRepo, str, dict[str, object]]],
    ignore: list[str],
) -> TemplateReport:
    files = _template_files(tdir, ignore)
    now = int(time.time())
    tdates = {rel: _commit_time(tdir, src) or now for rel, src in files.items()}
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        compared = list(
            ex.map(
                lambda m: _compare_to_template(cfg, m[0], tdir, files, m[2]),
                members,
            ),
        )
    rows: list[TemplateFileRow] = []
    for rel in files:
        row = TemplateFileRow(file=rel, same=0, missing=[], repo_newer=[], template_newer=[])
        for c in compared:
            state, when = c.files.get(rel, (None, None))
            if state == "same":
                row["same"] += 1
            elif state == "missing":
                row["missing"].append(c.repo)
            elif state == "differs":
                if when and when > tdates[rel]:
                    row["repo_newer"].append(c.repo)
                else:
                    row["template_newer"].append(c.repo)
        if row["missing"] or row["repo_newer"] or row["template_newer"]:
            rows.append(row)
    return TemplateReport(
        template=tdir.name,
        repos=[TemplateMember(repo=m[0].name, matched_by=m[1]) for m in members],
        render_errors=[RenderError(repo=c.repo, error=c.error) for c in compared if c.error is not None],
        files=rows,
        lags=any(row["repo_newer"] for row in rows),
    )


TEMPLATE_TEST_TIMEOUT = 1800


def taskfile_tasks(path: Path) -> set[str]:
    """Return the task names a repo's Taskfile declares.

    Returns:
        The names under `tasks` in Taskfile.yml or Taskfile.yaml; none when it has no Taskfile.

    """
    for name in ("Taskfile.yml", "Taskfile.yaml"):
        tasks = _read_yaml(path / name).get("tasks")
        if isinstance(tasks, dict):
            return {str(t) for t in tasks}
    return set()


def _build_template(cfg: Config, tdir: Path, check_name: object) -> TemplateBuild:
    """Build a template as `create` builds a new repo, in a temporary folder, and run its checks.

    The template renders under its kind's `check_name`, and the render goes through what
    `create` does before its first push (`_prepare_rendered`): the code checks, the environment
    set up with the shared libraries current in CodeArtifact (with `cdk synth --profile dev` for
    a kind that synthesizes), GitNexus's files, the shared tooling and the formatters. Then the
    first commit runs the commit hook, and the Taskfile's `test` task runs. Nothing outside the
    temporary folder changes.

    Returns:
        What ran and every problem found; a kind with no `check_name` is reported as a problem.

    """
    if not isinstance(check_name, str) or not check_name:
        build = TemplateBuild(template=tdir.name, repo=None, steps=[], problems=[])
        build["problems"].append(f"config templates.kinds.{tdir.name} names no check_name to build the template with")
        return build
    build = TemplateBuild(template=tdir.name, repo=check_name, steps=[], problems=[])
    with tempfile.TemporaryDirectory(prefix="polyrepo-tb-") as tmp:
        dest = Path(tmp) / check_name
        try:
            _build_until_first_commit(cfg, tdir, dest, build)
        except (PolyrepoError, GitFailedError, CreateStoppedError) as exc:
            build["problems"].append(str(exc))
            return build
        if "test" not in taskfile_tasks(dest):
            build["problems"].append("the rendered Taskfile declares no test task")
            return build
        cp = run(["task", "--dir", str(dest), "test"], timeout=TEMPLATE_TEST_TIMEOUT, env={"VIRTUAL_ENV": None})
        if cp.returncode != 0:
            build["problems"].append(f"task test failed: {_tail(cp)}")
        else:
            build["steps"].append("task test passed")
    return build


def _build_until_first_commit(cfg: Config, tdir: Path, dest: Path, build: TemplateBuild) -> None:
    """Render the template into dest, prepare it as `create` does and make its first commit, recording each step.

    Raises:
        PolyrepoError: when the template does not render.
        CreateStoppedError: when the environment does not set up or verify.

    """
    name = str(build["repo"])
    cp = _copier_render(cfg, tdir, dest, _template_data(cfg, name, tdir))
    if cp.returncode != 0:
        msg = f"copier failed: {_last_line(cp)}"
        raise PolyrepoError(msg)
    build["steps"].append("rendered")
    res: dict[str, object] = {}
    _start_repository(cfg, dest, tdir.name)
    _prepare_rendered(
        cfg,
        NewRepo(name=name, space=cfg.expected_space(name), template=tdir.name),
        dest,
        res,
        synth=_synthesizes(cfg, tdir.name),
    )
    problems = _strs(_map(res.get("environment") or {"problems": []}, "environment")["problems"], "problems")
    if problems:
        msg = f"environment setup failed before the first commit: {'; '.join(problems)}"
        raise CreateStoppedError(msg)
    build["steps"].extend(_strs(_map(res.get("environment") or {"steps": []}, "environment")["steps"], "steps"))
    if res.get("format_error"):
        build["problems"].append(f"formatting left findings: {res['format_error']}")
    _first_commit(dest, name, tdir.name)
    build["steps"].append("first commit passed the commit hook")


def _build_templates(cfg: Config, troot: Path, kinds: Mapping[str, object]) -> list[TemplateBuild]:
    """Build every template kind in parallel (`_build_template`).

    Returns:
        One build per kind, in name order.

    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        return list(
            ex.map(
                lambda t: _build_template(cfg, troot / t, _map(kinds[t] or {}, "template kind").get("check_name")),
                sorted(kinds),
            ),
        )


type _TemplateMembers = dict[str, list[tuple[LocalRepo, str, dict[str, object]]]]


def _repos_by_template(
    cfg: Config,
    kinds: dict[str, object],
    without: set[str],
) -> tuple[_TemplateMembers, dict[str, list[str]], dict[str, list[str]]]:
    """Sort the active repos by the template that built them.

    A repo no template built is grouped under the type the naming command reads in its name; a
    name with no repository type (the control repository, an unaffiliated repository) is never
    built from a template and is left out.

    Returns:
        (the repos of each template with how each was matched and its answers, the types with
        no template and their repos, every type the config makes without a template with its
        repos, none when it has none yet).

    """
    by_template: _TemplateMembers = {t: [] for t in kinds}
    untemplated: dict[str, list[str]] = {}
    by_design: dict[str, list[str]] = {t: [] for t in without}
    for r in _local_repos(cfg):
        if cfg.is_deprecated_name(r.name):
            continue
        t, how, answers = _template_for(cfg, r, kinds)
        if t is not None:
            by_template[t].append((r, str(how), answers))
            continue
        kind = cfg.repository_type(r.name)
        if kind is not None:
            (by_design if kind in without else untemplated).setdefault(kind, []).append(r.name)
    return by_template, untemplated, by_design


def cmd_templates_check(args: argparse.Namespace, cfg: Config) -> int:
    """Build each template, compare it with the repos built from it, and name repo kinds with no template.

    Each template is built as `create` builds a new repo, against the shared libraries current
    in CodeArtifact, and its checks run (`_build_template`); `--compare-only` skips the builds.

    Returns:
        0 when every template builds, no template lags and every repo kind has a template, else 1.

    Raises:
        PolyrepoError: when the templates folder is missing.

    """
    troot, tset = _templates(cfg)
    if not troot.is_dir():
        msg = f"templates folder {troot} not found"
        raise PolyrepoError(msg)
    kinds = {
        t: k
        for t, k in _map(tset.get("kinds") or {}, "templates kinds").items()
        if (troot / t / "copier.yml").is_file()
    }
    ignore = _strs(tset.get("ignore") or [], "templates ignore")
    without = types_without_template(cfg)
    by_template, untemplated, by_design = _repos_by_template(cfg, kinds, without)
    for d in sorted(troot.iterdir()):
        if d.is_dir() and (d / "copier.yml").is_file() and d.name not in kinds:
            by_template[d.name] = []
    results = [_check_template(cfg, troot / t, members, ignore) for t, members in sorted(by_template.items())]
    no_template = [KindWithoutTemplate(kind=k, repos=sorted(v)) for k, v in sorted(untemplated.items())]
    made_without = [KindWithoutTemplate(kind=k, repos=sorted(v)) for k, v in sorted(by_design.items())]
    lagging: list[str] = [x["template"] for x in results if x["lags"]]
    builds = [] if args.compare_only else _build_templates(cfg, troot, kinds)
    data: dict[str, object] = {
        "templates": results,
        "builds": builds,
        "broken_templates": [b["template"] for b in builds if b["problems"]],
        "kinds_without_template": no_template,
        "kinds_made_without_template": made_without,
        "lagging_templates": lagging,
    }
    emit(args, data, lambda: _templates_text(results, builds, no_template, made_without))
    return 1 if lagging or no_template or data["broken_templates"] else 0


def _templates_text(
    results: list[TemplateReport],
    builds: list[TemplateBuild],
    no_template: list[KindWithoutTemplate],
    made_without: list[KindWithoutTemplate],
) -> str:
    """Render the templates-check report as text.

    Returns:
        The build of each template, one block per template, then the repo kinds with no
        template, then the kinds the config says are made without one.

    """
    lines = [
        f"{b['template']} build as {b['repo']}: "
        + ("BROKEN: " + "; ".join(b["problems"]) if b["problems"] else "; ".join(b["steps"]))
        for b in builds
    ]
    for x in results:
        how: dict[str, int] = {}
        for m in x["repos"]:
            how[m["matched_by"]] = how.get(m["matched_by"], 0) + 1
        lines.append(
            f"{x['template']}: {len(x['repos'])} repos ("
            + ", ".join(f"{v} by {k}" for k, v in sorted(how.items()))
            + f"){'  TEMPLATE LAGS' if x['lags'] else ''}",
        )
        lines.extend(_template_file_line(row) for row in x["files"])
        lines.extend(f"  render error {e['repo']}: {e['error']}" for e in x["render_errors"])
    lines.append("repo kinds with no template:")
    lines.extend(f"  {k['kind']}: {', '.join(k['repos'])}" for k in no_template)
    lines.append("repo kinds made without a template (templates.without_template):")
    lines.extend(f"  {k['kind']}: {', '.join(k['repos'])}" for k in made_without)
    return "\n".join(lines)


def _template_file_line(row: TemplateFileRow) -> str:
    """Render one template file's comparison with its repos.

    Returns:
        The line.

    """
    bits = []
    if row["repo_newer"]:
        bits.append(
            f"newer in {len(row['repo_newer'])} repo(s) than the template",
        )
    if row["template_newer"]:
        bits.append(f"older in {len(row['template_newer'])} repo(s)")
    if row["missing"]:
        bits.append(f"missing from {len(row['missing'])} repo(s)")
    return f"  {row['file']}: same in {row['same']}; " + "; ".join(bits)


def fleet_findings(st: State) -> tuple[list[Finding], set[Path], list[Path]]:
    """Check the beads fleet list against the repos on disk.

    Every listed path must exist and be an active repo of the fleet; every active repo on
    disk with a `.beads` folder (other than the control repo itself) must be listed, unless its
    creation is unfinished: `create` lists it.

    Returns:
        The findings, the paths to remove and the paths to add.

    """
    cfg = st.cfg
    f = fleet_file(cfg)
    if not f.is_file():
        return [Finding("fleet-config-missing", "-", f"{f} not found")], set(), []
    control = os.path.normpath(f.parent.parent)
    lc = {os.path.normpath(r.path): (r.name, st.lifecycle(r.name)) for r in st.local.values()}
    active = {p: n for p, (n, life) in lc.items() if life not in LIFECYCLES_INACTIVE and p != control}
    listed = fleet_paths(cfg)
    out: list[Finding] = []
    remove: set[Path] = set()
    add: list[Path] = []
    for p, raw in sorted(listed.items()):
        if p in active:
            continue
        name, life = lc.get(p, (Path(p).name, None))
        if not Path(p).is_dir():
            detail = f"{raw} does not exist"
        elif life is None:
            detail = f"{raw} is not a repo of the fleet on disk"
        else:
            detail = f"{raw} is {life}"
        out.append(
            Finding(
                "fleet-path-missing" if not Path(p).is_dir() else "fleet-path-inactive",
                name,
                detail,
                fix=f"remove {raw} from repos.additional",
            ),
        )
        remove.add(Path(p))
    for p, name in sorted(active.items(), key=lambda kv: kv[1].lower()):
        if p not in listed and (Path(p) / ".beads").is_dir() and not create_unfinished(Path(p)):
            out.append(
                Finding(
                    "fleet-repo-unlisted",
                    name,
                    f"active repo with a .beads folder, not in repos.additional ({p})",
                    fix=f"add {os.path.relpath(p, control)}/ to repos.additional",
                ),
            )
            add.append(Path(p))
    return out, remove, add


def cmd_beads_fleet(args: argparse.Namespace, cfg: Config) -> int:
    """Check the beads fleet list (`repos.additional`); with --fix, correct it.

    Returns:
        0 when the list is correct (or was corrected), else 1.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    findings, remove, add = fleet_findings(st)
    changes: list[str] = []
    if args.fix and (remove or add):
        try:
            changes = fleet_edit(cfg, remove=remove, add=add)
            for f in findings:
                f.status = "fixed" if f.fix else f.status
        except (OSError, PolyrepoError) as exc:
            for f in findings:
                f.status, f.error = ("failed", str(exc)) if f.fix else (f.status, None)
        if changes:
            note_change(
                cfg,
                "polyrepo beads-fleet --fix",
                [f"beads fleet list (repos.additional): {c}" for c in changes],
            )
    data: dict[str, object] = {
        "file": str(fleet_file(cfg)),
        "listed": len(fleet_paths(cfg)),
        "findings": [f.as_dict() for f in findings],
        "changes": changes,
        "open": sum(f.status in {"open", "failed"} for f in findings),
        "fixed": sum(f.status == "fixed" for f in findings),
    }
    finish_records(cfg, data)

    def text() -> str:
        lines = [
            f"{data['listed']} listed in {data['file']}, {len(findings)} findings ({data['fixed']} fixed)",
        ]
        lines.extend(f"  [{f.kind}] {f.repo}: {f.detail} ({f.status})" for f in findings)
        return "\n".join([*lines, *_records_line(data)])

    emit(args, data, text)
    return 1 if data["open"] else 0


def deprecated_open_prs(cfg: Config) -> list[PullRequest]:
    """Find every open pull request in a deprecated- repo of the owner on GitHub.

    Returns:
        One {repo, number, title, url} per open pull request.

    Raises:
        PolyrepoError: when gh cannot search.

    """
    cp = run(
        [
            "gh", "search", "prs", "--owner", cfg.owner, "--state", "open",
            "--limit", "1000", "--json", "repository,number,title,url",
        ],
        timeout=120,
    )  # fmt: skip
    if cp.returncode != 0:
        msg = f"gh search prs failed: {_last_line(cp)}"
        raise PolyrepoError(msg)
    parsed: object = json.loads(cp.stdout or "[]")
    prs: list[PullRequest] = []
    for item in _seq(parsed, "gh search prs output"):
        repo = _str(
            _map(_map(item, "gh search prs entry").get("repository"), "gh search prs repository").get("name"),
            "repository name",
        )
        if cfg.is_deprecated_name(repo):
            prs.append(parse_pull_request(item, repo, "gh search prs"))
    return prs


def cmd_deprecated_prs(args: argparse.Namespace, cfg: Config) -> int:
    """Check for open pull requests in deprecated- repos; with --fix, close them.

    Returns:
        0 when none is open (or every one was closed), else 1.

    """
    prs = deprecated_open_prs(cfg)
    findings = [
        Finding(
            "deprecated-repo-open-pr",
            pr.repo,
            f"#{pr.number} {pr.title} ({pr.url}) is open in a deprecated repo",
            fix=f"close #{pr.number} with the comment {DEPRECATED_PR_COMMENT!r}",
        )
        for pr in prs
    ]
    if args.fix:
        for pr, f in zip(prs, findings, strict=True):
            err = close_pr(cfg, pr.repo, pr.number)
            f.status, f.error = ("failed", err) if err else ("fixed", None)
    data: dict[str, object] = {
        "findings": [f.as_dict() for f in findings],
        "open": sum(f.status in {"open", "failed"} for f in findings),
        "fixed": sum(f.status == "fixed" for f in findings),
    }

    def text() -> str:
        lines = [
            f"{len(findings)} open pull requests in deprecated repos ({data['fixed']} closed)",
        ]
        lines.extend(
            f"  [{f.kind}] {f.repo}: {f.detail} ({f.status})" + (f": {f.error}" if f.error else "") for f in findings
        )
        return "\n".join(lines)

    emit(args, data, text)
    return 1 if data["open"] else 0


# archive-due ----------------------------------------------------------------------------------

ARCHIVE_FINDING_STATUS = {"kept": "open", "undated": "open", "failed": "failed", "planned": "planned"}


def _archive_blockers(st: State, name: str) -> list[str]:
    """Find what keeps a deprecated repo from being archived: an open pull request.

    Archiving makes a repo read-only, so an open pull request could no longer be closed or merged.

    Returns:
        The reasons, empty when the repo may be archived.

    """
    reasons: list[str] = []
    try:
        prs = open_prs(st.cfg, name)
    except (GitFailedError, PolyrepoError, json.JSONDecodeError) as exc:
        reasons.append(f"could not list open pull requests: {exc}")
    else:
        reasons.extend(f"open pull request #{pr.number} {pr.title} ({pr.url})" for pr in prs)
    return reasons


def _retire_clone(st: State, name: str, dry_run: bool, row: dict[str, object]) -> list[str]:
    """Drop an archived repo's clone from the beads fleet list, and delete it when no work exists only there.

    Records the clone's outcome in row["clone"] (absent when there is no clone).

    Returns:
        The lines for the commit message, one per change.

    """
    r = st.local.get(name)
    if r is None:
        return []
    lines: list[str] = []
    if not dry_run:
        lines.extend(fleet_edit(st.cfg, remove=[r.path]))
    deleted, steps = delete_clone(st.cfg, r.path, r.path, dry_run, row)
    if deleted and not dry_run:
        lines.extend(steps)
    return lines


def _archive_one(st: State, name: str, dry_run: bool, row: dict[str, object]) -> list[str]:
    """Archive one deprecated repo that is due: on GitHub, then its manifest lifecycle, then its local clone.

    A repo GitHub already shows archived is not archived again. A repo with a blocker
    (`_archive_blockers`) is kept and left deprecated.

    Returns:
        The lines for the commit message, one per change.

    """
    cfg = st.cfg
    g = st.gh.get(name)
    on_github = g is not None and g["archived"]
    if not on_github and (reasons := _archive_blockers(st, name)):
        row.update(status="kept", detail="; ".join(reasons))
        return []
    if dry_run:
        row["status"] = "planned"
        _archive_unregister(st, name, dry_run, row)
        _retire_clone(st, name, dry_run, row)
        return []
    if not on_github:
        try:
            must(run(["gh", "repo", "archive", f"{cfg.owner}/{name}", "--yes"], timeout=120))
        except GitFailedError as exc:
            row.update(status="failed", detail=f"gh repo archive failed: {exc}")
            return []
    st.manifest.set_field(name, "lifecycle", "archived")
    row["status"] = "archived"
    lines = [
        f"{name}: "
        + ("GitHub already shows it archived" if on_github else f"archived {cfg.owner}/{name} on GitHub")
        + f" ({row['detail']}); lifecycle archived",
    ]
    _archive_unregister(st, name, dry_run, row)
    return lines + _retire_clone(st, name, dry_run, row)


def _archive_unregister(st: State, name: str, dry_run: bool, row: dict[str, object]) -> None:
    """Take an archived repo out of the GitNexus group, under its name and the name it was made from.

    The group is local to the machine, so nothing goes into the commit message; the outcome is
    recorded in row["gitnexus_group"], and a failure becomes an `archive-gitnexus-group` finding.

    """
    try:
        names = {name, st.cfg.deprecated_base(name)}
    except PolyrepoError as exc:
        row["gitnexus_group"] = {"remove": [], "status": "failed", "error": str(exc)}
        return
    _unregister_steps(st.cfg, names, dry_run, row)


def _archive_row(st: State, name: str, e: CommentedMap, days: int) -> tuple[dict[str, object], bool]:
    """Classify one deprecated manifest entry for archive-due.

    Returns:
        The repo's row (status `missing`, `undated`, `not-due` or `due`, with detail) and
        whether it is due for archiving.

    """
    row: dict[str, object] = {"repo": name, "deprecated_on": None}
    if st.gh.get(name) is None:
        row.update(status="missing", detail="not on GitHub; reconcile removes the record of a deleted repo")
        return row, False
    start = _deprecation_start(e)
    if start is None:
        row.update(status="undated", detail="no valid deprecated_on date; record it from the manifest's git history")
        return row, False
    due = start + dt.timedelta(days=days)
    age = (dt.date.fromisoformat(today()) - start).days
    row.update(deprecated_on=start.isoformat(), due_on=due.isoformat())
    if age < days:
        row.update(status="not-due", detail=f"deprecated {age} days ago; due {due}")
        return row, False
    row.update(status="due", detail=f"deprecated {start}, {age} days ago")
    return row, True


def archive_due(st: State, dry_run: bool) -> tuple[list[dict[str, object]], list[str]]:
    """Archive every deprecated repo deprecated at least `deprecation.archive_after_days` (config) days ago.

    An entry the manifest already records archived only has its local clone retired, so a run
    after a clone that was kept is cleaned retries it, and a second run changes nothing.

    Returns:
        One row per deprecated or archived entry, and the lines for the commit message, one per change.

    """
    days = st.cfg.archive_after_days()
    rows: list[dict[str, object]] = []
    lines: list[str] = []
    for name, e in sorted(st.manifest.entries().items(), key=lambda kv: kv[0].lower()):
        lc = e.get("lifecycle")
        if lc == "archived":
            if name in st.local:
                row: dict[str, object] = {"repo": name, "status": "archived", "detail": "already archived"}
                lines.extend(_retire_clone(st, name, dry_run, row))
                rows.append(row)
            continue
        if lc != "deprecated":
            continue
        row, due = _archive_row(st, name, e, days)
        if due:
            lines.extend(_archive_one(st, name, dry_run, row))
        rows.append(row)
    return rows, lines


def _archive_findings(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Turn archive-due rows into findings: a repo kept, undated, failed or planned, and a clone kept.

    Returns:
        The findings, in the shape `Finding.as_dict` gives.

    """
    out: list[dict[str, object]] = []
    for row in rows:
        status = str(row["status"])
        if status in ARCHIVE_FINDING_STATUS:
            out.append(
                {"kind": f"archive-{status}", "repo": row["repo"], "detail": row["detail"],
                 "mechanical": status == "planned", "fix": None, "status": ARCHIVE_FINDING_STATUS[status],
                 "error": None},
            )  # fmt: skip
        group = row.get("gitnexus_group")
        if isinstance(group, dict) and group.get("status") == "failed":
            out.append(
                {"kind": "archive-gitnexus-group", "repo": row["repo"],
                 "detail": f"GitNexus group member not removed: {group.get('error')}",
                 "mechanical": False, "fix": None, "status": "failed", "error": group.get("error")},
            )  # fmt: skip
        clone = row.get("clone")
        if isinstance(clone, dict) and clone.get("status") in {"refused", "failed"}:
            why = clone.get("reasons") or [clone.get("error")]
            out.append(
                {"kind": "archived-clone-kept", "repo": row["repo"],
                 "detail": f"local clone {clone.get('path')} kept: " + "; ".join(str(x) for x in _seq(why, "reasons")),
                 "mechanical": False, "fix": None, "status": "open", "error": None},
            )  # fmt: skip
    return out


def cmd_archive_due(args: argparse.Namespace, cfg: Config) -> int:
    """Archive every deprecated repo whose deprecation is old enough, keeping its manifest record.

    For each due repo: refuse while a pull request is open (reported,
    left deprecated), `gh repo archive --yes`, set its lifecycle to archived, take it out of the
    GitNexus group, drop it from the beads fleet list, and delete its local clone unless work
    exists only there (uncommitted or untracked files, a stash, commits on no remote branch, or
    such work in a linked worktree), in which case the clone is kept and reported. Idempotent.
    Never deletes a repo on GitHub.

    Returns:
        0 when nothing is left kept, undated or failed, else 1.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    rows, lines = archive_due(st, args.dry_run)
    if not args.dry_run:
        st.manifest.save()
        if lines:
            st.gh.invalidate()
            note_change(cfg, "polyrepo archive-due", lines)
    findings = _archive_findings(rows)
    data: dict[str, object] = {
        "archive_after_days": cfg.archive_after_days(),
        "dry_run": args.dry_run,
        "repos": rows,
        "findings": findings,
        "fixed": sum(r["status"] == "archived" for r in rows),
        "open": sum(f["status"] in {"open", "failed"} for f in findings),
    }
    if not args.dry_run:
        finish_records(cfg, data)

    def text() -> str:
        out = [
            f"archive-due ({data['archive_after_days']} days after deprecation)"
            + (" — dry run" if args.dry_run else ""),
        ]
        for r in rows:
            clone = r.get("clone")
            tail = f"; clone {clone.get('status')}" if isinstance(clone, dict) else ""
            out.append(f"  [{r['status']}] {r['repo']}: {r['detail']}{tail}")
        records = data.get("records")
        if isinstance(records, dict):
            out.append(f"records {records.get('status')}" + (f": {records['error']}" if records.get("error") else ""))
        return "\n".join(out)

    emit(args, data, text)
    return 1 if data["open"] else 0


PYTHON_NAMES_TEXT = 110


def _template_has_src(cfg: Config, name: str) -> bool:
    """Tell whether the template that builds a repository's type renders a Python `src` folder.

    Returns:
        True when that template renders a `pyproject.toml` and a `src` folder, and when no
        template kind builds the type or the naming command reads no type in the name; False for
        a type the config makes without a template.

    """
    if cfg.repository_type(name) in types_without_template(cfg):
        return False
    try:
        kind = _template_of_name(cfg, name)
    except PolyrepoError:
        return True
    tdir = _templates(cfg)[0] / kind
    return (tdir / SRC_FOLDER).is_dir() and any(tdir.glob(f"{PYPROJECT}*"))


def python_names_findings(st: State, only: list[str] | None = None) -> list[Finding]:
    """Check every active Python repo's names and layout against the naming standard.

    For each repository that has a `pyproject.toml` (the control repo is left out) what it has
    is compared with the names the naming command gives it (`name repository-names`): the `name`
    in `pyproject.toml`, the source package and its folder under `src`. `src` and `tests` must
    exist and no `__init__.py` may sit in a project or team folder. The check is deterministic:
    nothing is judged.

    Returns:
        One finding per failed check or missing part.

    """
    cfg = st.cfg
    control = os.path.normpath(fleet_file(cfg).parent.parent)
    todo = [
        r
        for name, r in sorted(st.local.items(), key=lambda kv: kv[0].lower())
        if (only is None or name in only)
        and st.lifecycle(name) not in LIFECYCLES_INACTIVE
        and os.path.normpath(r.path) != control
        and (r.path / "pyproject.toml").is_file()
    ]

    def one(r: LocalRepo) -> list[Finding]:
        try:
            names = cfg.repository_names(r.name)
            facts = read_facts(_sweep_git, r.path, project_folders(names))
            requires_src = _template_has_src(cfg, r.name)
        except (NameSweepError, PolyrepoError) as exc:
            return [Finding("python-names", r.name, str(exc))]
        return [
            Finding(p.check if p.check.startswith("python-") else f"python-{p.check}", r.name, p.detail)
            for p in python_problems(facts, names, requires_src=requires_src)
        ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        return [f for found in ex.map(one, todo) for f in found]


def cmd_python_names(args: argparse.Namespace, cfg: Config) -> int:
    """Report every repo whose Python names or layout differ from what the naming command gives.

    Returns:
        0 when every repo conforms, else 1.

    """
    st = gather(cfg, fetch=False, use_cache=not args.no_cache)
    only = scope_names(st, args.repos, args.space)
    findings = python_names_findings(st, only)
    data: dict[str, object] = {
        "findings": [f.as_dict() for f in findings],
        "repos": sorted({f.repo for f in findings}),
        "open": len(findings),
    }
    emit(
        args,
        data,
        lambda: "\n".join(
            [f"{len(findings)} finding(s) in {len(_seq(data['repos'], 'repos'))} repo(s)"]
            + [f"  [{f.kind}] {f.repo}: {f.detail[:PYTHON_NAMES_TEXT]}" for f in findings],
        ),
    )
    return 1 if findings else 0


BEADS_AUDIT = PLUGIN_ROOT / "skills" / "polyrepo-beads" / "scripts" / "audit-fleet.sh"
SELF = Path(__file__).resolve()
DOCTOR_CHECKS: dict[str, list[str]] = {
    "reconcile": [sys.executable, str(SELF), "reconcile", "--json"],
    "agents-sync": [sys.executable, str(SELF), "agents-sync", "--check", "--json"],
    "hooks-sync": [sys.executable, str(SELF), "hooks-sync", "--check", "--json"],
    "checks-sync": [sys.executable, str(SELF), "checks-sync", "--check", "--json"],
    "gitnexus-sync": [sys.executable, str(SELF), "gitnexus-sync", "--check", "--json"],
    "tooling-sync": [sys.executable, str(SELF), "tooling-sync", "--check", "--json"],
    "control-pointers": [sys.executable, str(SELF), "control-pointers", "--json"],
    "beads": ["bash", str(BEADS_AUDIT), "--json"],
    "beads-setup": [sys.executable, str(SELF), "beads-setup", "--check", "--json"],
    "beads-fleet": [sys.executable, str(SELF), "beads-fleet", "--json"],
    "environment": [sys.executable, str(SELF), "environment", "--json"],
    "python-names": [sys.executable, str(SELF), "python-names", "--json"],
    "deprecated-prs": [sys.executable, str(SELF), "deprecated-prs", "--json"],
    "archive-due": [sys.executable, str(SELF), "archive-due", "--dry-run", "--json"],
    "versions": [sys.executable, str(SELF), "versions-sync", "--check", "--json"],
}
DOCTOR_REPAIRS: dict[str, list[str]] = {
    "reconcile --fix": [sys.executable, str(SELF), "reconcile", "--fix", "--json"],
    "agents-sync": [sys.executable, str(SELF), "agents-sync", "--json"],
    "hooks-sync": [sys.executable, str(SELF), "hooks-sync", "--json"],
    "checks-sync": [sys.executable, str(SELF), "checks-sync", "--json"],
    "gitnexus-sync": [sys.executable, str(SELF), "gitnexus-sync", "--json"],
    "tooling-sync": [sys.executable, str(SELF), "tooling-sync", "--json"],
    "beads-setup --all": [sys.executable, str(SELF), "beads-setup", "--all", "--json"],
    "beads-fleet --fix": [sys.executable, str(SELF), "beads-fleet", "--fix", "--json"],
    "deprecated-prs --fix": [
        sys.executable, str(SELF), "deprecated-prs", "--fix", "--json",
    ],
    "archive-due": [sys.executable, str(SELF), "archive-due", "--json"],
    "versions-sync": [sys.executable, str(SELF), "versions-sync", "--json"],
}  # fmt: skip


DOCTOR_REPAIR_TIMEOUT = 7200
"""A repair such as `beads-setup --all` runs slow steps across repos, each with BD_SLOW_TIMEOUT."""

SYNC_CHECK_DETAIL: dict[str, str] = {
    "agents-sync": "shared AGENTS.md block not current",
    "hooks-sync": "shared hook registrations not current",
    "checks-sync": "canonical checker configurations not current",
    "tooling-sync": "the repository's copies of the shared tooling not current",
}


def _finding(check: str, subject: str, kind: str, detail: str) -> DoctorFinding:
    return DoctorFinding(check=check, subject=subject, kind=kind, detail=detail)


def _branch_states(r: Mapping[str, object]) -> str:
    """Name the state of each branch a sync checked in a repo, for a repo that takes it on two branches.

    Returns:
        For example `main: outdated; develop: current`; empty for a repo checked on one branch.

    """
    branches = r.get("branches")
    if not isinstance(branches, dict):
        return ""
    return "; ".join(f"{name}: {_map(out, 'branch result').get('state')}" for name, out in branches.items())


def _run_json(argv: list[str], extra: list[str], timeout: int = 900) -> tuple[int, dict[str, object]]:
    """Run one of the tool's own checks or repairs as a separate process and read its JSON.

    Returns:
        (exit status, parsed output); unreadable output becomes {"error": ...}.

    """
    cp = run([*argv, *extra], timeout=timeout)
    data: dict[str, object]
    try:
        parsed: object = json.loads(cp.stdout) if cp.stdout.strip() else {}
    except json.JSONDecodeError:
        parsed = None
        data = {"error": f"unreadable output: {cp.stdout[:200]}"}
    else:
        data = (
            _map(parsed, "check output")
            if isinstance(parsed, dict)
            else {"error": f"unexpected output: {cp.stdout[:200]}"}
        )
    if cp.returncode == EXIT_USAGE and "error" not in data:
        data["error"] = _last_line(cp) or "exited 2"
    return cp.returncode, data


def _gitnexus_findings(check: str, data: dict[str, object]) -> list[DoctorFinding]:
    """Turn gitnexus-sync's JSON output into doctor findings: each repo not current, and the group.

    Returns:
        One finding per repo not current, plus one when the group is not current.

    """
    found: list[DoctorFinding] = []
    for r in (_map(x, "gitnexus-sync repo") for x in _seq(data.get("repos") or [], "repos")):
        if landed(r, write=False) and r.get("hook") == "current":
            continue
        files = _strs(r.get("files") or [], "files")
        parts = [states] if (states := _branch_states(r)) else []
        parts += [f"GitNexus files out of date: {', '.join(files)}"] if files else []
        if r.get("hook") != "current":
            parts.append(f"re-index git hook {r.get('hook')}")
        found.append(_finding(check, str(r["repo"]), str(r["state"]), "; ".join(parts)))
    group = _map(data.get("group") or {}, "gitnexus-sync group")
    if group and group.get("state") != "current":
        added, removed = _strs(group.get("add") or [], "add"), _strs(group.get("remove") or [], "remove")
        stale = (
            f" (members that are no active clone: {', '.join(removed)}; --fix removes only these group "
            "entries and deletes no file, index or clone)"
        )
        detail = f"GitNexus group {group.get('name')} {group.get('state')}: add {len(added)}, remove {len(removed)}"
        detail += stale if removed else ""
        found.append(_finding(check, str(group.get("name")), str(group.get("state")), detail))
    return found


def _doctor_findings(check: str, data: dict[str, object]) -> list[DoctorFinding]:
    """Turn one check's JSON output into doctor findings.

    Returns:
        One finding per open problem the check reported.

    """
    if "error" in data:
        return [_finding(check, "-", "error", str(data["error"]))]
    if check in {
        "reconcile",
        "archive-due",
        "beads-fleet",
        "beads-setup",
        "control-pointers",
        "deprecated-prs",
        "environment",
        "python-names",
    }:
        rows = [_map(f, "finding") for f in _seq(data.get("findings") or [], "findings")]
        return [
            _finding(check, str(f["repo"]), str(f["kind"]), str(f["detail"]))
            for f in rows
            if f.get("status") in {"open", "failed", "planned"}
        ]
    if check == "gitnexus-sync":
        return _gitnexus_findings(check, data)
    if check in SYNC_CHECK_DETAIL:
        return [
            _finding(
                check,
                str(r["repo"]),
                str(r["state"]),
                "; ".join(s for s in (_branch_states(r), str(r.get("detail") or SYNC_CHECK_DETAIL[check])) if s),
            )
            for r in (_map(x, f"{check} repo") for x in _seq(data.get("repos") or [], "repos"))
            if not landed(r, write=False)
        ]
    if check == "beads":
        return [
            _finding(check, str(a["repo"]), "beads-anomaly", str(a["detail"]))
            for a in (_map(x, "beads anomaly") for x in _seq(data.get("anomalies") or [], "anomalies"))
        ]
    return []


def _resolve_location(cfg: Config, loc: str) -> Path:
    target = Path(expand_env(loc)).expanduser()
    return target if target.is_absolute() else cfg.file.parent.parent / target


def _governance_findings(cfg: Config) -> list[DoctorFinding]:
    """Check every governance entry's location and invoke command.

    Its location must exist, and a script or tool's `invoke` must run (the part before its
    first `<placeholder>`, with `--help`).

    Returns:
        One finding per entry that does not resolve or does not run.

    """
    out = []
    doc: object = YAML(typ="safe").load(cfg.manifest.read_text(encoding="utf-8")) if cfg.manifest.exists() else {}
    for e in (doc if isinstance(doc, dict) else {}).get("governance") or []:
        if not isinstance(e, dict):
            continue
        subject = str(e.get("id") or e.get("name"))
        loc = e.get("location")
        if loc and not _resolve_location(cfg, str(loc)).exists():
            out.append(
                _finding(
                    "governance",
                    subject,
                    "location-missing",
                    f"{loc} does not resolve ({_resolve_location(cfg, str(loc))})",
                ),
            )
        if str(e.get("type")) not in {"script", "tool"}:
            continue
        invoke = str(e.get("invoke") or "").split("<", 1)[0].strip()
        if not invoke:
            out.append(
                _finding("governance", subject, "invoke-missing", "no invoke command"),
            )
            continue
        try:
            argv = [*shlex.split(expand_env(invoke)), "--help"]
        except ValueError as exc:
            out.append(_finding("governance", subject, "invoke-fails", str(exc)))
            continue
        cp = run(argv, timeout=120)
        if cp.returncode != 0:
            out.append(
                _finding(
                    "governance",
                    subject,
                    "invoke-fails",
                    f"`{shlex.join(argv)}` exited {cp.returncode}: {_last_line(cp)}",
                ),
            )
    return out


def _knowledge_findings(cfg: Config) -> list[DoctorFinding]:
    """Check that every location or pointer in the knowledge store resolves.

    A `location` or `pointer` entry names what it points at in `resolves` (one path or a
    list; environment variables are expanded); each must exist.

    Returns:
        One finding per entry with no `resolves`, and per path that does not exist.

    """
    doc = YAML(typ="safe").load(cfg.knowledge.read_text()) if cfg.knowledge.exists() else {}
    out = []
    for e in (doc or {}).get("knowledge") or []:
        if not isinstance(e, dict) or e.get("kind") not in {"location", "pointer"}:
            continue
        subject = str(e.get("id"))
        targets = e.get("resolves")
        if not targets:
            out.append(
                _finding(
                    "knowledge",
                    subject,
                    "pointer-unchecked",
                    "no `resolves` path, so the pointer cannot be checked",
                ),
            )
            continue
        for t in targets if isinstance(targets, list) else [targets]:
            p = _resolve_location(cfg, str(t))
            if not p.exists():
                out.append(
                    _finding(
                        "knowledge",
                        subject,
                        "pointer-missing",
                        f"{t} ({p}) does not exist",
                    ),
                )
    return out


def _template_type_findings(cfg: Config) -> list[DoctorFinding]:
    """Check that every repository type the config maps to a template is a type the naming command accepts.

    The config's `templates.kinds[].types` is the steward's own map from repository types to the
    template that builds them; whether each is a repository type is the naming command's answer.

    Returns:
        One finding per kind and type the naming command refuses.

    Raises:
        PolyrepoError: when no naming command is configured or it does not answer.

    """
    tset = _templates(cfg)[1]
    kinds = dict(_map(tset.get("kinds") or {}, "templates kinds"))
    kinds["without_template"] = {"types": _strs(tset.get("without_template") or [], "templates without_template")}
    out: list[DoctorFinding] = []
    for kind, spec in kinds.items():
        for t in _kind_types(spec):
            try:
                problem = type_problem(t)
            except NamingCommandError as exc:
                raise PolyrepoError(str(exc)) from exc
            if problem is not None:
                detail = f"template kind {kind} lists the type {t}: {problem}"
                out.append(_finding("templates", kind, "type-unknown", detail))
    return out


AGENT_FILES = ("AGENTS.md", "CLAUDE.md")
TEST_RUNNER = re.compile(
    r"`[^`\n]*\b(?:pytest|vitest|jest|npm (?:run )?test|pnpm test|yarn test|task test|go test|cargo test|swift test"
    r"|gradlew? test|xcodebuild test)\b[^`\n]*`",
)


def declares_test_command(path: Path) -> bool:
    """Tell whether a repo declares the command that runs its whole test suite.

    The suite-run workflow runs the command a repo declares: a `test` task in its Taskfile, or a
    test command written as code in its AGENTS.md or CLAUDE.md.

    Returns:
        True when the Taskfile has a `test` task or an agent file names a test runner command in code.

    """
    if "test" in taskfile_tasks(path):
        return True
    for name in AGENT_FILES:
        f = path / name
        try:
            text = f.read_text(encoding="utf-8") if f.is_file() else ""
        except OSError:
            continue
        if TEST_RUNNER.search(text):
            return True
    return False


def _test_command_findings(cfg: Config) -> list[DoctorFinding]:
    """Report every active repository that declares no test command, so a build never needs a person for it.

    The control repo is left out: it is tooling with no test suite.

    Returns:
        One `no-test-command` finding per such repository.

    """
    control = fleet_file(cfg).parent.parent.resolve()
    return [
        _finding(
            "test-command",
            r.name,
            "no-test-command",
            f"{r.path} declares no test command: add a `test` task to its Taskfile (or state the command in its "
            "AGENTS.md); the suite-run workflow runs nothing without one",
        )
        for r in _local_repos(cfg)
        if not cfg.is_deprecated_name(r.name) and r.path.resolve() != control and not declares_test_command(r.path)
    ]


ORGANIZATION_RECORD = "organization-structure.md"
ORGANIZATION_VARIABLE = re.compile(r"^- ([A-Z][A-Z0-9_]*):.*?set as \"?([^\"\s]+)\"?")


def _deprecated_clone_findings(cfg: Config) -> list[DoctorFinding]:
    """Report every local clone with a deprecated name that may be the only copy of its work.

    Each clone on disk whose name is a deprecated repository name goes through the guard that
    every clone deletion passes (`clone_local_work`): its origin must be the GitHub repository
    of that name and hold every local branch and commit, and the clone must hold no uncommitted
    or untracked work and no stash. `doctor --fix` never acts on these findings.

    Returns:
        One `only-copy` finding per such clone that fails the guard.

    """
    local, _ = discover(cfg)
    clones = [r for name, r in sorted(local.items()) if cfg.is_deprecated_name(name)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        guarded = list(ex.map(lambda r: (r, clone_local_work(cfg, r.path, r.name)[0]), clones))
    return [
        _finding(
            "deprecated-clones",
            r.name,
            "only-copy",
            f"{r.path} may be the only copy (report only, never deleted automatically): {'; '.join(reasons)}",
        )
        for r, reasons in guarded
        if reasons
    ]


def _organization_findings(cfg: Config) -> list[DoctorFinding]:
    """Check each environment variable value the steward's organization record states against the environment.

    The record `organization-structure.md` is the owner's text and the steward's own record. The
    values it states for the project's environment variables (each line `- NAME: ... set as VALUE`)
    are a copy of the shell environment, whose
    values are the live ones; each stated value, with its variables expanded, must equal the
    variable's value.

    Returns:
        One finding per variable the record states that is unset or has another value.

    """
    record = cfg.file.parent / ORGANIZATION_RECORD
    if not record.is_file():
        return [_finding("organization", ORGANIZATION_RECORD, "missing", f"{record} does not exist")]
    out: list[DoctorFinding] = []
    for line in record.read_text(encoding="utf-8").splitlines():
        m = ORGANIZATION_VARIABLE.match(line)
        if m is None:
            continue
        name, stated = m.group(1), os.path.expandvars(m.group(2))
        live = os.environ.get(name)
        if live is None:
            out.append(
                _finding(
                    "organization",
                    name,
                    "unset",
                    f"{ORGANIZATION_RECORD} states {name}, which the environment does not set",
                ),
            )
        elif Path(live) != Path(stated):
            out.append(
                _finding(
                    "organization",
                    name,
                    "differs",
                    f"{ORGANIZATION_RECORD} states {stated}, the environment has {live}",
                ),
            )
    return out


def cmd_doctor(args: argparse.Namespace, cfg: Config) -> int:
    """Run every deterministic health check and report one findings list.

    With --fix, first run the repairs (`reconcile --fix`, `agents-sync`, `beads-fleet
    --fix`, `deprecated-prs --fix`, then `archive-due`), each of which commits and pushes its
    own changes, closes the pull requests it finds or archives the deprecated repos that are
    due. The checks are reconcile, agents-sync --check, the beads fleet audit, the beads fleet
    list, open pull requests in deprecated repos and `archive-due --dry-run` (in
    parallel, each its own process), the governance
    entries, the knowledge-store pointers, the template types against the naming command, the
    organization record's environment variables against
    the environment, every local clone with a deprecated name that may be the only copy of its
    work (reported only; no repair acts on it), and every active repository that declares no test
    command (reported only).

    Returns:
        0 when no check reports a finding, else 1.

    """
    t0 = time.time()
    extra = ["--config", str(cfg.file)] + (["--no-cache"] if args.no_cache else [])
    repairs: dict[str, dict[str, object]] = {}
    if args.fix:
        for name, argv in DOCTOR_REPAIRS.items():
            rc, data = _run_json(argv, extra, DOCTOR_REPAIR_TIMEOUT)
            repairs[name] = {
                "exit": rc,
                "fixed": data.get("fixed"),
                "records": data.get("records"),
                "error": data.get("error"),
            }

    def one(item: tuple[str, list[str]]) -> tuple[str, int, dict[str, object]]:
        name, argv = item
        return (name, *_run_json(argv, [] if name == "beads" else extra))

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(DOCTOR_CHECKS)) as ex:
        results = list(ex.map(one, DOCTOR_CHECKS.items()))
    findings: list[DoctorFinding] = []
    exits: dict[str, int] = {}
    for name, rc, data in results:
        exits[name] = rc
        findings.extend(_doctor_findings(name, data))
    findings.extend(_governance_findings(cfg))
    findings.extend(_knowledge_findings(cfg))
    findings.extend(_template_type_findings(cfg))
    findings.extend(_organization_findings(cfg))
    findings.extend(_deprecated_clone_findings(cfg))
    findings.extend(_test_command_findings(cfg))
    counts: dict[str, int] = dict.fromkeys(
        [
            *DOCTOR_CHECKS,
            "governance",
            "knowledge",
            "templates",
            "organization",
            "deprecated-clones",
            "test-command",
        ],
        0,
    )
    for f in findings:
        counts[f["check"]] = counts.get(f["check"], 0) + 1
    report: dict[str, object] = {
        "repairs": repairs,
        "findings": findings,
        "counts": counts,
        "exit_codes": exits,
        "open": len(findings),
        "elapsed_s": round(time.time() - t0, 1),
    }

    def text() -> str:
        lines = [f"{len(findings)} findings in {report['elapsed_s']}s"]
        lines.extend(
            f"  repair {n}: exit {r['exit']}"
            + (f", {r['fixed']} fixed" if r.get("fixed") is not None else "")
            + (f", {r['error']}" if r.get("error") else "")
            for n, r in repairs.items()
        )
        lines.extend(f"  {c}: {n}" for c, n in counts.items())
        lines.extend(f"  [{f['check']}/{f['kind']}] {f['subject']}: {f['detail']}" for f in findings)
        return "\n".join(lines)

    emit(args, report, text)
    return 1 if findings else 0


def cmd_commit(args: argparse.Namespace, cfg: Config) -> int:
    """Commit and push the steward's own files after a hand edit.

    Returns:
        0 when they are committed and pushed or already clean, else 1.

    """
    res = commit_records(cfg, args.message.strip())
    emit(
        args,
        res,
        lambda: (
            f"steward files {res['status']}"
            + (f": {', '.join(_strs(res['files'], 'files'))}" if res["files"] else "")
            + (f"; {res['error']}" if res.get("error") else "")
        ),
    )
    return 0 if res["status"] in {"clean", "pushed"} else 1


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.

    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print one JSON object")
    common.add_argument("--config", help="path to .polyrepo/config.yaml")
    common.add_argument(
        "--no-cache",
        action="store_true",
        help="fetch and list GitHub even when fresh",
    )

    p = argparse.ArgumentParser(
        prog="polyrepo",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], help=help_text)

    _add_inspect_commands(add)
    _add_repo_commands(add)
    _add_upkeep_commands(add)
    _add_tooling_commands(add)
    _add_versions_commands(add)
    _add_tier_commands(add)
    _add_templates_check_command(add)
    return p


def _add_templates_check_command(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add templates-check."""
    s = add(
        "templates-check",
        "build each template as create would and compare the templates with the repos built from them",
    )
    s.add_argument("--compare-only", action="store_true", help="skip building the templates")
    s.set_defaults(func=cmd_templates_check)


def _add_inspect_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add the commands that report on the repos: reconcile to grep."""
    s = add(
        "reconcile",
        "compare disk, GitHub and the manifest",
    )
    s.add_argument("--fix", action="store_true", help="repair every mechanical finding")
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="with --fix, report the fixes without running them",
    )
    s.add_argument("--no-fetch", action="store_true", help="skip git fetch")
    s.set_defaults(func=cmd_reconcile)

    s = add(
        "status",
        "live git and GitHub state per repo",
    )
    s.add_argument(
        "repos",
        nargs="*",
        help="repo names or paths (default: every repo on disk)",
    )
    s.add_argument("--no-fetch", action="store_true", help="skip git fetch")
    s.set_defaults(func=cmd_status)

    s = add("list", "list repos")
    s.add_argument("--group")
    s.add_argument("--lifecycle", help="only this lifecycle (naming deprecated or archived includes those repos)")
    s.add_argument("--space")
    s.add_argument("--include-inactive", action="store_true", help="also deprecated and archived repos")
    s.set_defaults(func=cmd_list)

    s = add(
        "search",
        "find repos by record attribute",
    )
    s.add_argument(
        "terms",
        nargs="+",
        help="attr=value or attr~regex; dotted attrs reach nested fields",
    )
    s.add_argument(
        "--fetch",
        action="store_true",
        help="git fetch first (for main.ahead / main.behind)",
    )
    s.add_argument("--include-inactive", action="store_true", help="also deprecated and archived repos")
    s.set_defaults(func=cmd_search)

    s = add("inventory", "every repo's full record")
    s.add_argument("--no-fetch", action="store_true", help="skip git fetch")
    s.add_argument(
        "--all",
        action="store_true",
        help="also every repo the manifest records that is not on disk",
    )
    s.add_argument("--name", help="only the repo with this name, compared without case")
    s.add_argument("--include-inactive", action="store_true", help="also deprecated and archived repos")
    s.set_defaults(func=cmd_inventory)

    s = add("grep", "rg across the repos on disk")
    s.add_argument("pattern")
    s.add_argument("--space", help="only this app space")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("-i", "--ignore-case", action="store_true")
    s.add_argument("-F", "--fixed-strings", action="store_true")
    s.add_argument("-w", "--word", action="store_true")
    s.add_argument("-l", "--files", action="store_true", help="files with matches only")
    s.add_argument("--glob", action="append", help="rg --glob (repeatable)")
    s.set_defaults(func=cmd_grep)

    s = add(
        "tech-stacks",
        "the tech stacks each repo holds and the checker configurations it carries, read from its files",
    )
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument(
        "--summary",
        action="store_true",
        help="group repos by technology and configurations by fingerprint, and list missing checks",
    )
    s.set_defaults(func=cmd_tech_stacks)


def _add_repo_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add the commands that change repos: rebase, create, deprecate, clone and rename."""
    s = add(
        "rebase",
        "fast-forward each repo's default branch (origin/HEAD) to its origin copy after a fetch",
    )
    s.add_argument("repos", nargs="*", help="repo names or paths")
    s.add_argument("--all", action="store_true", help="every repo on disk")
    s.set_defaults(func=cmd_rebase)

    s = add(
        "sweep-branches",
        "remove the finished branches, worktrees and GitHub branches of every active repo",
    )
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space")
    s.add_argument("--dry-run", action="store_true", help="judge and list; remove nothing")
    s.add_argument("--no-fetch", action="store_true", help="skip git fetch")
    s.set_defaults(func=cmd_sweep_branches)

    s = add(
        "create",
        "create a repo from a template, on GitHub too",
    )
    s.add_argument("name")
    s.add_argument("--space", required=True, help="the app space it belongs in")
    s.add_argument("--template", help="the Copier template; omitted, the template that builds the type of the name")
    s.add_argument("--lifecycle", default="active")
    s.add_argument(
        "--tier",
        choices=TIERS,
        help="the tier to record (default: tooling for the control repository, else product)",
    )
    s.add_argument(
        "--dir",
        help="folder inside the space (default: the folder the config's placement maps the name's type to)",
    )
    s.add_argument("--dry-run", action="store_true", help="check and render only")
    s.set_defaults(func=cmd_create)

    s = add(
        "deprecate",
        "rename a repo deprecated-*, here and on GitHub, close its open PRs, "
        "and delete its local clone when no work exists only there",
    )
    s.add_argument("repo")
    s.add_argument("--dry-run", action="store_true", help="check and plan only")
    s.set_defaults(func=cmd_deprecate)

    s = add(
        "clone",
        "clone a repo that is not on disk into the folder its name gives it; report one already on disk",
    )
    s.add_argument("repo")
    s.set_defaults(func=cmd_clone)

    s = add(
        "path",
        "the folder an existing repo is in, found by its folder name or origin URL",
    )
    s.add_argument("repo")
    s.set_defaults(func=cmd_path)

    s = add(
        "rename",
        "rename a repo with its stack, Python and written names: GitHub, disk, manifest, one pull request per repo",
    )
    s.add_argument("repo")
    s.add_argument(
        "new_name",
        nargs="?",
        help="the new repository name; omit it to bring only the stack and Python names to the naming command's",
    )
    s.add_argument("--dry-run", action="store_true", help="check and print the whole plan, change nothing")
    s.add_argument(
        "--also",
        action="append",
        default=[],
        help="a further repo whose stack and Python names are brought into line in the same pull requests",
    )
    s.add_argument(
        "--skip-repo",
        action="append",
        default=[],
        help="a repository whose references are reported and not edited (repeatable)",
    )
    s.add_argument(
        "--branch-slug",
        help="name of the branch and worktree a run of several repositories shares (default python-layout)",
    )
    s.add_argument(
        "--keep-src",
        action="append",
        default=[],
        help="a repository whose files under src are reported and not edited; its other files are (repeatable)",
    )
    s.add_argument("--trailer", help="a line to end each commit message body with")
    s.add_argument("--pr-footer", help="a line to end each pull request description with")
    s.set_defaults(func=cmd_rename)


def _add_tier_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add the tier commands: tier, tiers and set-tier."""
    s = add(
        "naming",
        "check one repository name with the naming command and show the kind, tokens and placement",
    )
    s.add_argument("name", help="a repository name")
    s.set_defaults(func=cmd_naming)

    s = add(
        "tier",
        "say which tier (product or tooling) the repository containing a path is in",
    )
    s.add_argument("path", help="a file or folder; a linked worktree resolves to its clone")
    s.set_defaults(func=cmd_tier)

    s = add(
        "tiers",
        "list every repository on disk whose manifest entry records a tier",
    )
    s.set_defaults(func=cmd_tiers)

    s = add(
        "set-tier",
        "record a repository's tier in the manifest and commit it",
    )
    s.add_argument("repo")
    s.add_argument("tier", choices=TIERS)
    s.set_defaults(func=cmd_set_tier)


def _add_hooks_sync_command(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add hooks-sync."""
    s = add(
        "hooks-sync",
        "merge the shared hook registrations into every repo's .claude/settings.json",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, on each branch the repo takes")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.set_defaults(func=cmd_hooks_sync)


def _add_checks_sync_command(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add checks-sync."""
    s = add(
        "checks-sync",
        "give every repo the canonical code checks of its technologies and the commit hook that runs them",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, on each branch the repo takes")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.set_defaults(func=cmd_checks_sync)


def _add_versions_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add the versions commands."""
    s = add(
        "versions-resolve",
        "fill in the central version file from the registries, the AWS Lambda runtimes and the proofs; commit it",
    )
    s.add_argument("--dry-run", action="store_true", help="resolve and report, write nothing")
    s.set_defaults(func=cmd_versions_resolve)
    s = add(
        "versions-sync",
        "write the central version file into every repo: the copy and hook revs on the primary branch, "
        "the manifests, version files, workflows and locks as one pull request per product repo",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, and the doctor's version findings")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.add_argument("--pr-footer", help="a line to end each pull request body with")
    s.set_defaults(func=cmd_versions_sync)
    s = add("versions-update", "run versions-resolve, then versions-sync")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.add_argument("--pr-footer", help="a line to end each pull request body with")
    s.set_defaults(func=cmd_versions_update)
    s = add("versions-list", "print the central version file's Lambda families and entries")
    s.set_defaults(func=cmd_versions_list)
    s = add("versions-tools", "install the tools and language toolchains of the central version file on this machine")
    s.add_argument("--check", action="store_true", help="report what is out of date, install nothing")
    s.set_defaults(func=cmd_versions_tools)


def _add_tooling_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add tooling-sync and control-pointers."""
    s = add(
        "tooling-sync",
        "copy the control repo's shared tooling (tooling_sync.files) into every repo, so each is self-contained",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, on each branch the repo takes")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.set_defaults(func=cmd_tooling_sync)

    s = add(
        "control-pointers",
        "report every tracked line of a repo that points back to the control repo",
    )
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.set_defaults(func=cmd_control_pointers)


def _add_upkeep_commands(add: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Add the upkeep commands: agents-sync to commit."""
    s = add(
        "agents-sync",
        "write the shared AGENTS.md blocks into every repo",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, on each branch the repo takes")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument("--trailer", help="a line to end each commit message with")
    s.set_defaults(func=cmd_agents_sync)
    _add_hooks_sync_command(add)
    _add_checks_sync_command(add)

    s = add(
        "gitnexus-sync",
        "give every repo its GitNexus configuration, skills, re-index git hook and group membership",
    )
    s.add_argument("--check", action="store_true", help="report repos out of date, on each branch the repo takes")
    s.add_argument("--dry-run", action="store_true", help="--check, plus the action a write would take on each branch")
    s.add_argument("--repo", action="append", help="only this repo (repeatable)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.set_defaults(func=cmd_gitnexus_sync)

    s = add(
        "beads-fleet",
        "check the beads fleet list (repos.additional) against the repos",
    )
    s.add_argument("--fix", action="store_true", help="correct the list")
    s.set_defaults(func=cmd_beads_fleet)

    s = add(
        "beads-setup",
        "check every active repo's beads setup; set up the named repos or --all",
    )
    s.add_argument("repos", nargs="*", help="repos to set up")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument(
        "--all",
        action="store_true",
        help="set up every active repo with a gap",
    )
    s.add_argument(
        "--check",
        action="store_true",
        help="report the gaps, change nothing",
    )
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="list the repos it would set up",
    )
    s.add_argument("--trailer", help="a line to end each commit message body with")
    s.set_defaults(func=cmd_beads_setup)

    s = add(
        "environment",
        "check every active repo's development environment; --fix runs its setup task",
    )
    s.add_argument("repos", nargs="*", help="only these repos (default: all active)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.add_argument(
        "--fix",
        action="store_true",
        help="run the setup task of each repo with a gap",
    )
    s.set_defaults(func=cmd_environment)

    s = add(
        "python-names",
        "check every active Python repo's names and layout against the naming standard",
    )
    s.add_argument("repos", nargs="*", help="only these repos (default: all active)")
    s.add_argument("--space", help="only this app space (default: every app space)")
    s.set_defaults(func=cmd_python_names)

    s = add(
        "deprecated-prs",
        "report open pull requests in deprecated- repos",
    )
    s.add_argument("--fix", action="store_true", help="close them")
    s.set_defaults(func=cmd_deprecated_prs)

    s = add(
        "archive-due",
        "archive on GitHub every deprecated repo deprecation.archive_after_days (config) or more days "
        "after deprecated_on, "
        "keeping its record, and delete its local clone when no work exists only there",
    )
    s.add_argument("--dry-run", action="store_true", help="report what is due and what would be kept")
    s.set_defaults(func=cmd_archive_due)

    s = add(
        "doctor",
        "every health check as one report; --fix runs the repairs first",
    )
    s.add_argument(
        "--fix",
        action="store_true",
        help="run every repair (reconcile, agents-sync, beads-fleet, deprecated-prs, archive-due)",
    )
    s.set_defaults(func=cmd_doctor)

    s = add(
        "commit",
        "commit and push the steward's own files after a hand edit",
    )
    s.add_argument("--message", "-m", required=True, help="what changed")
    s.set_defaults(func=cmd_commit)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Returns:
        The exit status.

    """
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
        return int(args.func(args, cfg))
    except PolyrepoError as exc:
        if getattr(args, "json", False):
            sys.stdout.write(json.dumps({"error": str(exc)}) + "\n")
        else:
            sys.stderr.write(f"polyrepo: {exc}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
