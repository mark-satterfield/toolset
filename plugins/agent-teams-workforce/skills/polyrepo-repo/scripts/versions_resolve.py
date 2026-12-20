"""`polyrepo versions-resolve`: fill in the central version file from the registries, AWS and the proofs.

Steps, as the design orders them:

1. Rows for the actions and hook repositories the fleet uses that the file does not list yet.
2. Each Lambda runtime family's `supported`, `ga`, `preview`, `deprecated` and `upcoming`.
3. The Python proof (`uv lock` of every tier 1 requirement at its rule), which may add
   `origin: resolver` caps, then each family's `selected` from that lock's `aws-cdk-lib`.
4. The npm proof, then the proofs of the other ecosystems a tier 1 repository uses.
5. Every row's `latest`, `selected`, `syntax` and `resolved_at`; resolver caps no longer needed go.

Any failure stops the run with its error; the file is written only after every step succeeded.
`polyrepo.py` commits and pushes the written file.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import datetime as dt
import fnmatch
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs uv with a list argv, no shell
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final

import ecosystem_proofs as proofs
import version_sources as sources
from lambda_runtimes import FamilyRuntimes, LambdaRuntimesError, cdk_runtimes, read_runtimes, select_runtime
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from version_sources import Release, VersionSourceError
from versions_spec import Entry, Kind, LambdaRuntimeFamily, VersionsSpec, check_document

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from fleet_versions import RepoVersions

PRODUCT: Final = "product"
LOOKUP_WORKERS: Final = 16
CDK_LIB: Final = "aws-cdk-lib"
EXPO: Final = "expo"
NPM_LOCAL_PREFIXES: Final = ("file:", "link:", "workspace:", "git", "http", "npm:")
NUMBERS: Final = re.compile(r"\d+")
COMMAND_TIMEOUT: Final = 900
LANGUAGE_FAMILY: Final[Mapping[str, LambdaRuntimeFamily]] = {
    "python": LambdaRuntimeFamily.PYTHON,
    "node": LambdaRuntimeFamily.NODEJS,
    "java": LambdaRuntimeFamily.JAVA,
    "dotnet-sdk": LambdaRuntimeFamily.DOTNET,
    "ruby": LambdaRuntimeFamily.RUBY,
}
OTHER_ECOSYSTEMS: Final = ("maven", "nuget", "rubygems", "go-module", "crates")


class VersionsResolveError(RuntimeError):
    """A step of the resolver failed; the file was not written."""


@dataclasses.dataclass(frozen=True)
class Resolution:
    """What one run found and changed."""

    added_rows: tuple[str, ...]
    caps: tuple[str, ...]
    removed_caps: tuple[str, ...]
    selected_runtimes: Mapping[str, str]
    skipped_proofs: tuple[str, ...]


def _now() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def runtime_language_version(identifier: str, family: LambdaRuntimeFamily) -> str:
    """Name the language version a Lambda runtime runs.

    Returns:
        `3.14` for `python3.14`, `24` for `nodejs24.x`, `25` for `java25` or `java25.al2023`, `10` for
        `dotnet10`, `4.0` for `ruby4.0`, and the Amazon Linux year for `provided.al2023`.

    """
    numbers = NUMBERS.findall(identifier.split(".al", 1)[0] if family is LambdaRuntimeFamily.JAVA else identifier)
    keep = 2 if family in {LambdaRuntimeFamily.PYTHON, LambdaRuntimeFamily.RUBY} else 1
    return ".".join(numbers[:keep])


def _major_minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def _major(version: str) -> str:
    return version.split(".", 1)[0]


def _own_library(spec: VersionsSpec, name: str) -> bool:
    patterns = [e.name.lower() for e in spec.entries if e.kind is Kind.OWN_LIBRARY]
    return any(fnmatch.fnmatch(name.lower(), p) for p in patterns)


def _gather(jobs: Mapping[str, Callable[[], Release]]) -> dict[str, Release]:
    """Run every lookup in parallel; fail with every error when any lookup fails.

    Returns:
        The release of each key.

    Raises:
        VersionsResolveError: listing each lookup that failed.

    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=LOOKUP_WORKERS) as pool:
        futures = {key: pool.submit(job) for key, job in jobs.items()}
    found: dict[str, Release] = {}
    errors: list[str] = []
    for key, future in futures.items():
        try:
            found[key] = future.result()
        except VersionSourceError as exc:
            errors.append(f"{key}: {exc}")
    if errors:
        raise VersionsResolveError("lookups failed:\n  " + "\n  ".join(errors))
    return found


