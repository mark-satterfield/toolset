"""Plan what `polyrepo versions-sync` writes into one repository from the central version file.

Part A (tier 2, committed on the primary branch): the exact copy of the central file and the
pre-commit `rev:` values. Part B (tier 1, one pull request per repository): the Python and Node.js
manifests and version files, the workflows' `uses:` refs and setup-action version inputs, and the
Taskfile `cdk` calls (`versions_families.py` adds Java, .NET, Ruby, Go and Rust). After part B's
files are written, `lock_commands` names the commands that regenerate the lock files.

The module plans and edits text; `polyrepo.py` commits, pushes and opens pull requests. It also
holds the doctor's checks: a runtime literal outside `shared-cdk-lib`, a family whose `selected`
trails `ga`, and a stale central file.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
from typing import TYPE_CHECKING, Final

import tomlkit
from checks_sync import FileChange
from packaging.requirements import InvalidRequirement, Requirement
from tomlkit.exceptions import TOMLKitError
from versions_spec import Entry, Kind, LambdaRuntimeFamily, VersionsSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path

    from fleet_versions import RepoVersions

PRODUCT: Final = "product"
PRE_COMMIT_FILE: Final = ".pre-commit-config.yaml"
PYTHON_VERSION_FILE: Final = ".python-version"
NVMRC: Final = ".nvmrc"
TASKFILES: Final = frozenset({"Taskfile.yml", "Taskfile.yaml"})
WORKFLOW_PREFIX: Final = ".github/workflows/"
REPO_LINE: Final = re.compile(r"^\s*-?\s*repo:\s*['\"]?([^\s'\"#]+)")
REV_LINE: Final = re.compile(r"^(?P<head>\s*rev:\s*)['\"]?(?P<rev>[^\s'\"#]+)['\"]?(?P<tail>.*)$")
USES: Final = re.compile(
    r"(?P<head>uses:\s*['\"]?)(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?P<sub>/[^@\s'\"]*)?@(?P<ref>[^\s'\"#]+)",
)
STEP_START: Final = re.compile(r"^(?P<indent>\s*)-\s")
INPUT_LINE: Final = re.compile(r"^(?P<indent>\s*)(?P<key>[A-Za-z0-9_-]+):\s*(?P<value>.*)$")
CDK_CALL: Final = re.compile(r"(?<![\w/@.-])(?:npx\s+(?:--yes\s+)?)?(?:aws-)?cdk(?:@[\w.-]+)?(?=\s+[a-z])")
CDK_COMMAND: Final = "npx aws-cdk@latest"
UV_LOCK: Final = ["uv", "lock", "--upgrade"]
EXPO_FIX: Final = ["npx", "--yes", "expo", "install", "--fix"]
NPM_LOCK: Final = ["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"]
NPM_TABLES: Final = ("dependencies", "devDependencies", "optionalDependencies")
NPM_LOCAL_PREFIXES: Final = ("file:", "link:", "workspace:", "git", "http", "npm:")
EXPO: Final = "expo"
STALE_DAYS: Final = 2
SHARED_CDK_LIB: Final = "shared-cdk-lib"
RUNTIME_LITERAL: Final = re.compile(
    r"Runtime\.(?:PYTHON|NODEJS|JAVA|DOTNET|RUBY|PROVIDED|GO|FROM_IMAGE)[A-Z0-9_]*"
    r"|Runtime\(\s*['\"][a-z]"
    r"|['\"](?:python\d\.\d+|nodejs\d+\.x|java\d+(?:\.al\d+)?|dotnet\d+|ruby\d\.\d+|provided(?:\.al\d+)?)['\"]",
)
CODE_SUFFIXES: Final = (".py", ".ts", ".js", ".mjs", ".java", ".cs", ".go")


@dataclasses.dataclass(frozen=True)
class SetupInput:
    """A setup action's literal version input and the version-file input that replaces it."""

    action: str
    literal: str
    file_key: str | None
    file_value: str
    family: LambdaRuntimeFamily


SETUP_INPUTS: Final = (
    SetupInput(
        "actions/setup-python",
        "python-version",
        "python-version-file",
        ".python-version",
        LambdaRuntimeFamily.PYTHON,
    ),
    SetupInput("actions/setup-node", "node-version", "node-version-file", ".nvmrc", LambdaRuntimeFamily.NODEJS),
    SetupInput("actions/setup-java", "java-version", "java-version-file", ".java-version", LambdaRuntimeFamily.JAVA),
    SetupInput("actions/setup-dotnet", "dotnet-version", "global-json-file", "global.json", LambdaRuntimeFamily.DOTNET),
    SetupInput("ruby/setup-ruby", "ruby-version", None, ".ruby-version", LambdaRuntimeFamily.RUBY),
    SetupInput("actions/setup-go", "go-version", "go-version-file", "go.mod", LambdaRuntimeFamily.OS_ONLY),
)


