"""The project's central version file: its schema, the loader that checks it, and its round-trip writer.

The config's `versions_sync.spec_file` names the file. It holds `defaults` (one rule per ecosystem),
`constraints` (facts from outside that limit versions, one per AWS Lambda runtime family) and
`entries` (one row per package, tool, language, action or hook repository whose rule is not the
default). People write the rule columns; `versions-resolve` writes the resolver columns. The schema
is `references/versions.md` in the polyrepo-repo skill.

The file is read twice over: `load_spec` returns a checked, typed view for reading, and
`read_document` / `write_document` round-trip the YAML (comments and order kept) for the resolver.
"""

from __future__ import annotations

import dataclasses
import enum
import io
from typing import TYPE_CHECKING, Final

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

if TYPE_CHECKING:
    from pathlib import Path

SCHEMA_VERSION: Final = 1
ECOSYSTEMS: Final = frozenset({
    "pypi",
    "npm",
    "maven",
    "nuget",
    "rubygems",
    "go-module",
    "crates",
    "github-action",
    "pre-commit-repo",
    "tool",
    "language",
})
KINDS_NEEDING_REASON: Final = frozenset({"latest-major", "capped", "prerelease", "pin"})
ORIGINS: Final = frozenset({"owner", "resolver"})
NAG_MODES: Final = frozenset({"enforce", "ignore"})
CONSTRAINT_PREFIX: Final = "aws-lambda-"


class Kind(enum.StrEnum):
    """A row's rule kind."""

    LATEST = "latest"
    LATEST_MAJOR = "latest-major"
    CAPPED = "capped"
    PRERELEASE = "prerelease"
    PIN = "pin"
    OWN_LIBRARY = "own-library"
    MANAGED_BY = "managed-by"


class LambdaRuntimeFamily(enum.StrEnum):
    """An AWS Lambda runtime family, as the constraints and `shared-cdk-lib`'s `lambda_runtime` name it."""

    PYTHON = "python"
    NODEJS = "nodejs"
    JAVA = "java"
    DOTNET = "dotnet"
    RUBY = "ruby"
    OS_ONLY = "os-only"


class VersionsSpecError(ValueError):
    """The central version file is missing, unreadable or breaks its schema."""


@dataclasses.dataclass(frozen=True)
class Constraint:
    """One outside fact that limits versions; for a Lambda family, its runtimes as the resolver read them."""

    id: str
    description: str
    family: LambdaRuntimeFamily | None
    nag: str
    reason: str | None
    ga: str | None
    selected: str | None
    preview: tuple[str, ...]
    deprecated: tuple[str, ...]
    supported: tuple[str, ...]
    resolved_at: str | None


@dataclasses.dataclass(frozen=True)
class Entry:
    """One row whose rule is not its ecosystem's default."""

    name: str
    ecosystem: str
    kind: Kind
    rule: str | None
    constraint: str | None
    reason: str | None
    origin: str
    applies_to: str | None
    install: str | None
    tool: str | None
    lookup: str | None
    source_file: str | None
    latest: str | None
    selected: str | None
    syntax: str | None
    version_command: str | None = None
    family: LambdaRuntimeFamily | None = None


@dataclasses.dataclass(frozen=True)
class VersionsSpec:
    """The checked contents of the central version file."""

    defaults: dict[str, Kind]
    constraints: tuple[Constraint, ...]
    entries: tuple[Entry, ...]
    resolved_at: str | None

    def constraint(self, cid: str) -> Constraint | None:
        """Find a constraint by id.

        Returns:
            The constraint, or None.

        """
        return next((c for c in self.constraints if c.id == cid), None)

    def family(self, family: LambdaRuntimeFamily) -> Constraint | None:
        """Find the constraint of one Lambda runtime family.

        Returns:
            The constraint, or None.

        """
        return next((c for c in self.constraints if c.family is family), None)

    def entry(self, name: str, ecosystem: str) -> Entry | None:
        """Find a row by name and ecosystem.

        Returns:
            The row, or None.

        """
        return next((e for e in self.entries if e.name == name and e.ecosystem == ecosystem), None)


def yaml() -> YAML:
    """Build the round-trip YAML reader and writer the file uses.

    Returns:
        A ruamel round-trip YAML with the project's indentation.

    """
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def read_document(path: Path) -> CommentedMap:
    """Read the file as a round-trip document.

    Returns:
        The document.

    Raises:
        VersionsSpecError: when the file is missing, is not YAML, or is not a mapping.

    """
    try:
        loaded: object = yaml().load(path.read_text(encoding="utf-8"))
    except (OSError, YAMLError) as exc:
        msg = f"{path}: {exc}"
        raise VersionsSpecError(msg) from exc
    if not isinstance(loaded, CommentedMap):
        msg = f"{path}: not a YAML mapping"
        raise VersionsSpecError(msg)
    return loaded