# 1. fleet rows --------------------------------------------------------------------------------


def _add_fleet_rows(doc: CommentedMap, spec: VersionsSpec, repos: Sequence[RepoVersions]) -> list[str]:
    """Add a `latest` row for every action and hook repository the fleet uses that the file does not list.

    Returns:
        The names added.

    """
    actions = sorted({a for r in repos for a in r.actions} - {e.name for e in spec.entries})
    hooks = sorted({h for r in repos for h in r.hook_repos} - {e.name for e in spec.entries})
    rows = [("github-action", a) for a in actions] + [("pre-commit-repo", h) for h in hooks]
    entries = doc["entries"]
    for ecosystem, name in rows:
        entries.append(CommentedMap([("name", name), ("ecosystem", ecosystem), ("kind", Kind.LATEST.value)]))
    return [name for _, name in rows]


# 2. Lambda runtimes ---------------------------------------------------------------------------


def _family_row(doc: CommentedMap, family: LambdaRuntimeFamily) -> CommentedMap:
    rows = [r for r in doc["constraints"] if isinstance(r, CommentedMap) and r.get("family") == family.value]
    return rows[0]


def _write_family(row: CommentedMap, info: FamilyRuntimes, now: str) -> None:
    supported = CommentedSeq(
        CommentedMap([
            ("id", r.identifier),
            ("deprecation", r.deprecation),
            ("block_create", r.block_create),
            ("block_update", r.block_update),
        ])
        for r in info.supported
    )
    for r in supported:
        r.fa.set_flow_style()
    row["supported"] = supported
    row["ga"] = info.ga
    row["preview"] = CommentedSeq(info.preview)
    row["deprecated"] = CommentedSeq(info.deprecated)
    row["upcoming"] = CommentedSeq(CommentedMap([("name", n), ("month", m)]) for n, m in info.upcoming)
    for item in row["upcoming"]:
        item.fa.set_flow_style()
    for key in ("preview", "deprecated"):
        row[key].fa.set_flow_style()
    row["resolved_at"] = now


# 3. Python proof -------------------------------------------------------------------------------


def _python_requirements(spec: VersionsSpec, repos: Sequence[RepoVersions]) -> list[str]:
    """Collect every tier 1 Python requirement, written with its row's rule.

    Returns:
        One requirement per distribution, with the union of the extras the fleet asks for.

    Raises:
        VersionsResolveError: when a requirement cannot be parsed.

    """
    extras: dict[str, set[str]] = {}
    for text in (t for r in repos if r.tier == PRODUCT for t in r.pypi.values()):
        try:
            parsed = Requirement(text)
        except InvalidRequirement as exc:
            msg = f"unparsable requirement {text!r}: {exc}"
            raise VersionsResolveError(msg) from exc
        extras.setdefault(parsed.name.lower(), set()).update(parsed.extras)
    names = sorted(n for n in extras if not _own_library(spec, n))
    return [_python_requirement(spec.entry(n, "pypi"), n, extras[n]) for n in names]


def _python_requirement(entry: Entry | None, name: str, extras: set[str]) -> str:
    extra = f"[{','.join(sorted(extras))}]" if extras else ""
    rule = entry.rule if entry is not None and entry.kind is Kind.LATEST_MAJOR else ""
    return f"{name}{extra}{rule or ''}"


def _python_constraints(spec: VersionsSpec) -> list[str]:
    owner_caps = [e for e in spec.entries if e.ecosystem == "pypi" and e.kind is Kind.CAPPED and e.origin == "owner"]
    return [f"{e.name}{e.rule}" for e in owner_caps if e.rule]


def _run(argv: Sequence[str]) -> None:
    try:
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed uv argv built here
            list(argv),
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"{' '.join(argv)} failed: {exc}"
        raise VersionsResolveError(msg) from exc
    if done.returncode != 0:
        msg = f"{' '.join(argv)} failed: {done.stderr.strip()[-1000:]}"
        raise VersionsResolveError(msg)