class VersionsSyncError(ValueError):
    """A repository file cannot be parsed, or the central file lacks a value the sync needs."""


@dataclasses.dataclass(frozen=True)
class Finding:
    """One doctor finding about versions."""

    subject: str
    kind: str
    detail: str


def read_text(tree: Path, rel: str) -> str | None:
    """Read a repository file.

    Returns:
        Its text, or None when it does not exist.

    """
    path = tree / rel
    return path.read_text(encoding="utf-8") if path.is_file() else None


def change(tree: Path, rel: str, wanted: str | None) -> FileChange | None:
    """Describe one file's change, or None when it already holds what is wanted.

    Returns:
        The change.

    """
    current = read_text(tree, rel)
    return None if current == wanted else FileChange(rel, current, wanted)


def _changes(items: Iterable[FileChange | None]) -> list[FileChange]:
    return [c for c in items if c is not None]


def _selected(spec: VersionsSpec, name: str, ecosystem: str) -> str:
    entry = spec.entry(name, ecosystem)
    if entry is None or not entry.selected:
        msg = f"the central version file has no selected version for {name} ({ecosystem}); run versions-resolve"
        raise VersionsSyncError(msg)
    return entry.selected


def python_version(spec: VersionsSpec, tier: str) -> str:
    """Name the Python a repository of this tier builds with.

    Returns:
        `python`'s selected version for a product repository, `python-tooling`'s otherwise.

    """
    return _selected(spec, "python" if tier == PRODUCT else "python-tooling", "language")


def node_major(spec: VersionsSpec, tier: str) -> str:
    """Name the Node.js major a repository of this tier builds with.

    Returns:
        `node`'s selected major for a product repository, `node-tooling`'s otherwise.

    """
    return _selected(spec, "node" if tier == PRODUCT else "node-tooling", "language")


# Part A ----------------------------------------------------------------------------------------


def update_revs(text: str, revs: Mapping[str, str]) -> str:
    """Set each listed hook repository's `rev:` in a pre-commit configuration, keeping comments.

    Returns:
        The new text.

    """
    current: str | None = None
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        repo = REPO_LINE.match(line)
        current = repo.group(1) if repo else current
        rev = REV_LINE.match(line.rstrip("\n"))
        wanted = revs.get(current or "")
        replace = rev is not None and wanted is not None
        out.append(f"{rev['head']}{wanted}{rev['tail']}\n" if replace and rev is not None else line)
    return "".join(out)


def hook_revs(spec: VersionsSpec) -> dict[str, str]:
    """Collect the selected tag of every hook repository row.

    Returns:
        The tag of each repository URL.

    """
    return {e.name: e.selected for e in spec.entries if e.ecosystem == "pre-commit-repo" and e.selected}


def plan_part_a(tree: Path, central: str, copy_path: str, spec: VersionsSpec) -> list[FileChange]:
    """Plan the tier 2 files: the copy of the central file, and the pre-commit revs.

    Returns:
        The changes.

    """
    pre_commit = read_text(tree, PRE_COMMIT_FILE)
    revs = update_revs(pre_commit, hook_revs(spec)) if pre_commit is not None else None
    return _changes([change(tree, copy_path, central), change(tree, PRE_COMMIT_FILE, revs) if revs else None])


# Part B: Python ---------------------------------------------------------------------------------


def _rewrite_requirement(text: str, spec: VersionsSpec) -> str:
    try:
        req = Requirement(text)
    except InvalidRequirement as exc:
        msg = f"unparsable requirement {text!r}: {exc}"
        raise VersionsSyncError(msg) from exc
    entry = spec.entry(req.name, "pypi") or _own_entry(spec, req.name)
    if req.url or (entry is not None and entry.kind in {Kind.OWN_LIBRARY, Kind.PIN, Kind.MANAGED_BY}):
        return text
    extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
    rule = entry.rule if entry is not None and entry.kind is Kind.LATEST_MAJOR and entry.rule else ""
    marker = f"; {req.marker}" if req.marker else ""
    return f"{req.name}{extras}{rule}{marker}"


def _own_entry(spec: VersionsSpec, name: str) -> Entry | None:
    owned = [e for e in spec.entries if e.kind is Kind.OWN_LIBRARY]
    return next((e for e in owned if re.fullmatch(e.name.lower().replace("*", ".*"), name.lower())), None)