def dump_document(doc: CommentedMap) -> str:
    """Render a document as the file's text.

    Returns:
        The YAML text.

    """
    out = io.StringIO()
    yaml().dump(doc, out)
    return out.getvalue()


def write_document(path: Path, doc: CommentedMap) -> None:
    """Write a document back to the file."""
    path.write_text(dump_document(doc), encoding="utf-8")


def _text(row: CommentedMap, key: str, where: str, *, required: bool = False) -> str | None:
    value: object = row.get(key)
    if value is None:
        if required:
            msg = f"{where}: `{key}` is required"
            raise VersionsSpecError(msg)
        return None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        msg = f"{where}: `{key}` must be text"
        raise VersionsSpecError(msg)
    return str(value)


def _names(row: CommentedMap, key: str, where: str) -> tuple[str, ...]:
    value: object = row.get(key)
    if value is None:
        return ()
    if not isinstance(value, list):
        msg = f"{where}: `{key}` must be a list"
        raise VersionsSpecError(msg)
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, CommentedMap) and isinstance(item.get("id"), str):
            out.append(str(item["id"]))
        else:
            msg = f"{where}: `{key}` holds an item that is neither an identifier nor a mapping with `id`"
            raise VersionsSpecError(msg)
    return tuple(out)


def _rows(doc: CommentedMap, key: str) -> list[CommentedMap]:
    value: object = doc.get(key)
    if value is None:
        return []
    if not isinstance(value, CommentedSeq) or not all(isinstance(r, CommentedMap) for r in value):
        msg = f"`{key}` must be a list of mappings"
        raise VersionsSpecError(msg)
    return [r for r in value if isinstance(r, CommentedMap)]


def _constraint(row: CommentedMap, index: int) -> Constraint:
    cid = _text(row, "id", f"constraints[{index}]", required=True) or ""
    where = f"constraint {cid}"
    raw_family = _text(row, "family", where)
    try:
        family = LambdaRuntimeFamily(raw_family) if raw_family is not None else None
    except ValueError as exc:
        msg = f"{where}: unknown family {raw_family!r}"
        raise VersionsSpecError(msg) from exc
    if family is not None and cid != f"{CONSTRAINT_PREFIX}{family.value}":
        msg = f"{where}: a Lambda family constraint is named {CONSTRAINT_PREFIX}{family.value}"
        raise VersionsSpecError(msg)
    nag = _text(row, "nag", where) or "enforce"
    if nag not in NAG_MODES:
        msg = f"{where}: `nag` is one of {sorted(NAG_MODES)}"
        raise VersionsSpecError(msg)
    reason = _text(row, "reason", where)
    if nag == "ignore" and not reason:
        msg = f"{where}: `nag: ignore` needs a `reason`"
        raise VersionsSpecError(msg)
    return Constraint(
        id=cid,
        description=_text(row, "description", where, required=True) or "",
        family=family,
        nag=nag,
        reason=reason,
        ga=_text(row, "ga", where),
        selected=_text(row, "selected", where),
        preview=_names(row, "preview", where),
        deprecated=_names(row, "deprecated", where),
        supported=_names(row, "supported", where),
        resolved_at=_text(row, "resolved_at", where),
    )


def _entry(row: CommentedMap, index: int, constraint_ids: frozenset[str]) -> Entry:
    name = _text(row, "name", f"entries[{index}]", required=True) or ""
    ecosystem = _text(row, "ecosystem", f"entry {name}", required=True) or ""
    where = f"entry {name} ({ecosystem})"
    if ecosystem not in ECOSYSTEMS:
        msg = f"{where}: unknown ecosystem; one of {sorted(ECOSYSTEMS)}"
        raise VersionsSpecError(msg)
    raw_kind = _text(row, "kind", where) or Kind.LATEST.value
    try:
        kind = Kind(raw_kind)
    except ValueError as exc:
        msg = f"{where}: unknown kind {raw_kind!r}"
        raise VersionsSpecError(msg) from exc
    entry = Entry(
        name=name,
        ecosystem=ecosystem,
        kind=kind,
        rule=_text(row, "rule", where),
        constraint=_text(row, "constraint", where),
        reason=_text(row, "reason", where),
        origin=_text(row, "origin", where) or "owner",
        applies_to=_text(row, "applies_to", where),
        install=_text(row, "install", where),
        tool=_text(row, "tool", where),
        lookup=_text(row, "lookup", where),
        source_file=_text(row, "source_file", where),
        latest=_text(row, "latest", where),
        selected=_text(row, "selected", where),
        syntax=_text(row, "syntax", where),
        version_command=_text(row, "version_command", where),
        family=_family(row, where),
    )
    _check_entry(entry, where, constraint_ids)
    return entry