def _cdk_names(folder: Path, version: str) -> tuple[frozenset[str], str]:
    """Install the proof's `aws-cdk-lib` in its own environment and read its runtime constants.

    Returns:
        The runtime identifiers it has constants for, and `Runtime.NODEJS_LATEST`'s identifier.

    Raises:
        VersionsResolveError: when the environment cannot be built or read.

    """
    env = folder / "cdk-env"
    _run(["uv", "venv", "--quiet", "--no-config", str(env)])
    _run(["uv", "pip", "install", "--quiet", "--no-config", "--python", str(env), f"{CDK_LIB}=={version}"])
    try:
        return cdk_runtimes(env / "bin" / "python")
    except LambdaRuntimesError as exc:
        raise VersionsResolveError(str(exc)) from exc


# 4. npm and the other ecosystems ---------------------------------------------------------------


def _npm_ranges(spec: VersionsSpec, repos: Sequence[RepoVersions]) -> dict[str, str]:
    """Collect every tier 1 npm dependency with its row's range; Expo apps are left to `expo install`.

    Returns:
        The range of each package.

    """
    apps = [r for r in repos if r.tier == PRODUCT and EXPO not in r.npm]
    names = sorted({n for r in apps for n, v in r.npm.items() if not v.startswith(NPM_LOCAL_PREFIXES)})
    return {n: _npm_range(spec.entry(n, "npm")) for n in names}


def _npm_range(entry: Entry | None) -> str:
    if entry is not None and entry.kind in {Kind.LATEST_MAJOR, Kind.CAPPED} and entry.rule:
        return entry.rule
    return "*"


def _other_proofs(
    folder: Path,
    repos: Sequence[RepoVersions],
    runtimes: Mapping[LambdaRuntimeFamily, str],
    languages: Mapping[str, str],
) -> tuple[list[tuple[str, proofs.Held]], list[str]]:
    """Run the proof of each other ecosystem a tier 1 repository uses.

    Returns:
        The held packages, and the ecosystems skipped because no repository uses them.

    """
    held: list[tuple[str, proofs.Held]] = []
    skipped: list[str] = []
    readers: Mapping[str, Callable[[str], Release]] = {
        "maven": sources.maven,
        "nuget": sources.nuget,
        "rubygems": sources.rubygems,
        "go-module": sources.go_module,
        "crates": sources.crate,
    }
    for ecosystem in OTHER_ECOSYSTEMS:
        names = sorted({n for r in repos if r.tier == PRODUCT for n in r.other.get(ecosystem, frozenset())})
        if not names:
            skipped.append(ecosystem)
            continue
        latest = {n: r.latest for n, r in _gather({n: _bind(readers[ecosystem], n) for n in names}).items()}
        held.extend((ecosystem, h) for h in _prove_other(folder / ecosystem, ecosystem, latest, runtimes, languages))
    return held, skipped


def _bind(reader: Callable[[str], Release], name: str) -> Callable[[], Release]:
    return lambda: reader(name)


def _prove_other(
    folder: Path,
    ecosystem: str,
    latest: Mapping[str, str],
    runtimes: Mapping[LambdaRuntimeFamily, str],
    languages: Mapping[str, str],
) -> list[proofs.Held]:
    folder.mkdir()
    java = runtime_language_version(runtimes[LambdaRuntimeFamily.JAVA], LambdaRuntimeFamily.JAVA)
    dotnet = runtime_language_version(runtimes[LambdaRuntimeFamily.DOTNET], LambdaRuntimeFamily.DOTNET)
    runners: Mapping[str, Callable[[], list[proofs.Held]]] = {
        "maven": lambda: proofs.prove_maven(folder, latest, java),
        "nuget": lambda: proofs.prove_nuget(folder, latest, f"net{dotnet}.0"),
        "rubygems": lambda: proofs.prove_rubygems(folder, latest),
        "go-module": lambda: proofs.prove_go(folder, latest, languages["go"]),
        "crates": lambda: proofs.prove_crates(folder, latest),
    }
    try:
        return runners[ecosystem]()
    except proofs.ProofError as exc:
        raise VersionsResolveError(str(exc)) from exc