def _rewrite_array(array: list[object], spec: VersionsSpec) -> None:
    for index, item in enumerate(list(array)):
        if isinstance(item, str):
            array[index] = _rewrite_requirement(item, spec)


def pypi_caps(spec: VersionsSpec) -> list[str]:
    """List the `[tool.uv] constraint-dependencies` every Python repository carries.

    Returns:
        One `name<rule>` per capped PyPI row.

    """
    capped = [e for e in spec.entries if e.ecosystem == "pypi" and e.kind is Kind.CAPPED and e.rule]
    return sorted(f"{e.name}{e.rule}" for e in capped)


def rewrite_pyproject(text: str, spec: VersionsSpec, python: str) -> str:
    """Write the rules into one `pyproject.toml`.

    Dependencies take their row's form (a bare name for `latest` and `capped`, the rule for
    `latest-major`; own libraries, pins and URL requirements are kept); `requires-python` is
    `>=` the repository's Python; `[tool.uv] constraint-dependencies` holds every PyPI cap.

    Returns:
        The new text.

    Raises:
        VersionsSyncError: when the file is not TOML.

    """
    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        msg = f"pyproject.toml: {exc}"
        raise VersionsSyncError(msg) from exc
    project = doc.get("project")
    if project is None:
        return text
    if "requires-python" in project or "dependencies" in project:
        project["requires-python"] = f">={python}"
    arrays = [project.get("dependencies"), *dict(project.get("optional-dependencies", {})).values()]
    arrays.extend(dict(doc.get("dependency-groups", {})).values())
    for array in (a for a in arrays if isinstance(a, list)):
        _rewrite_array(array, spec)
    _set_caps(doc, pypi_caps(spec))
    return tomlkit.dumps(doc)


def _set_caps(doc: tomlkit.TOMLDocument, caps: Sequence[str]) -> None:
    tool = doc.get("tool")
    uv = tool.get("uv") if tool is not None else None
    if not caps:
        if uv is not None and "constraint-dependencies" in uv:
            del uv["constraint-dependencies"]
        return
    if tool is None:
        doc["tool"] = tomlkit.table(is_super_table=True)
        tool = doc["tool"]
    if uv is None:
        tool["uv"] = tomlkit.table()
        uv = tool["uv"]
    uv["constraint-dependencies"] = list(caps)


def workflows(repo: RepoVersions) -> list[str]:
    """List the repository's GitHub Actions workflows.

    Returns:
        Their repository-relative paths.

    """
    return [f for f in repo.files if f.startswith(WORKFLOW_PREFIX) and f.endswith((".yml", ".yaml"))]


def uses_action(tree: Path, repo: RepoVersions, action: str) -> bool:
    """Say whether any workflow of the repository uses the action.

    Returns:
        True when a `uses:` line names it.

    """
    return any(m["repo"] == action for f in workflows(repo) for m in USES.finditer(read_text(tree, f) or ""))


def plan_python(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange]:
    """Plan the Python files of a repository: every `pyproject.toml` and the root `.python-version`.

    Returns:
        The changes; none for a repository with no `pyproject.toml` and no workflow that sets up Python.

    """
    projects = repo.manifests("pyproject.toml")
    if not projects and not uses_action(tree, repo, "actions/setup-python"):
        return []
    python = python_version(spec, repo.tier)
    edits = [change(tree, rel, rewrite_pyproject(read_text(tree, rel) or "", spec, python)) for rel in projects]
    return _changes([*edits, change(tree, PYTHON_VERSION_FILE, f"{python}\n")])


# Part B: Node.js --------------------------------------------------------------------------------


def _npm_range(spec: VersionsSpec, name: str, current: str) -> str:
    entry = spec.entry(name, "npm")
    if current.startswith(NPM_LOCAL_PREFIXES) or (entry is not None and entry.kind in {Kind.MANAGED_BY, Kind.PIN}):
        return current
    if entry is not None and entry.kind in {Kind.LATEST_MAJOR, Kind.CAPPED} and entry.rule:
        return entry.rule
    return "*"


