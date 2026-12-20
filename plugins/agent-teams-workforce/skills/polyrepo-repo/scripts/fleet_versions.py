"""What each repository of the fleet declares: its packages, actions, hook repositories and Lambda families.

Only tracked files are read (`git ls-files`), so an untracked folder or an installed `node_modules`
never counts. A repository's ecosystems come from its manifests: `pyproject.toml`, `package.json`,
`pom.xml`, `build.gradle(.kts)`, `*.csproj`, `Gemfile`, `go.mod`, `Cargo.toml`. This module only reads;
`versions_resolve.py` and `versions_sync.py` use what it finds.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs git with a list argv, no shell
import tomllib
from typing import TYPE_CHECKING, Final

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from versions_spec import LambdaRuntimeFamily

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

GIT_TIMEOUT: Final = 120
REQUIREMENT_NAME: Final = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
USES_LINE: Final = re.compile(r"^\s*(?:-\s*)?uses:\s*['\"]?(?P<action>[^@\s'\"#]+)@(?P<ref>[^\s'\"#]+)")
WORKFLOW_PREFIX: Final = ".github/workflows/"
WORKFLOW_SUFFIXES: Final = (".yml", ".yaml")
PRE_COMMIT_FILE: Final = ".pre-commit-config.yaml"
LOCAL_ACTION_PREFIXES: Final = ("./", "docker://")
ACTION_REPO_PARTS: Final = 2
SKIPPED_PARTS: Final = frozenset({"node_modules", ".venv", "cdk.out"})
PEP503_SEPARATORS: Final = re.compile(r"[-_.]+")
PYPROJECT_TABLES: Final = ("dependencies",)
NPM_TABLES: Final = ("dependencies", "devDependencies", "optionalDependencies")
POM_DEPENDENCY: Final = re.compile(r"<dependency>\s*<groupId>([^<]+)</groupId>\s*<artifactId>([^<]+)</artifactId>")
GRADLE_DEPENDENCY: Final = re.compile(r"""['"]([\w.-]+):([\w.-]+):[^'"]*['"]""")
CSPROJ_PACKAGE: Final = re.compile(r"""<PackageReference\s+Include=["']([^"']+)["']""")
GEMFILE_GEM: Final = re.compile(r"""^\s*gem\s+['"]([^'"]+)['"]""", re.MULTILINE)
GO_REQUIRE: Final = re.compile(r"^\s*(?:require\s+)?([\w.-]+\.[\w./-]+)\s+v\S+", re.MULTILINE)
CARGO_TABLES: Final = ("dependencies", "dev-dependencies", "build-dependencies")
MANIFEST_ECOSYSTEMS: Final[tuple[tuple[str, str, LambdaRuntimeFamily], ...]] = (
    ("pyproject.toml", "pypi", LambdaRuntimeFamily.PYTHON),
    ("package.json", "npm", LambdaRuntimeFamily.NODEJS),
    ("pom.xml", "maven", LambdaRuntimeFamily.JAVA),
    ("build.gradle", "maven", LambdaRuntimeFamily.JAVA),
    ("build.gradle.kts", "maven", LambdaRuntimeFamily.JAVA),
    (".csproj", "nuget", LambdaRuntimeFamily.DOTNET),
    ("Gemfile", "rubygems", LambdaRuntimeFamily.RUBY),
    ("go.mod", "go-module", LambdaRuntimeFamily.OS_ONLY),
    ("Cargo.toml", "crates", LambdaRuntimeFamily.OS_ONLY),
)


class FleetScanError(RuntimeError):
    """A repository's tracked files cannot be listed, or one of its manifests cannot be parsed."""


