"""The newest releases, read live from the package registries, GitHub and the language release lists.

Each lookup returns the newest stable release (or, for `prerelease`, the newest pre-release) and,
where the registry lists them, every release, so a `latest-major` rule can pick inside its range.
A lookup that fails raises `VersionSourceError` naming the source; nothing is guessed. The URLs
and fields are in the polyrepo-repo skill's `references/versions.md` ("Release and registry
endpoints"). This module only reads.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs gh, npm and uv with list argv, no shell
import tomllib
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

FETCH_TIMEOUT: Final = 60
COMMAND_TIMEOUT: Final = 180
USER_AGENT: Final = "polyrepo-versions-resolve"
PYPI_URL: Final = "https://pypi.org/pypi/{name}/json"
MAVEN_URL: Final = "https://repo1.maven.org/maven2/{group}/{artifact}/maven-metadata.xml"
NUGET_URL: Final = "https://api.nuget.org/v3-flatcontainer/{name}/index.json"
RUBYGEMS_URL: Final = "https://rubygems.org/api/v1/versions/{name}/latest.json"
GO_PROXY_URL: Final = "https://proxy.golang.org/{module}/@latest"
CRATES_URL: Final = "https://crates.io/api/v1/crates/{name}"
NODE_INDEX_URL: Final = "https://nodejs.org/dist/index.json"
DOTNET_INDEX_URL: Final = "https://builds.dotnet.microsoft.com/dotnet/release-metadata/releases-index.json"
GO_RELEASES_URL: Final = "https://go.dev/dl/?mode=json"
RUST_CHANNEL_URL: Final = "https://static.rust-lang.org/dist/channel-rust-stable.toml"
GRADLE_URL: Final = "https://services.gradle.org/versions/current"
MAVEN_VERSION: Final = re.compile(r"<version>([^<]+)</version>")
STABLE: Final = re.compile(r"^v?\d+(\.\d+)*$")
MAJOR_TAG: Final = re.compile(r"^v\d+$")
NUMBERS: Final = re.compile(r"\d+")
GO_PREFIX: Final = "go"
MODULE_UPPER: Final = re.compile(r"[A-Z]")


class VersionSourceError(RuntimeError):
    """A registry or release list could not be read, or holds no release of the name."""


@dataclasses.dataclass(frozen=True)
class Release:
    """The newest release of one name, and the releases a range rule can choose among."""

    latest: str
    versions: tuple[str, ...]


def version_key(version: str) -> tuple[int, ...]:
    """Order dotted versions numerically.

    Returns:
        The numbers in the version, as a tuple.

    """
    return tuple(int(n) for n in NUMBERS.findall(version))


def is_stable(version: str) -> bool:
    """Say whether a version is a plain release (no pre-release or build suffix).

    Returns:
        True for `1.2.3` or `v7`, False for `1.2.3rc1` or `2.0.0-beta.1`.

    """
    return bool(STABLE.match(version))


def _fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # ruff: ignore[suspicious-url-open-usage] - fixed https URLs
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:  # ruff: ignore[suspicious-url-open-usage] - fixed https URLs
            body: bytes = response.read()
    except OSError as exc:
        msg = f"cannot read {url}: {exc}"
        raise VersionSourceError(msg) from exc
    return body


def _json(url: str) -> object:
    try:
        parsed: object = json.loads(_fetch(url))
    except json.JSONDecodeError as exc:
        msg = f"{url}: not JSON: {exc}"
        raise VersionSourceError(msg) from exc
    return parsed


def _field(data: object, *path: str) -> object:
    value: object = data
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _command(argv: Sequence[str]) -> str:
    try:
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv built by this module
            list(argv),
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"{' '.join(argv)} failed: {exc}"
        raise VersionSourceError(msg) from exc
    if done.returncode != 0:
        msg = f"{' '.join(argv)} failed: {done.stderr.strip()[-500:]}"
        raise VersionSourceError(msg)
    return done.stdout


def _newest(versions: Sequence[str], what: str, *, prerelease: bool = False) -> Release:
    ordered = sorted({v for v in versions if prerelease or is_stable(v)}, key=version_key)
    if not ordered:
        msg = f"{what}: no {'pre-' if prerelease else 'stable '}release found"
        raise VersionSourceError(msg)
    return Release(ordered[-1], tuple(ordered))


def pypi(name: str, *, prerelease: bool = False) -> Release:
    """Read a PyPI project's releases.

    Returns:
        Its newest release and every release with files.

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    data = _json(PYPI_URL.format(name=urllib.parse.quote(name)))
    releases = _field(data, "releases")
    if not isinstance(releases, dict):
        msg = f"PyPI {name}: no releases"
        raise VersionSourceError(msg)
    live = [str(v) for v, files in releases.items() if isinstance(files, list) and files]
    return _newest(live, f"PyPI {name}", prerelease=prerelease)


