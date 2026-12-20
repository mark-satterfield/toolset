"""Plan the Java, .NET, Ruby, Go and Rust files `versions-sync` writes, and their lock commands.

A family's files are written only in a repository that builds that family (its manifests say so):
no repository gets a `.java-version` it has no Java for. Java and .NET dependencies carry the newest
release read at sync time, because Maven has no lock file and a `.csproj` names exact versions;
Ruby, Go and Rust dependencies carry no version and their lock files hold it.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Final

import tomlkit
import version_sources as sources
from tomlkit.exceptions import TOMLKitError
from version_sources import VersionSourceError
from versions_spec import LambdaRuntimeFamily, VersionsSpec
from versions_sync import VersionsSyncError, change, read_text

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from checks_sync import FileChange
    from fleet_versions import RepoVersions

JAVA_VERSION_FILE: Final = ".java-version"
GLOBAL_JSON: Final = "global.json"
RUBY_VERSION_FILE: Final = ".ruby-version"
RUST_TOOLCHAIN: Final = "rust-toolchain.toml"
COMPILER_RELEASE: Final = re.compile(r"(<maven\.compiler\.release>)[^<]*(</maven\.compiler\.release>)")
POM_DEPENDENCY: Final = re.compile(
    r"(<dependency>\s*<groupId>(?P<g>[^<]+)</groupId>\s*<artifactId>(?P<a>[^<]+)</artifactId>\s*<version>)"
    r"[^<]*(</version>)",
)
GRADLE_TOOLCHAIN: Final = re.compile(r"(JavaLanguageVersion\.of\()\d+(\))")
GRADLE_DEPENDENCY: Final = re.compile(r"""(['"])(?P<g>[\w.-]+):(?P<a>[\w.-]+):[^'"$]+(['"])""")
TARGET_FRAMEWORK: Final = re.compile(r"(<TargetFramework>)[^<]*(</TargetFramework>)")
PACKAGE_REFERENCE: Final = re.compile(
    r"""(<PackageReference\s+Include=["'](?P<n>[^"']+)["']\s+Version=["'])[^"']*(["'])""",
)
GEM_LINE: Final = re.compile(
    r"""^(?P<gem>\s*gem\s+['"](?P<n>[^'"]+)['"])(?:\s*,\s*['"][^'"]*['"])*(?P<rest>.*)$""",
    re.MULTILINE,
)
GO_DIRECTIVE: Final = re.compile(r"^go\s+\S+$", re.MULTILINE)
ARCHITECTURE: Final = re.compile(r"Architecture\.(X86_64|ARM_64)")
RUST_TARGETS: Final[Mapping[str, str]] = {"X86_64": "x86_64-unknown-linux-gnu", "ARM_64": "aarch64-unknown-linux-gnu"}
CARGO_TABLES: Final = ("dependencies", "dev-dependencies", "build-dependencies")
CORRETTO: Final = "corretto"


def _family_version(spec: VersionsSpec, name: str) -> str:
    entry = spec.entry(name, "language")
    if entry is None or not entry.selected:
        msg = f"the central version file has no selected {name}; run versions-resolve"
        raise VersionsSyncError(msg)
    return entry.selected


def _latest(reader: Callable[[str], sources.Release], name: str) -> str:
    try:
        return reader(name).latest
    except VersionSourceError as exc:
        raise VersionsSyncError(str(exc)) from exc


def rewrite_pom(text: str, java: str) -> str:
    """Set a `pom.xml`'s compiler release and every dependency's version to its newest release.

    Returns:
        The new text.

    """
    text = COMPILER_RELEASE.sub(rf"\g<1>{java}\g<2>", text)
    return POM_DEPENDENCY.sub(lambda m: f"{m.group(1)}{_latest(sources.maven, f'{m["g"]}:{m["a"]}')}{m.group(4)}", text)


def rewrite_gradle(text: str, java: str) -> str:
    """Set a Gradle build's toolchain and every `group:artifact:version` to its newest release.

    Returns:
        The new text.

    """
    text = GRADLE_TOOLCHAIN.sub(rf"\g<1>{java}\g<2>", text)
    return GRADLE_DEPENDENCY.sub(
        lambda m: f"{m.group(1)}{m['g']}:{m['a']}:{_latest(sources.maven, f'{m["g"]}:{m["a"]}')}{m.group(4)}",
        text,
    )


def plan_java(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange | None]:
    """Plan `.java-version`, every `pom.xml` and every Gradle build.

    Returns:
        The changes.

    """
    java = _family_version(spec, "java")
    poms = [change(tree, f, rewrite_pom(read_text(tree, f) or "", java)) for f in repo.manifests("pom.xml")]
    builds = [*repo.manifests("build.gradle"), *repo.manifests("build.gradle.kts")]
    gradle = [change(tree, f, rewrite_gradle(read_text(tree, f) or "", java)) for f in builds]
    return [change(tree, JAVA_VERSION_FILE, f"{java}\n"), *poms, *gradle]


def plan_dotnet(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange | None]:
    """Plan `global.json` and every `.csproj`'s target framework and package versions.

    Returns:
        The changes.

    """
    sdk = _family_version(spec, "dotnet-sdk")
    framework = f"net{sdk.split('.', 1)[0]}.0"
    global_json = json.dumps({"sdk": {"version": sdk, "rollForward": "latestFeature"}}, indent=2) + "\n"

    def project(text: str) -> str:
        text = TARGET_FRAMEWORK.sub(rf"\g<1>{framework}\g<2>", text)
        return PACKAGE_REFERENCE.sub(lambda m: f"{m.group(1)}{_latest(sources.nuget, m['n'])}{m.group(3)}", text)

    projects = [change(tree, f, project(read_text(tree, f) or "")) for f in repo.manifests(".csproj")]
    return [change(tree, GLOBAL_JSON, global_json), *projects]


def plan_ruby(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange | None]:
    """Plan `.ruby-version` and every Gemfile's requirements.

    A gem's requirement is dropped unless its row is `latest-major` or `capped`, whose rule is kept.

    Returns:
        The changes.

    """
    ruby = _family_version(spec, "ruby")

    def gem(m: re.Match[str]) -> str:
        entry = spec.entry(m["n"], "rubygems")
        rule = f', "{entry.rule}"' if entry is not None and entry.rule else ""
        return f"{m['gem']}{rule}{m['rest']}"

    gemfiles = [change(tree, f, GEM_LINE.sub(gem, read_text(tree, f) or "")) for f in repo.manifests("Gemfile")]
    return [change(tree, RUBY_VERSION_FILE, f"{ruby}\n"), *gemfiles]


def rust_target(fleet: Mapping[str, Path]) -> str:
    """Read the Linux target of `shared-cdk-lib`'s `LAMBDA_ARCHITECTURE`.

    Returns:
        The Rust target triple.

    Raises:
        VersionsSyncError: when `shared-cdk-lib` or its architecture cannot be read.

    """
    path = fleet.get("shared-cdk-lib")
    text = read_text(path, "src/shared/cdk/runtime.py") if path is not None else None
    match = ARCHITECTURE.search(text or "")
    if match is None:
        msg = "cannot read LAMBDA_ARCHITECTURE from shared-cdk-lib's src/shared/cdk/runtime.py"
        raise VersionsSyncError(msg)
    return RUST_TARGETS[match.group(1)]


def rewrite_cargo(text: str) -> str:
    """Make every Cargo dependency `*`, keeping its other keys.

    Returns:
        The new text.

    Raises:
        VersionsSyncError: when the file is not TOML.

    """
    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        msg = f"Cargo.toml: {exc}"
        raise VersionsSyncError(msg) from exc
    tables = [doc.get(t) for t in CARGO_TABLES]
    for table in (t for t in tables if t is not None):
        for name in list(table):
            value = table[name]
            if isinstance(value, str):
                table[name] = "*"
            elif "version" in value:
                value["version"] = "*"
    return tomlkit.dumps(doc)


def plan_os_only(tree: Path, repo: RepoVersions, spec: VersionsSpec, target: str) -> list[FileChange | None]:
    """Plan Go's `go` directive, and Rust's `rust-toolchain.toml` and `Cargo.toml` requirements.

    Returns:
        The changes.

    """
    plans: list[FileChange | None] = []
    if repo.manifests("go.mod"):
        go = _family_version(spec, "go")
        plans += [
            change(tree, f, GO_DIRECTIVE.sub(f"go {go}", read_text(tree, f) or "")) for f in repo.manifests("go.mod")
        ]
    if repo.manifests("Cargo.toml"):
        toolchain = f'[toolchain]\nchannel = "stable"\ntargets = ["{target}"]\n'
        plans.append(change(tree, RUST_TOOLCHAIN, toolchain))
        plans += [change(tree, f, rewrite_cargo(read_text(tree, f) or "")) for f in repo.manifests("Cargo.toml")]
    return plans


def plan_families(fleet: Mapping[str, Path]) -> Callable[[Path, RepoVersions, VersionsSpec], list[FileChange]]:
    """Build the planner of the Java, .NET, Ruby, Go and Rust files, for `versions_sync.plan_part_b`.

    Returns:
        The planner.

    """

    def plan(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange]:
        planners: list[Callable[[], list[FileChange | None]]] = []
        if LambdaRuntimeFamily.JAVA in repo.families:
            planners.append(lambda: plan_java(tree, repo, spec))
        if LambdaRuntimeFamily.DOTNET in repo.families:
            planners.append(lambda: plan_dotnet(tree, repo, spec))
        if LambdaRuntimeFamily.RUBY in repo.families:
            planners.append(lambda: plan_ruby(tree, repo, spec))
        if LambdaRuntimeFamily.OS_ONLY in repo.families:
            target = rust_target(fleet) if repo.manifests("Cargo.toml") else ""
            planners.append(lambda: plan_os_only(tree, repo, spec, target))
        return [c for planner in planners for c in planner() if c is not None]

    return plan


def _folder(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else "."


def _each(repo: RepoVersions, marker: str, *argvs: list[str]) -> list[tuple[str, list[str]]]:
    return [(_folder(f), argv) for f in repo.manifests(marker) for argv in argvs]


def lock_commands(repo: RepoVersions, spec: VersionsSpec) -> list[tuple[str, list[str]]]:
    """Name the commands that regenerate the Java, .NET, Ruby, Go and Rust lock state.

    Returns:
        (repository-relative folder, argv) in order.

    """
    gradle_row = spec.entry("gradle", "tool")
    gradle = (gradle_row.selected if gradle_row else None) or ""
    bundler = spec.entry("bundler", "rubygems")
    return [
        *_each(repo, "gradlew", ["./gradlew", ":wrapper", "--gradle-version", gradle]),
        *_each(repo, "gradle.lockfile", ["./gradlew", "dependencies", "--write-locks"]),
        *_each(repo, "packages.lock.json", ["dotnet", "restore", "--use-lock-file", "--force-evaluate"]),
        *_each(
            repo,
            "Gemfile.lock",
            ["bundle", "update", "--all"],
            ["bundle", "update", f"--bundler={bundler.selected if bundler else ''}"],
        ),
        *_each(repo, "go.mod", ["go", "get", "-u", "./..."], ["go", "mod", "tidy"]),
        *_each(repo, "Cargo.lock", ["cargo", "update"]),
    ]