# 5. caps and rows ------------------------------------------------------------------------------


def _write_caps(doc: CommentedMap, held: Iterable[tuple[str, proofs.Held]]) -> tuple[list[str], list[str]]:
    """Replace the resolver's caps with the ones this run proved; an owner's row is never replaced.

    Returns:
        The caps written and the resolver caps removed.

    """
    entries: CommentedSeq = doc["entries"]
    wanted = {(eco, h.name): h for eco, h in held}
    owner = {(str(r["name"]), str(r["ecosystem"])) for r in entries if r.get("origin", "owner") == "owner"}
    old = [r for r in entries if r.get("origin") == "resolver" and r.get("kind") == Kind.CAPPED.value]
    removed = [str(r["name"]) for r in old if (str(r["ecosystem"]), str(r["name"])) not in wanted]
    for row in old:
        entries.remove(row)
    written = [(eco, h) for (eco, _), h in wanted.items() if (h.name, eco) not in owner]
    for eco, h in written:
        entries.append(
            CommentedMap([
                ("name", h.name),
                ("ecosystem", eco),
                ("kind", Kind.CAPPED.value),
                ("rule", h.rule),
                ("reason", h.reason),
                ("origin", "resolver"),
            ]),
        )
    return [f"{h.name}{h.rule} ({h.reason})" for _, h in written], removed


@dataclasses.dataclass(frozen=True)
class _Context:
    """What the row resolution reads besides the registries."""

    runtimes: Mapping[LambdaRuntimeFamily, str]
    ga: Mapping[LambdaRuntimeFamily, str]
    locked: Mapping[str, Mapping[str, str]]
    control_root: Path


def _language_jobs(ctx: _Context) -> dict[str, Callable[[], Release]]:
    def fixed(version: str) -> Callable[[], Release]:
        return lambda: Release(version, (version,))

    def ga_of(family: LambdaRuntimeFamily) -> str:
        return runtime_language_version(ctx.ga[family], family)

    def selected_of(family: LambdaRuntimeFamily) -> str:
        return runtime_language_version(ctx.runtimes[family], family)

    return {
        "python": sources.python,
        "python-tooling": sources.python,
        "node": sources.node_lts,
        "node-tooling": sources.node_lts,
        "java": fixed(ga_of(LambdaRuntimeFamily.JAVA)),
        "dotnet-sdk": sources.dotnet_sdk,
        "dotnet-sdk/selected": lambda: sources.dotnet_sdk(f"{selected_of(LambdaRuntimeFamily.DOTNET)}.0"),
        "ruby": fixed(ga_of(LambdaRuntimeFamily.RUBY)),
        "go": sources.go_release,
        "rust": sources.rust_release,
    }


def _row_job(entry: Entry) -> Callable[[], Release] | None:
    """Choose the lookup of a row that is not a language.

    Returns:
        The lookup, or None for a row nothing is looked up for (an own-library pattern).

    """
    prerelease = entry.kind is Kind.PRERELEASE
    if entry.kind is Kind.OWN_LIBRARY:
        return None
    if entry.lookup:
        source = entry.lookup
        return lambda: sources.lookup(source, prerelease=prerelease)
    readers: Mapping[str, Callable[[], Release]] = {
        "github-action": lambda: sources.github_action(entry.name),
        "pre-commit-repo": lambda: sources.hook_repo(entry.name),
    }
    source = f"{entry.ecosystem}:{entry.name}"
    return readers.get(entry.ecosystem) or (lambda: sources.lookup(source, prerelease=prerelease))


def _language_selected(entry: Entry, ctx: _Context, languages: Mapping[str, Release]) -> str | None:
    """Select a tier 1 language row capped by its Lambda family.

    Returns:
        The language version of the family's selected runtime (for .NET, the newest SDK of its major),
        or None for a row that is not such a language.

    """
    family = LANGUAGE_FAMILY.get(entry.name) if entry.ecosystem == "language" else None
    if family is None or entry.kind is not Kind.CAPPED:
        return None
    if family is LambdaRuntimeFamily.DOTNET:
        return languages["dotnet-sdk/selected"].latest
    return runtime_language_version(ctx.runtimes[family], family)