@dataclasses.dataclass(frozen=True)
class RepoVersions:
    """What one repository declares."""

    name: str
    path: Path
    tier: str
    files: tuple[str, ...]
    ecosystems: frozenset[str]
    families: frozenset[LambdaRuntimeFamily]
    pypi: Mapping[str, str]
    npm: Mapping[str, str]
    actions: Mapping[str, frozenset[str]]
    hook_repos: Mapping[str, str]
    other: Mapping[str, frozenset[str]]

    def manifests(self, filename: str) -> tuple[str, ...]:
        """List the tracked files with this name (or, for `.csproj`, this suffix).

        Returns:
            Repository-relative paths.

        """
        suffix = filename.startswith(".") and filename.count(".") == 1
        return tuple(f for f in self.files if f.rsplit("/", 1)[-1] == filename or (suffix and f.endswith(filename)))


def normalize(name: str) -> str:
    """Normalize a Python distribution name (PEP 503).

    Returns:
        The lower-case name with runs of `-`, `_` and `.` made one `-`.

    """
    return PEP503_SEPARATORS.sub("-", name).lower()


def tracked_files(path: Path) -> tuple[str, ...]:
    """List a repository's tracked files outside installed or generated folders.

    Returns:
        Repository-relative paths.

    Raises:
        FleetScanError: when git cannot list them.

    """
    try:
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed git argv
            ["git", "-C", str(path), "ls-files", "-z"],  # ruff: ignore[start-process-with-partial-path] - git from PATH, as every polyrepo command
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"{path}: git ls-files failed: {exc}"
        raise FleetScanError(msg) from exc
    if done.returncode != 0:
        msg = f"{path}: git ls-files failed: {done.stderr.strip()}"
        raise FleetScanError(msg)
    return tuple(f for f in done.stdout.split("\0") if f and not SKIPPED_PARTS.intersection(f.split("/")))


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"{path}: {exc}"
        raise FleetScanError(msg) from exc


def requirement_name(requirement: str) -> str | None:
    """Read the distribution name a requirement string starts with.

    Returns:
        The normalized name, or None when the string names none.

    """
    match = REQUIREMENT_NAME.match(requirement)
    return normalize(match.group(1)) if match else None


def _pyproject_requirements(path: Path) -> dict[str, str]:
    try:
        data = tomllib.loads(_read(path))
    except tomllib.TOMLDecodeError as exc:
        msg = f"{path}: {exc}"
        raise FleetScanError(msg) from exc
    project: object = data.get("project", {})
    groups: object = data.get("dependency-groups", {})
    lists: list[object] = []
    if isinstance(project, dict):
        lists.append(project.get("dependencies", []))
        optional: object = project.get("optional-dependencies", {})
        lists.extend(optional.values() if isinstance(optional, dict) else [])
    lists.extend(groups.values() if isinstance(groups, dict) else [])
    requirements = [r for group in lists if isinstance(group, list) for r in group if isinstance(r, str)]
    return {name: r for r in requirements if (name := requirement_name(r)) is not None}


def _npm_requirements(path: Path) -> dict[str, str]:
    try:
        data: object = json.loads(_read(path))
    except json.JSONDecodeError as exc:
        msg = f"{path}: {exc}"
        raise FleetScanError(msg) from exc
    if not isinstance(data, dict):
        return {}
    tables = [data.get(t) for t in NPM_TABLES]
    return {str(k): str(v) for table in tables if isinstance(table, dict) for k, v in table.items()}


