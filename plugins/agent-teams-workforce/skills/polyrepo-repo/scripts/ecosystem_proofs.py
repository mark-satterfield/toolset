"""Proofs that the latest releases of one ecosystem install together, by that ecosystem's own resolver.

Each proof builds a scratch project in a temporary folder that declares every package of its
ecosystem the fleet's tier 1 manifests declare, runs the resolver, and reports each package that
resolved below its latest release. Python (`uv lock`) and npm (`npm install --package-lock-only`)
read the dependents' declared bounds to name the reason; Maven, NuGet, RubyGems, the Go module
proxy and crates.io report the resolved version. A resolver that fails raises `ProofError` with its
output: nothing is guessed. This module only reads and writes inside its temporary folder.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the ecosystems' resolvers with list argv
import tomllib
from typing import TYPE_CHECKING, Final

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

RESOLVE_TIMEOUT: Final = 1800
PROJECT_NAME: Final = "versions-proof"
GEM_SPEC: Final = re.compile(r"^ {4}([A-Za-z0-9_.-]+) \(([^)]+)\)$", re.MULTILINE)
OUTPUT_TAIL: Final = 2000


class ProofError(RuntimeError):
    """A resolver could not resolve the scratch project."""


@dataclasses.dataclass(frozen=True)
class Held:
    """A package that resolved below its latest release, and why."""

    name: str
    resolved: str
    rule: str
    reason: str


def run(argv: Sequence[str], cwd: Path) -> str:
    """Run one resolver command in the scratch folder.

    Returns:
        Its standard output.

    Raises:
        ProofError: when it cannot start or exits non-zero, with the end of its output.

    """
    try:
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv built by this module
            list(argv),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=RESOLVE_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"{' '.join(argv)} failed: {exc}"
        raise ProofError(msg) from exc
    if done.returncode != 0:
        msg = f"{' '.join(argv)} failed:\n{(done.stdout + done.stderr)[-OUTPUT_TAIL:]}"
        raise ProofError(msg)
    return done.stdout


def _below(resolved: str, latest: str) -> bool:
    try:
        return Version(resolved) < Version(latest)
    except InvalidVersion:
        return resolved != latest


# Python ---------------------------------------------------------------------------------------


def _lock_packages(lock: Mapping[str, object]) -> list[dict[str, object]]:
    packages: object = lock.get("package", [])
    return [p for p in packages if isinstance(p, dict)] if isinstance(packages, list) else []


def _requires_on(package: Mapping[str, object], name: str) -> list[str]:
    """List the specifiers a locked package declares on one dependency.

    Returns:
        The specifiers, from its `metadata.requires-dist`.

    """
    metadata: object = package.get("metadata")
    requires: object = metadata.get("requires-dist", []) if isinstance(metadata, dict) else []
    rows = [r for r in requires if isinstance(r, dict)] if isinstance(requires, list) else []
    return [str(r.get("specifier", "")) for r in rows if r.get("name") == name]


def _python_bound(packages: Sequence[Mapping[str, object]], name: str, latest: str) -> tuple[str, str] | None:
    """Find a dependent whose declared requirement on `name` excludes its latest release.

    Returns:
        (the requirement's specifier, the dependent named with its version), or None.

    """
    for package in packages:
        specifiers = [s for s in _requires_on(package, name) if not SpecifierSet(s).contains(latest)]
        if specifiers:
            return specifiers[0], f"{package.get('name')} {package.get('version')}"
    return None


def prove_python(
    folder: Path,
    requirements: Sequence[str],
    constraints: Sequence[str],
    requires_python: str,
    latest: Mapping[str, str],
) -> tuple[dict[str, str], list[Held]]:
    """Lock every tier 1 Python requirement together with `uv lock`.

    Returns:
        The locked version of each package, and each direct requirement held below its latest.

    Raises:
        ProofError: when `uv lock` fails or a requirement cannot be parsed.

    """
    try:
        names = {Requirement(r).name.lower() for r in requirements}
    except InvalidRequirement as exc:
        msg = f"unparsable requirement: {exc}"
        raise ProofError(msg) from exc
    lines = [
        "[project]",
        f'name = "{PROJECT_NAME}"',
        'version = "0"',
        f'requires-python = "{requires_python}"',
        f"dependencies = {json.dumps(sorted(requirements))}",
        "[tool.uv]",
        "package = false",
        f"constraint-dependencies = {json.dumps(sorted(constraints))}",
    ]
    (folder / "pyproject.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    run(["uv", "lock", "--upgrade", "--no-config"], folder)
    packages = _lock_packages(tomllib.loads((folder / "uv.lock").read_text(encoding="utf-8")))
    locked = {str(p.get("name")): str(p.get("version")) for p in packages}
    held = [_python_held(packages, n, locked[n], latest[n]) for n in sorted(names) if n in locked and n in latest]
    return locked, [h for h in held if h is not None]


def _python_held(packages: Sequence[Mapping[str, object]], name: str, resolved: str, latest: str) -> Held | None:
    if not _below(resolved, latest):
        return None
    try:
        bound = _python_bound(packages, name, latest)
    except InvalidSpecifier:
        bound = None
    if bound is None:
        return Held(name, resolved, f"<={resolved}", f"uv lock resolves {name} {resolved}, below {latest}")
    specifier, dependent = bound
    return Held(name, resolved, specifier, f"`{dependent}` requires `{name}{specifier}`")


# npm ------------------------------------------------------------------------------------------


def prove_npm(folder: Path, ranges: Mapping[str, str], latest: Mapping[str, str]) -> tuple[dict[str, str], list[Held]]:
    """Lock every tier 1 npm dependency together with `npm install --package-lock-only`.

    Returns:
        The locked version of each direct dependency, and each one held below its latest.

    """
    manifest = {"name": PROJECT_NAME, "version": "0.0.0", "private": True, "dependencies": dict(sorted(ranges.items()))}
    (folder / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    run(["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"], folder)
    lock: object = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))
    entries: object = lock.get("packages", {}) if isinstance(lock, dict) else {}
    packages = {str(k): v for k, v in entries.items() if isinstance(v, dict)} if isinstance(entries, dict) else {}
    locked = {n: str(packages.get(f"node_modules/{n}", {}).get("version", "")) for n in ranges}
    held = [_npm_held(packages, n, locked[n], latest[n]) for n in sorted(ranges) if n in latest and locked[n]]
    return locked, [h for h in held if h is not None]


def _npm_held(packages: Mapping[str, Mapping[str, object]], name: str, resolved: str, latest: str) -> Held | None:
    if resolved == latest:
        return None
    declared = [
        (key.rsplit("node_modules/", 1)[-1], str(table[name]))
        for key, entry in packages.items()
        if key
        for table in (entry.get("dependencies"), entry.get("peerDependencies"))
        if isinstance(table, dict) and name in table and str(table[name]) not in {"*", "latest"}
    ]
    if not declared:
        return Held(name, resolved, f"<={resolved}", f"npm resolves {name} {resolved}, below {latest}")
    dependent, spec = declared[0]
    return Held(name, resolved, spec, f"`{dependent}` requires `{name}@{spec}`")


# Java, .NET, Ruby, Go, Rust --------------------------------------------------------------------


def _held_from(resolved: Mapping[str, str], latest: Mapping[str, str], tool: str) -> list[Held]:
    return [
        Held(n, v, f"<={v}", f"{tool} resolves {n} {v}, below {latest[n]}")
        for n, v in sorted(resolved.items())
        if n in latest and _below(v, latest[n])
    ]


def prove_maven(folder: Path, latest: Mapping[str, str], java: str) -> list[Held]:
    """Resolve every Maven package at its latest release with `mvn dependency:resolve`.

    Maven has no lock file, so a project declares exact versions; the proof passes when they resolve.

    Returns:
        No held packages (a conflict fails the resolution instead).

    """
    deps = "".join(
        f"<dependency><groupId>{g}</groupId><artifactId>{a}</artifactId><version>{latest[f'{g}:{a}']}</version></dependency>"
        for g, _, a in (n.partition(":") for n in sorted(latest))
    )
    pom = (
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
        f"<groupId>proof</groupId><artifactId>{PROJECT_NAME}</artifactId><version>0</version>"
        f"<properties><maven.compiler.release>{java}</maven.compiler.release></properties>"
        f"<dependencies>{deps}</dependencies></project>"
    )
    (folder / "pom.xml").write_text(pom, encoding="utf-8")
    run(["mvn", "-q", "-B", "dependency:resolve"], folder)
    return []


def prove_nuget(folder: Path, latest: Mapping[str, str], framework: str) -> list[Held]:
    """Restore every NuGet package at `*` with `dotnet restore --use-lock-file`.

    Returns:
        The packages held below their latest release.

    """
    refs = "".join(f'<PackageReference Include="{n}" Version="*" />' for n in sorted(latest))
    project = (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        f"<TargetFramework>{framework}</TargetFramework></PropertyGroup><ItemGroup>{refs}</ItemGroup></Project>"
    )
    (folder / "proof.csproj").write_text(project, encoding="utf-8")
    run(["dotnet", "restore", "--use-lock-file", "--force-evaluate"], folder)
    lock: object = json.loads((folder / "packages.lock.json").read_text(encoding="utf-8"))
    targets: object = lock.get("dependencies", {}) if isinstance(lock, dict) else {}
    resolved = {
        str(name): str(entry.get("resolved"))
        for target in (targets.values() if isinstance(targets, dict) else [])
        if isinstance(target, dict)
        for name, entry in target.items()
        if isinstance(entry, dict) and entry.get("type") == "Direct"
    }
    return _held_from(resolved, latest, "dotnet restore")


def prove_rubygems(folder: Path, latest: Mapping[str, str]) -> list[Held]:
    """Lock every gem with no requirement with `bundle lock`.

    Returns:
        The gems held below their latest release.

    """
    gems = "".join(f'gem "{n}"\n' for n in sorted(latest))
    (folder / "Gemfile").write_text(f'source "https://rubygems.org"\n{gems}', encoding="utf-8")
    run(["bundle", "lock"], folder)
    specs = dict(GEM_SPEC.findall((folder / "Gemfile.lock").read_text(encoding="utf-8")))
    return _held_from({n: v for n, v in specs.items() if n in latest}, latest, "bundle lock")


def prove_go(folder: Path, latest: Mapping[str, str], go: str) -> list[Held]:
    """Require every Go module at `@latest` with `go get`, then `go mod tidy`.

    Returns:
        No held modules (a conflict fails `go get` instead).

    """
    (folder / "go.mod").write_text(f"module {PROJECT_NAME}\n\ngo {go}\n", encoding="utf-8")
    run(["go", "get", *(f"{m}@latest" for m in sorted(latest))], folder)
    return []


def prove_crates(folder: Path, latest: Mapping[str, str]) -> list[Held]:
    """Lock every crate at `*` with `cargo generate-lockfile`.

    Returns:
        The crates held below their latest release.

    """
    deps = "".join(f'"{n}" = "*"\n' for n in sorted(latest))
    manifest = f'[package]\nname = "{PROJECT_NAME}"\nversion = "0.0.0"\nedition = "2024"\n\n[dependencies]\n{deps}'
    (folder / "Cargo.toml").write_text(manifest, encoding="utf-8")
    (folder / "src").mkdir(exist_ok=True)
    (folder / "src" / "lib.rs").write_text("", encoding="utf-8")
    run(["cargo", "generate-lockfile"], folder)
    lock = tomllib.loads((folder / "Cargo.lock").read_text(encoding="utf-8"))
    rows = _lock_packages(lock)
    resolved = {str(r.get("name")): str(r.get("version")) for r in rows if r.get("name") in latest}
    return _held_from(resolved, latest, "cargo")