def npm(name: str, *, prerelease: bool = False) -> Release:
    """Read an npm package's releases with `npm view`.

    Returns:
        Its `latest` dist-tag (or newest pre-release) and every release.

    """
    data: object = json.loads(_command(["npm", "view", name, "dist-tags", "versions", "--json"]))
    versions = _field(data, "versions")
    listed = [str(v) for v in versions] if isinstance(versions, list) else []
    latest = _field(data, "dist-tags", "latest")
    if prerelease or not isinstance(latest, str):
        return _newest(listed, f"npm {name}", prerelease=prerelease)
    return Release(latest, tuple(v for v in listed if is_stable(v)))


def maven(coordinate: str) -> Release:
    """Read a Maven Central artifact's newest stable version (`group:artifact`).

    Returns:
        Its newest stable `<version>` and every stable version.

    """
    group, _, artifact = coordinate.partition(":")
    body = _fetch(MAVEN_URL.format(group=group.replace(".", "/"), artifact=artifact)).decode("utf-8")
    return _newest(MAVEN_VERSION.findall(body), f"Maven Central {coordinate}")


def nuget(name: str, *, prerelease: bool = False) -> Release:
    """Read a NuGet package's versions.

    Returns:
        Its newest stable (or pre-release) version and every version.

    """
    versions = _field(_json(NUGET_URL.format(name=name.lower())), "versions")
    listed = [str(v) for v in versions] if isinstance(versions, list) else []
    return _newest(listed, f"NuGet {name}", prerelease=prerelease)


def rubygems(name: str) -> Release:
    """Read a gem's latest version.

    Returns:
        Its `version`.

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    version = _field(_json(RUBYGEMS_URL.format(name=name)), "version")
    if not isinstance(version, str):
        msg = f"RubyGems {name}: no version"
        raise VersionSourceError(msg)
    return Release(version, (version,))


def go_module(module: str) -> Release:
    """Read a Go module's latest version from the module proxy.

    Returns:
        Its `Version`.

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    escaped = MODULE_UPPER.sub(lambda m: "!" + m.group(0).lower(), module)
    version = _field(_json(GO_PROXY_URL.format(module=escaped)), "Version")
    if not isinstance(version, str):
        msg = f"Go module proxy {module}: no Version"
        raise VersionSourceError(msg)
    return Release(version, (version,))


def crate(name: str) -> Release:
    """Read a crate's newest stable version from crates.io.

    Returns:
        Its `max_stable_version`.

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    version = _field(_json(CRATES_URL.format(name=name)), "crate", "max_stable_version")
    if not isinstance(version, str):
        msg = f"crates.io {name}: no max_stable_version"
        raise VersionSourceError(msg)
    return Release(version, (version,))


def github_tags(repo: str) -> tuple[str, ...]:
    """List a GitHub repository's tag names with `gh api`.

    Returns:
        The tag names.

    """
    out = _command(["gh", "api", "--paginate", f"repos/{repo}/tags", "--jq", ".[].name"])
    return tuple(line for line in out.splitlines() if line)


def github_action(repo: str) -> Release:
    """Read the ref a workflow should use for an action: its newest major tag, else its newest release tag.

    Returns:
        The ref (for example `v7`, or `v10.4.2` for an action that publishes no major tag).

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    tags = github_tags(repo)
    majors = sorted((t for t in tags if MAJOR_TAG.match(t)), key=version_key)
    releases = sorted((t for t in tags if is_stable(t)), key=version_key)
    if not releases:
        msg = f"GitHub {repo}: no release tag"
        raise VersionSourceError(msg)
    newest_release = releases[-1]
    if majors and version_key(majors[-1])[0] == version_key(newest_release)[0]:
        return Release(majors[-1], tuple(releases))
    return Release(newest_release, tuple(releases))