def _workflow_actions(path: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    matches = [USES_LINE.match(line) for line in _read(path).splitlines() if not line.lstrip().startswith("#")]
    for m in (m for m in matches if m is not None and not m.group("action").startswith(LOCAL_ACTION_PREFIXES)):
        repo = "/".join(m.group("action").split("/")[:ACTION_REPO_PARTS])
        found.setdefault(repo, set()).add(m.group("ref"))
    return found


def _hook_repos(path: Path) -> dict[str, str]:
    try:
        data: object = YAML(typ="safe").load(_read(path))
    except YAMLError as exc:
        msg = f"{path}: {exc}"
        raise FleetScanError(msg) from exc
    repos: object = data.get("repos") if isinstance(data, dict) else None
    items = [r for r in repos if isinstance(r, dict)] if isinstance(repos, list) else []
    return {
        str(r["repo"]): str(r.get("rev", ""))
        for r in items
        if isinstance(r.get("repo"), str) and str(r["repo"]).startswith("https://")
    }


def _cargo_names(path: Path) -> set[str]:
    try:
        data = tomllib.loads(_read(path))
    except tomllib.TOMLDecodeError as exc:
        msg = f"{path}: {exc}"
        raise FleetScanError(msg) from exc
    tables = [data.get(t) for t in CARGO_TABLES]
    return {str(k) for table in tables if isinstance(table, dict) for k in table}


def _pattern_names(path: Path, pattern: re.Pattern[str]) -> set[str]:
    return {":".join(m.groups()) for m in pattern.finditer(_read(path))}


def _other_packages(path: Path, files: Iterable[str]) -> dict[str, frozenset[str]]:
    """Read the package names a repository's Java, .NET, Ruby, Go and Rust manifests declare.

    Returns:
        The names by ecosystem; Maven names are `group:artifact`.

    """
    readers: tuple[tuple[str, str, Callable[[Path], set[str]]], ...] = (
        ("pom.xml", "maven", lambda f: _pattern_names(f, POM_DEPENDENCY)),
        ("build.gradle", "maven", lambda f: _pattern_names(f, GRADLE_DEPENDENCY)),
        ("build.gradle.kts", "maven", lambda f: _pattern_names(f, GRADLE_DEPENDENCY)),
        (".csproj", "nuget", lambda f: _pattern_names(f, CSPROJ_PACKAGE)),
        ("Gemfile", "rubygems", lambda f: _pattern_names(f, GEMFILE_GEM)),
        ("go.mod", "go-module", lambda f: _pattern_names(f, GO_REQUIRE)),
        ("Cargo.toml", "crates", _cargo_names),
    )
    found: dict[str, set[str]] = {}
    for marker, ecosystem, reader in readers:
        names = [reader(path / f) for f in files if f.endswith(marker)]
        found.setdefault(ecosystem, set()).update(*names)
    return {eco: frozenset(names) for eco, names in found.items() if names}


def _merge[T](parts: Iterable[Mapping[str, T]]) -> dict[str, T]:
    merged: dict[str, T] = {}
    for part in parts:
        merged.update(part)
    return merged


def scan_repo(name: str, path: Path, tier: str) -> RepoVersions:
    """Read what one repository declares.

    Returns:
        The repository's declarations.

    """
    files = tracked_files(path)
    ecosystems = {eco for f in files for marker, eco, _ in MANIFEST_ECOSYSTEMS if f.endswith(marker)}
    families = {fam for f in files for marker, _, fam in MANIFEST_ECOSYSTEMS if f.endswith(marker)}
    workflows = [f for f in files if f.startswith(WORKFLOW_PREFIX) and f.endswith(WORKFLOW_SUFFIXES)]
    action_maps = [_workflow_actions(path / f) for f in workflows]
    actions: dict[str, set[str]] = {}
    for found in action_maps:
        for repo, refs in found.items():
            actions.setdefault(repo, set()).update(refs)
    return RepoVersions(
        name=name,
        path=path,
        tier=tier,
        files=files,
        ecosystems=frozenset(ecosystems),
        families=frozenset(families),
        pypi=_merge(_pyproject_requirements(path / f) for f in files if f.endswith("pyproject.toml")),
        npm=_merge(_npm_requirements(path / f) for f in files if f.endswith("package.json")),
        actions={repo: frozenset(refs) for repo, refs in actions.items()},
        hook_repos=_merge(_hook_repos(path / f) for f in files if f.rsplit("/", 1)[-1] == PRE_COMMIT_FILE),
        other=_other_packages(path, files),
    )