def _selected(entry: Entry, release: Release, ctx: _Context, languages: Mapping[str, Release]) -> str | None:
    """Apply a row's rule to its release.

    Returns:
        The version the rule selects now; None for an own library.

    """
    language = _language_selected(entry, ctx, languages)
    if language is not None:
        return language
    locked = ctx.locked.get(entry.ecosystem, {}).get(entry.name.lower())
    by_kind: Mapping[Kind, Callable[[], str | None]] = {
        Kind.PIN: lambda: _pinned(entry, ctx.control_root),
        Kind.OWN_LIBRARY: lambda: None,
        Kind.LATEST_MAJOR: lambda: locked or _in_range(entry, release),
        Kind.CAPPED: lambda: locked or _in_range(entry, release),
    }
    return by_kind.get(entry.kind, lambda: _tooling_line(entry, release.latest))()


def _tooling_line(entry: Entry, latest: str) -> str:
    if entry.name == "python-tooling":
        return _major_minor(latest)
    if entry.name == "node-tooling":
        return _major(latest)
    return latest


def _in_range(entry: Entry, release: Release) -> str:
    if entry.ecosystem != "pypi" or not entry.rule:
        msg = f"{entry.name} ({entry.ecosystem}): kind {entry.kind} needs the proof's lock, which does not hold it"
        raise VersionsResolveError(msg)
    inside = list(SpecifierSet(entry.rule).filter(release.versions))
    if not inside:
        msg = f"{entry.name}: no release satisfies {entry.rule}"
        raise VersionsResolveError(msg)
    return str(inside[-1])