def rewrite_package_json(text: str, spec: VersionsSpec, major: str) -> str:
    """Write the rules into one `package.json`, keeping its key order and indentation.

    An Expo app keeps its dependency ranges (`npx expo install --fix` sets them); every other app's
    dependencies take their row's range (`*` for latest), every npm cap the app does not depend on
    directly goes in `overrides`, and `engines.node` is `>=` the repository's Node.js major.

    Returns:
        The new text.

    Raises:
        VersionsSyncError: when the file is not a JSON object.

    """
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"package.json: {exc}"
        raise VersionsSyncError(msg) from exc
    if not isinstance(data, dict):
        msg = "package.json: not a JSON object"
        raise VersionsSyncError(msg)
    tables = {t: data[t] for t in NPM_TABLES if isinstance(data.get(t), dict)}
    expo = any(EXPO in table for table in tables.values())
    direct = {name for table in tables.values() for name in table}
    for table in [] if expo else tables.values():
        table.update({name: _npm_range(spec, str(name), str(value)) for name, value in table.items()})
    _set_overrides(data, spec, direct, expo=expo)
    engines = data.setdefault("engines", {})
    if isinstance(engines, dict):
        engines["node"] = f">={major}"
    indent = len(text.split("\n", 1)[1]) - len(text.split("\n", 1)[1].lstrip()) if "\n" in text else 2
    return json.dumps(data, indent=indent or 2, ensure_ascii=False) + "\n"


def _set_overrides(data: dict[str, object], spec: VersionsSpec, direct: set[str], *, expo: bool) -> None:
    caps = {e.name: e.rule for e in spec.entries if e.ecosystem == "npm" and e.kind is Kind.CAPPED and e.rule}
    overrides = data.get("overrides")
    current = dict(overrides) if isinstance(overrides, dict) else {}
    rows = {e.name for e in spec.entries if e.ecosystem == "npm"}
    kept = {k: v for k, v in current.items() if k not in rows}
    wanted = {} if expo else {k: v for k, v in caps.items() if k not in direct}
    merged = {**kept, **wanted}
    if merged:
        data["overrides"] = merged
    else:
        data.pop("overrides", None)


def plan_node(tree: Path, repo: RepoVersions, spec: VersionsSpec) -> list[FileChange]:
    """Plan the Node.js files of a repository: every `package.json`, the root and existing `.nvmrc`.

    Returns:
        The changes; none for a repository with no `package.json` and no workflow that sets up Node.js.

    """
    manifests = repo.manifests("package.json")
    if not manifests and not uses_action(tree, repo, "actions/setup-node"):
        return []
    major = node_major(spec, repo.tier)
    edits = [change(tree, rel, rewrite_package_json(read_text(tree, rel) or "", spec, major)) for rel in manifests]
    nvmrcs = {NVMRC, *repo.manifests(NVMRC)}
    return _changes([*edits, *(change(tree, rel, f"{major}\n") for rel in sorted(nvmrcs))])


# Part B: workflows and Taskfiles ----------------------------------------------------------------


def action_refs(spec: VersionsSpec) -> dict[str, str]:
    """Collect the selected ref of every action row.

    Returns:
        The ref of each `owner/repo`.

    """
    return {e.name: e.selected for e in spec.entries if e.ecosystem == "github-action" and e.selected}


def _uses_line(line: str, refs: Mapping[str, str]) -> str:
    def repl(m: re.Match[str]) -> str:
        ref = refs.get(m["repo"])
        return m.group(0) if ref is None else f"{m['head']}{m['repo']}{m['sub'] or ''}@{ref}"

    return USES.sub(repl, line)


def _input_line(line: str, setup: SetupInput) -> str | None:
    """Replace a setup step's literal version input by its version-file input.

    Returns:
        The new line, None to drop it (setup-ruby reads `.ruby-version` with no input), or the line
        itself when it is not that literal input or its value is an expression.

    """
    m = INPUT_LINE.match(line.rstrip("\n"))
    if m is None or m["key"] != setup.literal or "${{" in m["value"]:
        return line
    if setup.file_key is None:
        return None
    return f"{m['indent']}{setup.file_key}: {setup.file_value}\n"


def _step_setup(line: str, setup: SetupInput | None, setups: Mapping[str, SetupInput]) -> SetupInput | None:
    """Track which setup action the current workflow step uses.

    A line that starts a step (`- `) resets it; a `uses:` line of a setup action sets it.

    Returns:
        The setup action of the step the line belongs to, or None.

    """
    uses = USES.search(line)
    if uses is not None:
        return setups.get(uses["repo"])
    return None if STEP_START.match(line) else setup


def rewrite_workflow(text: str, refs: Mapping[str, str], version_files: frozenset[str]) -> str:
    """Write the action refs and the setup actions' version-file inputs into one workflow.

    A setup step whose language version file the repository has (`version_files`) reads that file
    instead of a literal version.

    Returns:
        The new text.

    """
    setups = {s.action: s for s in SETUP_INPUTS if s.file_value in version_files}
    out: list[str] = []
    setup: SetupInput | None = None
    for line in text.splitlines(keepends=True):
        setup = _step_setup(line, setup, setups)
        rewritten = _input_line(line, setup) if setup is not None else line
        if rewritten is not None:
            out.append(_uses_line(rewritten, refs))
    return "".join(out)