def hook_repo(url: str) -> Release:
    """Read a pre-commit hook repository's newest release tag.

    Returns:
        The tag.

    """
    path = urllib.parse.urlparse(url).path.strip("/").removesuffix(".git")
    return _newest(github_tags(path), f"GitHub {path}")


def node_lts() -> Release:
    """Read the newest Node.js release of an LTS line.

    Returns:
        Its version without the `v`.

    """
    index = _json(NODE_INDEX_URL)
    rows = [r for r in index if isinstance(r, dict) and r.get("lts")] if isinstance(index, list) else []
    versions = [str(r["version"]).removeprefix("v") for r in rows if isinstance(r.get("version"), str)]
    return _newest(versions, "Node.js LTS")


def python() -> Release:
    """Read the newest stable CPython uv can install.

    Returns:
        Its version.

    """
    data: object = json.loads(_command(["uv", "python", "list", "--only-downloads", "--output-format", "json"]))
    rows = [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    versions = [str(r["version"]) for r in rows if r.get("implementation") == "cpython"]
    return _newest(versions, "CPython")


def dotnet_sdk(channel: str | None = None) -> Release:
    """Read the newest .NET SDK, of one channel (`10.0`) or of the newest channel.

    Returns:
        The SDK version.

    """
    index = _field(_json(DOTNET_INDEX_URL), "releases-index")
    rows = [r for r in index if isinstance(r, dict)] if isinstance(index, list) else []
    chosen = [r for r in rows if channel is None or r.get("channel-version") == channel]
    sdks = [str(r["latest-sdk"]) for r in chosen if isinstance(r.get("latest-sdk"), str)]
    return _newest(sdks, f".NET SDK {channel or ''}".strip())


def go_release() -> Release:
    """Read the newest stable Go release.

    Returns:
        Its version without `go` (for example `1.27.5`).

    """
    rows = _json(GO_RELEASES_URL)
    stable = [r for r in rows if isinstance(r, dict) and r.get("stable")] if isinstance(rows, list) else []
    versions = [str(r["version"]).removeprefix(GO_PREFIX) for r in stable if isinstance(r.get("version"), str)]
    return _newest(versions, "Go")


def rust_release() -> Release:
    """Read the stable Rust channel's version.

    Returns:
        The version (for example `1.100.1`).

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    try:
        channel = tomllib.loads(_fetch(RUST_CHANNEL_URL).decode("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        msg = f"{RUST_CHANNEL_URL}: {exc}"
        raise VersionSourceError(msg) from exc
    version = _field(channel, "pkg", "rust", "version")
    if not isinstance(version, str):
        msg = f"{RUST_CHANNEL_URL}: no [pkg.rust] version"
        raise VersionSourceError(msg)
    return Release(version.split(" ", 1)[0], (version.split(" ", 1)[0],))


def gradle() -> Release:
    """Read the current Gradle release.

    Returns:
        Its version.

    Raises:
        VersionSourceError: when the source holds no usable release.

    """
    version = _field(_json(GRADLE_URL), "version")
    if not isinstance(version, str):
        msg = f"{GRADLE_URL}: no version"
        raise VersionSourceError(msg)
    return Release(version, (version,))


def lookup(source: str, *, prerelease: bool = False) -> Release:
    """Read a release by a `<registry>:<name>` source, as an entry's `lookup` column names it.

    Registries: `pypi`, `npm`, `maven`, `nuget`, `rubygems`, `go-module`, `crates`, `github`
    (newest release tag of a repository), `gradle`.

    Returns:
        The release.

    Raises:
        VersionSourceError: for an unknown registry.

    """
    registry, _, name = source.partition(":")
    readers: dict[str, Callable[[str], Release]] = {
        "pypi": lambda n: pypi(n, prerelease=prerelease),
        "npm": lambda n: npm(n, prerelease=prerelease),
        "maven": maven,
        "nuget": lambda n: nuget(n, prerelease=prerelease),
        "rubygems": rubygems,
        "go-module": go_module,
        "crates": crate,
        "github": lambda n: _newest(github_tags(n), f"GitHub {n}"),
        "gradle": lambda _n: gradle(),
    }
    reader = readers.get(registry)
    if reader is None:
        msg = f"unknown lookup registry {registry!r} in {source!r}"
        raise VersionSourceError(msg)
    return reader(name)