def _pinned(entry: Entry, control_root: Path) -> str:
    if entry.source_file:
        try:
            return (control_root / entry.source_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            msg = f"{entry.name}: cannot read its source_file {entry.source_file}: {exc}"
            raise VersionsResolveError(msg) from exc
    return str(entry.rule)


def syntax(entry: Entry, selected: str | None) -> str | None:
    """Name the exact text `versions-sync` writes for a row.

    Returns:
        The text, or None for a row that writes nothing.

    """
    by_ecosystem: Mapping[str, Callable[[], str | None]] = {
        "github-action": lambda: f"{entry.name}@{selected}",
        "pre-commit-repo": lambda: selected,
        "pypi": lambda: _pypi_syntax(entry),
        "npm": lambda: _npm_syntax(entry),
    }
    return by_ecosystem.get(entry.ecosystem, lambda: selected)()


def _pypi_syntax(entry: Entry) -> str:
    if entry.kind is Kind.OWN_LIBRARY:
        return f"{entry.name}==0.*"
    if entry.kind in {Kind.LATEST_MAJOR, Kind.CAPPED} and entry.rule:
        return f"{entry.name}{entry.rule}"
    return entry.name


def _npm_syntax(entry: Entry) -> str | None:
    if entry.kind is Kind.MANAGED_BY:
        return entry.tool
    if entry.kind in {Kind.LATEST_MAJOR, Kind.CAPPED} and entry.rule:
        return entry.rule
    return "*"


def _write_rows(doc: CommentedMap, spec: VersionsSpec, ctx: _Context, now: str) -> None:
    languages = _gather(_language_jobs(ctx))
    jobs = {f"{e.ecosystem}:{e.name}": job for e in spec.entries if e.ecosystem != "language" and (job := _row_job(e))}
    releases = {**_gather(jobs), **{f"language:{k}": v for k, v in languages.items()}}
    rows = {(str(r["name"]), str(r["ecosystem"])): r for r in doc["entries"]}
    for entry in spec.entries:
        release = releases.get(f"{entry.ecosystem}:{entry.name}")
        row = rows[entry.name, entry.ecosystem]
        selected = _selected(entry, release, ctx, languages) if release is not None else None
        row["latest"] = release.latest if release is not None else None
        row["selected"] = selected
        row["syntax"] = syntax(entry, selected)
        row["resolved_at"] = now


# the run ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Proofs:
    """What the proofs locked and held, and each family's selected runtime."""

    selected: dict[LambdaRuntimeFamily, str]
    locked: dict[str, dict[str, str]]
    held: list[tuple[str, proofs.Held]]
    skipped: list[str]


def _prove_all(
    spec: VersionsSpec,
    repos: Sequence[RepoVersions],
    runtimes: Mapping[LambdaRuntimeFamily, FamilyRuntimes],
) -> _Proofs:
    ga = {f: i.ga for f, i in runtimes.items()}
    with tempfile.TemporaryDirectory(prefix="versions-proof-") as scratch:
        folder = Path(scratch)
        locked_python, held_python, names = _python_proof(folder, spec, repos, ga)
        selected = {f: _select(runtimes[f], names) for f in LambdaRuntimeFamily}
        locked_npm, held_npm = _npm_proof(folder, spec, repos)
        go = sources.go_release().latest if any(r.other.get("go-module") for r in repos) else ""
        held_other, skipped = _other_proofs(folder, repos, selected, {"go": go})
    held = [("pypi", h) for h in held_python] + [("npm", h) for h in held_npm] + held_other
    return _Proofs(selected, {"pypi": locked_python, "npm": locked_npm}, held, skipped)


def resolve(doc: CommentedMap, repos: Sequence[RepoVersions], control_root: Path) -> Resolution:
    """Fill in the resolver columns of the document in place.

    Returns:
        What the run found and changed.

    Raises:
        VersionsResolveError: when a step fails; the document may be partly filled and must not be written.

    """
    now = _now()
    added = _add_fleet_rows(doc, check_document(doc), repos)
    spec = check_document(doc)
    try:
        runtimes = read_runtimes()
    except LambdaRuntimesError as exc:
        raise VersionsResolveError(str(exc)) from exc
    for family, info in runtimes.items():
        _write_family(_family_row(doc, family), info, now)
    proved = _prove_all(spec, repos, runtimes)
    for family, identifier in proved.selected.items():
        _family_row(doc, family)["selected"] = identifier
    caps, removed = _write_caps(doc, proved.held)
    ctx = _Context(proved.selected, {f: i.ga for f, i in runtimes.items()}, proved.locked, control_root)
    _write_rows(doc, check_document(doc), ctx, now)
    doc["resolved_at"] = now
    check_document(doc)
    return Resolution(
        tuple(added),
        tuple(caps),
        tuple(removed),
        {f.value: i for f, i in proved.selected.items()},
        tuple(proved.skipped),
    )


def _select(info: FamilyRuntimes, names: tuple[frozenset[str], str]) -> str:
    try:
        return select_runtime(info, *names)
    except LambdaRuntimesError as exc:
        raise VersionsResolveError(str(exc)) from exc


def _python_proof(
    folder: Path,
    spec: VersionsSpec,
    repos: Sequence[RepoVersions],
    ga: Mapping[LambdaRuntimeFamily, str],
) -> tuple[dict[str, str], list[proofs.Held], tuple[frozenset[str], str]]:
    requirements = _python_requirements(spec, repos)
    names = sorted({Requirement(r).name.lower() for r in requirements})
    latest = {n: r.latest for n, r in _gather({n: _bind(sources.pypi, n) for n in names}).items()}
    python = runtime_language_version(ga[LambdaRuntimeFamily.PYTHON], LambdaRuntimeFamily.PYTHON)
    project = folder / "python"
    project.mkdir()
    try:
        locked, held = proofs.prove_python(project, requirements, _python_constraints(spec), f">={python}", latest)
    except proofs.ProofError as exc:
        raise VersionsResolveError(str(exc)) from exc
    if CDK_LIB not in locked:
        msg = f"no tier 1 repository requires {CDK_LIB}, so no Lambda runtime can be selected"
        raise VersionsResolveError(msg)
    return locked, held, _cdk_names(folder, locked[CDK_LIB])


def _npm_proof(
    folder: Path,
    spec: VersionsSpec,
    repos: Sequence[RepoVersions],
) -> tuple[dict[str, str], list[proofs.Held]]:
    ranges = _npm_ranges(spec, repos)
    if not ranges:
        return {}, []
    latest = {n: r.latest for n, r in _gather({n: _bind(sources.npm, n) for n in ranges}).items()}
    project = folder / "npm"
    project.mkdir()
    try:
        return proofs.prove_npm(project, ranges, latest)
    except proofs.ProofError as exc:
        raise VersionsResolveError(str(exc)) from exc