def _family(row: CommentedMap, where: str) -> LambdaRuntimeFamily | None:
    """Read a row's `family`: the Lambda runtime family whose repositories need the tool.

    Returns:
        The family, or None when the row names none.

    Raises:
        VersionsSpecError: when the family is not one of the Lambda runtime families.

    """
    raw = _text(row, "family", where)
    if raw is None:
        return None
    try:
        return LambdaRuntimeFamily(raw)
    except ValueError as exc:
        msg = f"{where}: unknown family {raw!r}; one of {[f.value for f in LambdaRuntimeFamily]}"
        raise VersionsSpecError(msg) from exc


def _entry_problems(entry: Entry, constraint_ids: frozenset[str]) -> list[str]:
    """List what a row breaks of the schema's per-kind rules.

    Returns:
        One message per broken rule; empty when the row is valid.

    """
    has_bound = bool(entry.rule) or entry.constraint is not None
    checks: tuple[tuple[bool, str], ...] = (
        (entry.origin not in ORIGINS, f"`origin` is one of {sorted(ORIGINS)}"),
        (
            entry.kind in KINDS_NEEDING_REASON and not entry.reason and entry.constraint is None,
            f"kind {entry.kind} needs a `reason`",
        ),
        (entry.kind is Kind.LATEST_MAJOR and not entry.rule, "kind latest-major needs a `rule`"),
        (entry.kind is Kind.CAPPED and not has_bound, "kind capped needs a `rule` or a `constraint`"),
        (entry.kind is Kind.PIN and not (entry.rule or entry.source_file), "kind pin needs `rule` or `source_file`"),
        (entry.kind is Kind.MANAGED_BY and not entry.tool, "kind managed-by needs `tool`, its fixing command"),
        (
            entry.ecosystem == "tool" and not entry.lookup,
            "a tool row needs `lookup`, the `<registry>:<name>` its releases are read from",
        ),
        (
            entry.constraint is not None and entry.constraint not in constraint_ids,
            f"`constraint` {entry.constraint} names no constraint",
        ),
        (entry.applies_to not in {None, "product", "tooling"}, "`applies_to` is product or tooling"),
    )
    return [message for broken, message in checks if broken]


def _check_entry(entry: Entry, where: str, constraint_ids: frozenset[str]) -> None:
    problems = _entry_problems(entry, constraint_ids)
    if problems:
        msg = f"{where}: " + "; ".join(problems)
        raise VersionsSpecError(msg)


def check_document(doc: CommentedMap) -> VersionsSpec:
    """Check a document against the schema and build its typed view.

    Returns:
        The typed view.

    Raises:
        VersionsSpecError: naming the first row that breaks the schema.

    """
    if doc.get("schema_version") != SCHEMA_VERSION:
        msg = f"schema_version must be {SCHEMA_VERSION}"
        raise VersionsSpecError(msg)
    raw_defaults: object = doc.get("defaults")
    if not isinstance(raw_defaults, CommentedMap):
        msg = "`defaults` must be a mapping of ecosystem to {kind: latest}"
        raise VersionsSpecError(msg)
    defaults: dict[str, Kind] = {}
    for eco, rule in raw_defaults.items():
        if str(eco) not in ECOSYSTEMS or not isinstance(rule, CommentedMap):
            msg = f"defaults.{eco}: unknown ecosystem or not a mapping"
            raise VersionsSpecError(msg)
        defaults[str(eco)] = Kind(str(rule.get("kind", Kind.LATEST.value)))
    constraints = tuple(_constraint(r, i) for i, r in enumerate(_rows(doc, "constraints")))
    ids = [c.id for c in constraints]
    if len(ids) != len(set(ids)):
        msg = "constraint ids must be unique"
        raise VersionsSpecError(msg)
    families = [c.family for c in constraints if c.family is not None]
    missing = sorted(f.value for f in LambdaRuntimeFamily if f not in families)
    if missing:
        msg = f"no constraint for the Lambda runtime families: {', '.join(missing)}"
        raise VersionsSpecError(msg)
    entries = tuple(_entry(r, i, frozenset(ids)) for i, r in enumerate(_rows(doc, "entries")))
    keys = [(e.name, e.ecosystem) for e in entries]
    if len(keys) != len(set(keys)):
        dupes = sorted({f"{n} ({eco})" for n, eco in keys if keys.count((n, eco)) > 1})
        msg = f"entries listed twice: {', '.join(dupes)}"
        raise VersionsSpecError(msg)
    resolved: object = doc.get("resolved_at")
    return VersionsSpec(defaults, constraints, entries, str(resolved) if resolved is not None else None)


def load_spec(path: Path) -> VersionsSpec:
    """Read and check the central version file.

    Returns:
        Its typed view.

    """
    return check_document(read_document(path))