def rewrite_taskfile(text: str) -> str:
    """Make every Taskfile `cdk` call run the latest CDK CLI.

    Returns:
        The new text, with `cdk`, `npx cdk` and `npx aws-cdk@<v>` calls as `npx aws-cdk@latest`.

    """
    return CDK_CALL.sub(CDK_COMMAND, text)


def plan_workflows(tree: Path, repo: RepoVersions, spec: VersionsSpec, planned: Iterable[str]) -> list[FileChange]:
    """Plan the workflow and Taskfile edits of a repository.

    `planned` names the files the rest of part B writes, so a setup step reads a version file that
    is being created in the same change.

    Returns:
        The changes.

    """
    refs = action_refs(spec)
    names = {s.file_value for s in SETUP_INPUTS}
    version_files = frozenset({*(n for n in names if (tree / n).is_file()), *(p for p in planned if p in names)})
    taskfiles = [f for f in repo.files if f.rsplit("/", 1)[-1] in TASKFILES]
    edits = [change(tree, f, rewrite_workflow(read_text(tree, f) or "", refs, version_files)) for f in workflows(repo)]
    edits += [change(tree, f, rewrite_taskfile(read_text(tree, f) or "")) for f in taskfiles]
    return _changes(edits)


def lock_commands(tree: Path, repo: RepoVersions) -> list[tuple[str, list[str]]]:
    """Name the commands that regenerate the Python and npm lock files after part B is written.

    Returns:
        (repository-relative folder, argv) in order: `uv lock --upgrade` beside each `uv.lock`;
        `npx expo install --fix` for an Expo app; then `npm install --package-lock-only` beside each
        `package-lock.json`, which is removed first.

    """
    commands: list[tuple[str, list[str]]] = [(_folder(rel), UV_LOCK) for rel in repo.manifests("uv.lock")]
    for rel in repo.manifests("package-lock.json"):
        folder = _folder(rel)
        manifest = read_text(tree, f"{folder}/package.json" if folder != "." else "package.json") or ""
        expo = [(folder, EXPO_FIX)] if f'"{EXPO}"' in manifest else []
        commands.extend([*expo, (folder, ["rm", "-f", "package-lock.json"]), (folder, NPM_LOCK)])
    return commands


def _folder(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else "."


def plan_part_b(
    tree: Path,
    repo: RepoVersions,
    spec: VersionsSpec,
    families: Callable[[Path, RepoVersions, VersionsSpec], list[FileChange]],
) -> list[FileChange]:
    """Plan every tier 1 file of a repository.

    `families` plans the Java, .NET, Ruby, Go and Rust files (`versions_families.plan_families`).

    Returns:
        The changes.

    """
    changes = [*plan_python(tree, repo, spec), *plan_node(tree, repo, spec), *families(tree, repo, spec)]
    return [*changes, *plan_workflows(tree, repo, spec, (c.path for c in changes))]


# doctor ----------------------------------------------------------------------------------------


def runtime_literals(tree: Path, repo: RepoVersions) -> list[Finding]:
    """Find every Lambda runtime literal outside `shared-cdk-lib`.

    Returns:
        One finding per file and line.

    """
    if repo.name == SHARED_CDK_LIB:
        return []
    code = [f for f in repo.files if f.endswith(CODE_SUFFIXES) and "test" not in f.split("/")[0]]
    return [
        Finding(repo.name, "runtime-literal", f"{rel}:{number}: {line.strip()[:120]}")
        for rel in code
        for number, line in enumerate((read_text(tree, rel) or "").splitlines(), start=1)
        if RUNTIME_LITERAL.search(line)
    ]


def central_findings(spec: VersionsSpec, now: dt.datetime | None = None) -> list[Finding]:
    """Check the central file itself: a family whose `selected` trails `ga`, and its age.

    Returns:
        The findings; a trailing family is a notice.

    """
    when = now or dt.datetime.now(dt.UTC)
    trailing = [
        Finding(c.id, "notice", f"selected {c.selected} trails generally available {c.ga} (no aws-cdk-lib constant)")
        for c in spec.constraints
        if c.family is not None and c.ga and c.selected and c.ga != c.selected
    ]
    if spec.resolved_at is None:
        return [*trailing, Finding("versions.yaml", "stale", "never resolved: run versions-resolve")]
    age = when - dt.datetime.fromisoformat(spec.resolved_at)
    stale = [Finding("versions.yaml", "stale", f"resolved {age.days} days ago")] if age.days > STALE_DAYS else []
    return [*trailing, *stale]
