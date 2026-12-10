"""Validate regression coverage, prepare a tree for its runs, confirm fresh evidence, and run deployed runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - The tool exists to run the mapped suite commands.
import sys
import time
import xml.etree.ElementTree as ET  # ruff: ignore[suspicious-xml-etree-import] - Bundled expat 2.7.4 mitigates entity expansion and external entities are never resolved.
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, Literal

from contracts import JsonObject, JsonValue, json_object
from gitutils import GitError, cmd_hash_files, deadline_scope, main_repository, out, separate_group, stop_process
from jsonartifact import read_artifact
from ledgermerge import merge
from ledgerstore import read_ledger, write_ledger
from setuprules import SetupCommand, SetupFindings, setup_findings

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

KINDS: Final[frozenset[str]] = frozenset({"unit", "contract", "integration", "nonfunctional"})
UNNEEDED_LAYER: Final = "The approved scope that wrote the regression ledger did not need this layer"
"""The reason of a layer the ledger leaves out, as the assessor is handed it."""
ORIGINS: Final[frozenset[str]] = frozenset({"task", "existing"})
EXISTING: Final = "existing"
TASK: Final = "task"
CITATION_WORD_CHARACTERS: Final = "A-Za-z0-9_-"
"""A citation token is bounded by none of these characters, so TR-12 never matches TR-120 and E1 never E11."""
PATH_BEFORE: Final[re.Pattern[str]] = re.compile(r"[^\s(\[`'\"]*$")
"""The path text written directly before a cited name: everything back to whitespace, a bracket or a quote."""
SLUG: Final[re.Pattern[str]] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")
"""A PRD or Epic slug, such as myagent-identity-bot-mitigation or ssbd-sego."""
OPENERS: Final = " \t\n([`'\""
"""Whitespace and opening brackets or quotes that may stand between a qualifying slug and the name it qualifies."""
NAME_REST: Final[re.Pattern[str]] = re.compile(r"[\w.-]*")
"""The rest of a cited file name after its stem, such as .criteria.md."""
NEXT_SOURCE: Final[re.Pattern[str]] = re.compile(
    r"[\w./-]+\.(?:md|json|ya?ml)\b|(?<![\w/.#-])[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}(?![\w/.-])",
)
"""The naming of the next source after a cited spec: another file, or a standalone PRD or Epic slug."""
CRITERION: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9])(AC|DOD)-(\d+)(?:\s*(?:\.\.\.?|\u2013|\u2014|\bto\b)\s*(?:(?:AC|DOD)-)?(\d+))?(?![0-9])",
)
"""An acceptance criterion or Definition of Done id, alone or as a range such as AC-1..AC-5."""
ARTIFACT_FOLDER: Final = "artifacts"
"""A spec path names its Epic's artifact folder in the segment after this one."""
EXECUTION_BUDGET_SECONDS: Final[int] = 500
OUTPUT_TAIL_BYTES: Final[int] = 16384
PASSED: Final = "passed"
FAILED: Final = "failed"
ERRORED: Final = "errored"
NOT_RUN: Final = "not run"
ABSENT: Final = "absent"
"""The outcome of a required layer of an existing requirement that does not bind the Task and has no mapping."""
REQUIRED_SOURCES_FILE: Final = "required-sources.json"
"""Where prepare records, beside its output, the Task's sources every scope must list in ``sourceFiles``."""
REQUIRED_SOURCES: Final = "requiredSources"
NAME_CHARACTERS: Final = r"\w./-"
"""A Task output named in a setup command is bounded by none of these characters."""
BUILD_PHASE: Final = "build"
"""A run the build executes: it needs nothing deployed."""
DEPLOYED_PHASE: Final = "deployed"
"""A run that needs deployed resources: story-deploy executes it after the Story's deploy verifies."""
PHASES: Final[frozenset[str]] = frozenset({BUILD_PHASE, DEPLOYED_PHASE})
DEPLOYED_RUNS: Final = "deployedRuns"
"""The ledger's obligations for after the deploy: each deployed run and the tests of it that bind the Story."""
WORKTREES_FOLDER: Final = ".worktrees"
"""The folder of a repository's main clone that holds its Story worktrees, one folder each."""
WORKTREE_DEPTH: Final[int] = 2
"""The path parts ``.worktrees/<name>`` that lead from the main clone to the top of one of its Story worktrees."""
SOURCE_FILES: Final = "sourceFiles"
"""The member of a plan and of the ledger that lists every source file read to establish the scope."""

type Mode = Literal["prepare", "check", "validate", "verify", "setup", "deployed", "merge-ledger"]
MODES: Final[dict[str, Mode]] = {
    "prepare": "prepare",
    "check": "check",
    "validate": "validate",
    "verify": "verify",
    "setup": "setup",
    "deployed": "deployed",
    "merge-ledger": "merge-ledger",
}


@dataclass(frozen=True, slots=True)
class CliArgs:
    """The validated command line."""

    mode: Mode
    plan: str
    ledger: str
    review: str | None
    source: list[str]
    approved_plan: str | None
    output: str
    tree: str | None
    repos: list[str]
    bindings: str | None = None
    citations: str | None = None
    required_sources: str | None = None
    own_outputs: tuple[str, ...] = ()
    base: str | None = None
    ours: str = ""
    theirs: str = ""


@dataclass(frozen=True, slots=True)
class JunitOutcome:
    """What one JUnit report shows: the test IDs that passed and failed, and its structural errors.

    A test ID reported more than once (one test run under several projects or configurations) passes only when
    every case of it passed, and fails when any case of it failed or errored.
    """

    passed: frozenset[str]
    failed: frozenset[str]
    errors: tuple[str, ...]


def _str(obj: JsonObject, key: str) -> str:
    """Read a required string field.

    Returns:
        The field's string value.

    Raises:
        TypeError: The field is not a string.

    """
    value: JsonValue = obj[key]
    if not isinstance(value, str):
        message: str = f"{key}: expected a string"
        raise TypeError(message)
    return value


def _obj(obj: JsonObject, key: str) -> JsonObject:
    """Read a required object field.

    Returns:
        The field's object value.

    Raises:
        TypeError: The field is not an object.

    """
    value: JsonValue = obj[key]
    if not isinstance(value, dict):
        message: str = f"{key}: expected an object"
        raise TypeError(message)
    return value


def _objs(obj: JsonObject, key: str) -> list[JsonObject]:
    """Read a required list-of-objects field.

    Returns:
        The field's objects.

    Raises:
        TypeError: The field is not a list of objects.

    """
    value: JsonValue = obj[key]
    if not isinstance(value, list):
        message: str = f"{key}: expected a list"
        raise TypeError(message)
    result: list[JsonObject] = []
    for item in value:
        if not isinstance(item, dict):
            message = f"{key}: expected a list of objects"
            raise TypeError(message)
        result.append(item)
    return result


def _strs(obj: JsonObject, key: str) -> list[str]:
    """Read a required list-of-strings field.

    Returns:
        The field's strings.

    Raises:
        TypeError: The field is not a list of strings.

    """
    value: JsonValue = obj[key]
    if not isinstance(value, list):
        message: str = f"{key}: expected a list"
        raise TypeError(message)
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            message = f"{key}: expected a list of strings"
            raise TypeError(message)
        result.append(item)
    return result


def _optional_objs(obj: JsonObject | None, key: str) -> list[JsonObject]:
    """Read an optional list-of-objects field, absent meaning empty.

    Returns:
        The field's objects, or an empty list when the object or field is absent.

    """
    if obj is None or key not in obj:
        return []
    return _objs(obj, key)


def _optional_strs(obj: JsonObject | None, key: str) -> list[str]:
    """Read an optional list-of-strings field, absent meaning empty.

    Returns:
        The field's strings, or an empty list when the object or field is absent.

    """
    if obj is None or key not in obj:
        return []
    return _strs(obj, key)


def _flag(obj: JsonObject, key: str) -> bool:
    """Read a required field by its JSON truthiness.

    Returns:
        Whether the field's value is truthy.

    """
    return bool(obj[key])


def read(path: str | Path) -> JsonObject:
    """Read an authoritative artifact, including publication receipts when present.

    Returns:
        The artifact's JSON object.

    """
    return json_object(read_artifact(Path(path)))


def write(path: str | Path, value: JsonValue) -> None:
    """Publish deterministic state atomically."""
    target: Path = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)


def _inside(source: Path, root: Path) -> Path | None:
    """Place a path under a root.

    Returns:
        The path relative to the root, or None when it lies outside it.

    """
    return source.relative_to(root) if source.is_relative_to(root) else None


def _in_worktree(inside_main: Path) -> bool:
    """Tell whether a path relative to the main clone lies inside one of its Story worktrees.

    Returns:
        True for ``.worktrees/<name>/<file>``.

    """
    return len(inside_main.parts) > WORKTREE_DEPTH and inside_main.parts[0] == WORKTREES_FOLDER


@dataclass(frozen=True, slots=True)
class Repository:
    """The tree a run works in and its repository's main clone, which together place the in-repository sources."""

    tree: Path
    """The top level of the working tree the run works in."""
    main: Path
    """The top level of the repository's main clone, whose ``.worktrees/<name>/`` folders hold its Story worktrees."""

    def key(self, value: str) -> str:
        """Name a requirement source the same way from every tree of the repository.

        A path inside the repository (the current tree, the main clone, or any ``.worktrees/<name>/`` worktree of
        the main clone) is named relative to the repository root; a relative path already is; any other path is
        named as written.

        Args:
            value: The source as a plan or ledger lists it.

        Returns:
            The repository-relative path of an in-repository source, otherwise the source unchanged.

        """
        source: Path = Path(value)
        if not source.is_absolute():
            return str(source)
        inside_main: Path | None = _inside(source, self.main)
        if inside_main is not None and _in_worktree(inside_main):
            return str(Path(*inside_main.parts[WORKTREE_DEPTH:]))
        inside_tree: Path | None = _inside(source, self.tree)
        if inside_tree is not None:
            return str(inside_tree)
        return value if inside_main is None else str(inside_main)

    def resolve(self, value: str) -> Path:
        """Find the file a requirement source names in the current tree.

        Args:
            value: The source as a plan or ledger lists it.

        Returns:
            The in-repository source's path in the current tree, or the source outside the repository.

        """
        placed: Path = Path(self.key(value))
        return placed if placed.is_absolute() else self.tree / placed

    def deleted(self, value: str) -> bool:
        """Tell whether a requirement source is an in-repository file the current tree no longer holds.

        The Story's own work deletes such a file; a source outside the repository is never one.

        Returns:
            True for an in-repository source with nothing at its path in the current tree.

        """
        return not Path(self.key(value)).is_absolute() and not self.resolve(value).exists()

    def placed(self, value: JsonValue) -> JsonValue:
        """Put every path of the repository that a run names into the current tree.

        A ledger reaches a tree with the paths of the tree it was written in. The main clone and any
        of its ``.worktrees/<name>/`` worktrees become the current tree, inside a command too; a path
        of another repository stays as written.

        Args:
            value: A run as the ledger holds it, or a value inside it.

        Returns:
            The value with those paths placed.

        """
        if isinstance(value, str):
            worktree: str = rf"/{re.escape(WORKTREES_FOLDER)}/[^/\s'\";:]+"
            pattern: str = rf"{re.escape(str(self.main))}(?:{worktree})?(?=[/\s'\";:)]|$)"
            return re.sub(pattern, lambda _: str(self.tree), value)
        if isinstance(value, list):
            return [self.placed(item) for item in value]
        return {name: self.placed(item) for name, item in value.items()} if isinstance(value, dict) else value

    def stored(self, sources: Sequence[str]) -> list[str]:
        """Name each source as the ledger records it, once each, in order.

        Returns:
            Each source's :meth:`key`, without repeats.

        """
        return list(dict.fromkeys(self.key(value) for value in sources))


def repository(start: Path) -> Repository:
    """Find the working tree holding a path and its repository's main clone.

    Args:
        start: A path in the tree, such as its regression ledger, which need not exist yet.

    Returns:
        The tree's top level and the main clone's top level, as git reports them.

    Raises:
        ValueError: No existing folder at or above the path is inside a git working tree.

    """
    folder: Path = next((candidate for candidate in (start, *start.parents) if candidate.is_dir()), start)
    tree: str | None = out(str(folder), "rev-parse", "--show-toplevel")
    if tree is None:
        message: str = f"{folder} is not inside a git working tree"
        raise ValueError(message)
    return Repository(tree=Path(tree), main=main_repository(tree))


def source_errors(paths: list[str], repo: Repository) -> list[str]:
    """Name each requirement source that is not an existing regular file once placed in the current tree.

    Returns:
        One error per such source; empty when every source is a readable file.

    """
    return [
        f"Requirement source is not a readable file: {value}" for value in paths if not repo.resolve(value).is_file()
    ]


def source_hashes(paths: list[str], repo: Repository) -> dict[str, str]:
    """Bind the actual source bytes, independent of model-authored evidence prose.

    Returns:
        The SHA-256 of each source file, keyed by its :meth:`Repository.key`, so a hash taken in one tree of the
        repository matches the same file's hash taken in another.

    Raises:
        ValueError: A source is not a readable file.

    """
    errors: list[str] = source_errors(paths, repo)
    if errors:
        raise ValueError(errors[0])
    return {repo.key(value): hashlib.sha256(repo.resolve(value).read_bytes()).hexdigest() for value in paths}


def without_origin(plan: JsonObject) -> JsonObject:
    """Drop each requirement's origin, which the gate derives from the Task's contract rather than keeps.

    Returns:
        The plan with every requirement as it is, less its ``origin``.

    """
    requirements: list[JsonValue] = [
        {key: value for key, value in requirement.items() if key != "origin"}
        for requirement in _objs(plan, "requirements")
    ]
    return {**plan, "requirements": requirements}


def required_layers_only(plan: JsonObject) -> JsonObject:
    """Keep, in each requirement's applicability, only the layers it needs: the ones a later plan is held to.

    Returns:
        The plan with every requirement's non-required layers left out.

    """
    requirements: list[JsonValue] = [
        {
            **requirement,
            "applicability": [layer for layer in _objs(requirement, "applicability") if _flag(layer, "required")],
        }
        for requirement in _objs(plan, "requirements")
    ]
    return {**plan, "requirements": requirements}


def every_layer(ledger: JsonObject) -> JsonObject:
    """Give each requirement of a ledger the disposition of every layer, as a plan states them.

    A layer the ledger leaves out (:func:`required_layers_only`) is one the approved scope did not need.

    Returns:
        The ledger with each such layer stated as not required, citing the requirement's own source.

    """
    requirements: list[JsonValue] = []
    for requirement in _objs(ledger, "requirements"):
        layers: list[JsonValue] = [*_objs(requirement, "applicability")]
        held: set[str] = {_str(layer, "kind") for layer in _objs(requirement, "applicability")}
        layers.extend(
            {
                "kind": kind,
                "required": False,
                "reason": UNNEEDED_LAYER,
                "sourceRefs": [_str(requirement, "sourceRef")],
            }
            for kind in sorted(KINDS - held)
        )
        requirements.append({**requirement, "applicability": layers})
    return {**ledger, "requirements": requirements}


def scope(plan: JsonObject) -> JsonObject:
    """Only mapping and execution configuration may change after scope approval.

    A requirement's origin is no part of the scope: the gate derives it (:func:`origins`), so a plan written
    before origins existed and its mapping written after compare equal. Discovery's ``evidence`` is no part of
    it either: it is model-authored prose, and the sources it describes are bound by :func:`source_hashes`.

    Returns:
        The plan fields that fix the approved scope.

    """
    stripped: JsonObject = without_origin(plan)
    discovery: JsonObject = {key: value for key, value in _obj(stripped, "discovery").items() if key != "evidence"}
    return {
        "components": stripped["components"],
        "discovery": discovery,
        "requirements": stripped["requirements"],
        "sourceFiles": stripped["sourceFiles"],
    }


def _token_found(text: str, token: str) -> list[int]:
    """Find a citation token as a whole token.

    Returns:
        The start offset of each occurrence.

    """
    pattern: str = rf"(?<![{CITATION_WORD_CHARACTERS}]){re.escape(token)}(?![{CITATION_WORD_CHARACTERS}])"
    return [match.start() for match in re.finditer(pattern, text)]


def _epic_folder(spec: PurePosixPath) -> str | None:
    """Name the Epic artifact folder a spec path runs through.

    Returns:
        The segment after ``artifacts``, or None when the path has none.

    """
    parts: tuple[str, ...] = spec.parts
    if ARTIFACT_FOLDER not in parts[:-1]:
        return None
    return parts[parts.index(ARTIFACT_FOLDER) + 1]


def _names_this_spec(before: str, spec: PurePosixPath) -> bool:
    """Report whether the path written before a spec's name points at this spec.

    A bare name, a path through the spec's Epic artifact folder, or a path ending in the spec's own folders
    names it; a path through any other folder names another Epic's spec of the same name. A bare name
    written directly after a PRD or Epic slug, or a path ending in one, other than this spec's Epic folder
    (whitespace or an opening bracket between them) names that PRD's or Epic's spec of the same name.

    Returns:
        True when the text names this spec.

    """
    found: re.Match[str] | None = PATH_BEFORE.search(before)
    written: tuple[str, ...] = tuple(
        part for part in PurePosixPath(found.group(0) if found else "").parts if part != "/"
    )
    epic: str | None = _epic_folder(spec)
    if written:
        folders: tuple[str, ...] = spec.parent.parts
        return (epic is not None and epic in written) or folders[len(folders) - len(written) :] == written
    words: list[str] = before.rstrip(OPENERS).split()
    qualifier: str = words[-1].rsplit("/", 1)[-1] if words else ""
    return SLUG.fullmatch(qualifier) is None or qualifier == epic


def criteria_ids(text: str) -> set[str]:
    """List the acceptance criterion and Definition of Done ids a text cites, ranges expanded.

    Returns:
        Each id, such as ``AC-3`` or ``DOD-1``; ``AC-1..AC-3`` gives AC-1, AC-2 and AC-3.

    """
    ids: set[str] = set()
    for match in CRITERION.finditer(text):
        kind: str = match.group(1)
        first: int = int(match.group(2))
        last: int = int(match.group(3)) if match.group(3) else first
        ids.update(f"{kind}-{number}" for number in range(first, max(first, last) + 1))
    return ids


def _cited_criteria(text: str, spec_path: str) -> set[str]:
    """Collect the criteria ids a text cites of one spec.

    Each naming of the spec governs the ids written after it, up to the naming of the next source (another
    file, or a standalone PRD or Epic slug) or the next naming of a spec of the same name, so ids written
    for another source are not this spec's.

    Returns:
        The ids cited of this spec; empty when the text never names it.

    """
    spec: PurePosixPath = PurePosixPath(spec_path.split("#", 1)[0])
    stem: str = spec.name.split(".", 1)[0]
    starts: list[int] = _token_found(text, stem) if stem else []
    ends: list[int] = [*starts[1:], len(text)][: len(starts)]
    return {
        criterion
        for start, end in zip(starts, ends, strict=True)
        if _names_this_spec(text[:start], spec)
        for criterion in criteria_ids(_governed(text[:end], start + len(stem)))
    }


def _governed(text: str, name_end: int) -> str:
    """Cut the text a cited spec name governs: from the end of its stem to the naming of the next source.

    Returns:
        The governed text, the rest of the name (such as ``.criteria.md#AC-3``) included.

    """
    rest: re.Match[str] | None = NAME_REST.match(text, name_end)
    after: int = rest.end() if rest else name_end
    following: re.Match[str] | None = NEXT_SOURCE.search(text, after)
    return text[name_end : following.start() if following else len(text)]


def cited(requirement: JsonObject, citations: JsonObject) -> bool:
    """Report whether the Task's contract cites a requirement as its own.

    A requirement is cited when its id or sourceRef holds one of the contract's requirement ids as a whole
    token, or when it names one of the Task's specs (:func:`_names_this_spec`) with an acceptance criterion or
    Definition of Done id the Task's bead lists as its own. The Tasks of a Story share their spec, so naming
    the spec alone, or citing a criterion another Task owns, is no citation.

    Args:
        requirement: One requirement of the plan.
        citations: The Task's contract citations: ``requirementIds``, ``specPaths``, ``acceptanceCriteria`` and
            ``definitionOfDone``.

    Returns:
        True when the contract cites it.

    """
    texts: tuple[str, str] = (_str(requirement, "id"), _str(requirement, "sourceRef"))
    if any(_token_found(text, token) for text in texts for token in _strs(citations, "requirementIds")):
        return True
    own: set[str] = {*_strs(citations, "acceptanceCriteria"), *_strs(citations, "definitionOfDone")}
    return any(_cited_criteria(text, spec) & own for text in texts for spec in _strs(citations, "specPaths"))


def origins(plan: JsonObject, citations: JsonObject) -> dict[str, str]:
    """Derive each requirement's effective origin.

    A requirement the Task's contract cites, or the plan marks task, is task; every other is existing. The
    derivation only raises: a plan cannot mark the Task's own criterion existing, and a missing origin is
    derived, never an error.

    Returns:
        The effective origin of each requirement id.

    """
    return {
        _str(r, "id"): TASK if r.get("origin") == TASK or cited(r, citations) else EXISTING
        for r in _objs(plan, "requirements")
    }


def origin_corrections(plan: JsonObject, effective: dict[str, str]) -> list[JsonValue]:
    """Name each requirement whose effective origin is not the one the plan states.

    Returns:
        One ``{requirementId, planned, effective}`` record per derived or raised origin.

    """
    return [
        {"requirementId": _str(r, "id"), "planned": r.get("origin"), "effective": effective[_str(r, "id")]}
        for r in _objs(plan, "requirements")
        if r.get("origin") != effective[_str(r, "id")]
    ]


NO_CITATIONS: Final[JsonObject] = {
    "requirementIds": [],
    "specPaths": [],
    "acceptanceCriteria": [],
    "definitionOfDone": [],
}
"""The citations of a check given none: only the origins the plan states make a requirement the Task's own."""


def read_citations(path: str) -> JsonObject:
    """Read the Task's contract citations.

    Returns:
        ``requirementIds``, ``specPaths``, ``acceptanceCriteria`` and ``definitionOfDone``, each a list of
        strings, absent meaning empty; a field that is not a list of strings raises TypeError.

    """
    document: JsonObject = json_object(json.loads(Path(path).read_text(encoding="utf-8")))
    fields: tuple[str, ...] = ("requirementIds", "specPaths", "acceptanceCriteria", "definitionOfDone")
    return {field: [*_optional_strs(document, field)] for field in fields}


def _discovery_errors(plan: JsonObject, requirements: list[JsonObject]) -> list[str]:
    """Check that discovery is evidenced and some impacted requirement needs tests.

    Returns:
        The discovery errors.

    """
    errors: list[str] = []
    discovery: JsonObject = _obj(plan, "discovery")
    if (
        not _flag(discovery, "priorRequirementsSearched")
        or not _flag(discovery, "sourceRefs")
        or not _str(discovery, "evidence").strip()
    ):
        errors.append("Prior product requirements and affected dependencies were not evidenced")
    if not _flag(plan, "sourceFiles"):
        errors.append("Requirement discovery has no physical source files")
    if not any(
        _flag(r, "impacted") and any(_flag(a, "required") for a in _objs(r, "applicability")) for r in requirements
    ):
        errors.append("Build has no impacted requirement with required test coverage")
    return errors


def _requirement_errors(plan: JsonObject, requirements: list[JsonObject], ids: list[str]) -> list[str]:
    """Check requirement identity, bindings and layer dispositions.

    Returns:
        The requirement errors.

    """
    errors: list[str] = []
    if not ids or len(ids) != len(set(ids)):
        errors.append("Requirement IDs must be nonempty, source-qualified and unique")
    component_ids: set[str] = {_str(c, "id") for c in _objs(plan, "components")}
    for r in requirements:
        rid: str = _str(r, "id")
        if (
            not _str(r, "sourceRef").strip()
            or not _flag(r, "componentIds")
            or not set(_strs(r, "componentIds")) <= component_ids
        ):
            errors.append(f"{rid}: missing source or component binding")
        if "origin" in r and r["origin"] not in ORIGINS:
            errors.append(f"{rid}: origin must be task or existing")
        layers: list[JsonObject] = _objs(r, "applicability")
        if {_str(a, "kind") for a in layers} != KINDS or len(layers) != len(KINDS):
            errors.append(f"{rid}: every test layer needs an applicability disposition")
        if any(not _str(a, "reason").strip() or not _flag(a, "sourceRefs") for a in layers):
            errors.append(f"{rid}: applicability lacks source evidence")
    return errors


def _run_errors(plan: JsonObject, ids: list[str]) -> list[str]:
    """Check run identity and what each mapping may claim of the run it names.

    Returns:
        The run errors.

    """
    errors: list[str] = []
    plan_runs: list[JsonObject] = _objs(plan, "runs")
    runs: dict[str, JsonObject] = {_str(r, "id"): r for r in plan_runs}
    if len(runs) != len(plan_runs):
        errors.append("Duplicate run IDs")
    errors.extend(
        f"{_str(r, 'id')}: phase must be {BUILD_PHASE} or {DEPLOYED_PHASE}"
        for r in plan_runs
        if r.get("phase") not in PHASES
    )
    for m in _objs(plan, "mappings"):
        req_id: str = _str(m, "requirementId")
        run: JsonObject | None = runs.get(_str(m, "runId"))
        if req_id not in ids or run is None:
            errors.append(f"{req_id}: mapping references unknown requirement or run {_str(m, 'runId')}")
        elif _str(run, "format") == "exitStatus" and (_str(m, "kind") != "nonfunctional" or _flag(m, "testIds")):
            errors.append(
                f"{req_id}/{_str(m, 'kind')}: exitStatus run {_str(run, 'id')} proves only the nonfunctional layer "
                "and names no tests",
            )
    return errors


def _layer_errors(requirement: JsonObject, kind: str, plan: JsonObject) -> list[str]:
    """Check that one layer of a requirement maps to a run in its repository; a junit run needs concrete tests.

    Returns:
        The layer's coverage errors; empty when the layer is mapped.

    """
    req_id: str = _str(requirement, "id")
    runs: dict[str, JsonObject] = {_str(r, "id"): r for r in _objs(plan, "runs")}
    matched: list[JsonObject] = [
        m for m in _objs(plan, "mappings") if _str(m, "requirementId") == req_id and _str(m, "kind") == kind
    ]
    if not matched:
        return [f"{req_id}/{kind}: no mapping to a run"]
    errors: list[str] = []
    for m in matched:
        run: JsonObject | None = runs.get(_str(m, "runId"))
        if run is None or run["repoPath"] != requirement["repoPath"]:
            errors.append(f"{req_id}/{kind}: mapping has no matching repository execution")
        elif _str(run, "format") == "junit" and not _flag(m, "testIds"):
            errors.append(f"{req_id}/{kind}: no concrete tests")
    return errors


@dataclass(frozen=True, slots=True)
class Obligations:
    """What binds the Task: the requirements it owns and the tests a completed build proved."""

    owned: frozenset[str] = frozenset()
    """The requirements whose effective origin is task."""
    held: frozenset[tuple[str, str]] = frozenset()
    """The proven ``(requirementId, testId)`` pairs (:func:`proven`)."""

    def binds(self, requirement: str) -> bool:
        """Tell whether a requirement binds the Task: it owns it, or it holds a proven test.

        Returns:
            True when the requirement is owned or proven.

        """
        return requirement in self.owned or any(pair[0] == requirement for pair in self.held)


NO_OBLIGATIONS: Final[Obligations] = Obligations()
"""No owned requirement and no proven test: the obligations of a plan checked without the Task's contract."""


@dataclass(frozen=True, slots=True)
class Coverage:
    """The coverage of the required layers: what fails the gate, and what is recorded for another Epic."""

    errors: list[str]
    """Each unmapped required layer of a requirement that binds the Task."""
    absent: list[JsonValue]
    """Each ``{requirementId, layer, outcome: absent}`` unmapped required layer of an impacted existing requirement
    that does not bind the Task: unbuilt work of the Epic that owns the requirement."""


def coverage(plan: JsonObject, obligations: Obligations) -> Coverage:
    """Hold the required layers of the requirements that bind the Task to a mapping, and record the others.

    A coverage obligation exists only for a requirement that binds the Task, as :func:`_judge` binds a test: one
    the Task owns (its effective task origins), checked as impacted whatever the plan's ``impacted`` says, and an
    impacted one holding a test a completed build proved (:func:`proven`). A required layer of any other impacted
    requirement with no mapping is recorded as absent for the requirement, never an error.

    Returns:
        The coverage errors and the absent layers.

    """
    errors: list[str] = []
    absent: list[JsonValue] = []
    for req in _objs(plan, "requirements"):
        req_id: str = _str(req, "id")
        if req_id not in obligations.owned and not _flag(req, "impacted"):
            continue
        gaps: dict[str, list[str]] = {
            _str(a, "kind"): _layer_errors(req, _str(a, "kind"), plan)
            for a in _objs(req, "applicability")
            if _flag(a, "required")
        }
        if obligations.binds(req_id):
            errors.extend(error for kind in sorted(gaps) for error in gaps[kind])
        else:
            absent.extend(
                {"requirementId": req_id, "layer": kind, "outcome": ABSENT} for kind in sorted(gaps) if gaps[kind]
            )
    return Coverage(errors=errors, absent=absent)


def _prior_mapping_errors(plan: JsonObject, previous: JsonObject | None, superseded: set[str]) -> list[str]:
    """Check that prior test mappings survive unless explicitly replaced or superseded.

    Returns:
        The prior-mapping errors.

    """
    errors: list[str] = []
    mappings: list[JsonObject] = _objs(plan, "mappings")
    for mapping in _optional_objs(previous, "mappings"):
        requirement_id: str = _str(mapping, "requirementId")
        if requirement_id in superseded:
            continue
        kind: str = _str(mapping, "kind")
        retained: set[str] = {
            test
            for m in mappings
            if _str(m, "requirementId") == requirement_id and _str(m, "kind") == kind
            for test in _strs(m, "testIds")
        }
        replaced: set[str] = {
            _str(replacement, "oldTestId")
            for replacement in _optional_objs(plan, "replacements")
            if _str(replacement, "requirementId") == requirement_id
            and _str(replacement, "kind") == kind
            and _str(replacement, "reason").strip()
            and _flag(replacement, "newTestIds")
            and set(_strs(replacement, "newTestIds")) <= retained
        }
        if not set(_strs(mapping, "testIds")) <= retained | replaced:
            errors.append(f"{requirement_id}: prior test mapping removed without explicit supersession")
    return errors


def _prior_layer_errors(
    requirements: list[JsonObject],
    old: dict[str, JsonObject],
    ids: list[str],
    superseded: set[str],
) -> list[str]:
    """Check that a previously required layer stays required unless superseded.

    Returns:
        The prior-layer errors.

    """
    errors: list[str] = []
    for req_id in old.keys() & set(ids):
        now: JsonObject = next(r for r in requirements if _str(r, "id") == req_id)
        authorized: bool = req_id in superseded
        now_layers: list[JsonObject] = _objs(now, "applicability")
        errors.extend(
            f"{req_id}: previously required layer removed without supersession"
            for layer in _objs(old[req_id], "applicability")
            if _flag(layer, "required")
            and not any(_str(a, "kind") == _str(layer, "kind") and _flag(a, "required") for a in now_layers)
            and not authorized
        )
    return errors


def _superseded(requirements: list[JsonObject]) -> set[str]:
    """List the prior requirement IDs the plan's requirements supersede with a source and a reason.

    Returns:
        The superseded requirement IDs.

    """
    return {
        _str(s, "id")
        for r in requirements
        for s in _objs(r, "supersedes")
        if _str(s, "sourceRef").strip() and _str(s, "reason").strip()
    }


def _passed_pairs(mappings: list[JsonObject], execution: list[JsonObject]) -> set[tuple[str, str]]:
    """Pair each mapped test with its requirement where the execution records it passing in the mapping's run.

    Returns:
        The ``(requirementId, testId)`` pairs whose test passed.

    """
    passed: set[tuple[str, str]] = {
        (_str(record, "runId"), test) for record in execution for test in _optional_strs(record, "passedTestIds")
    }
    return {
        (_str(mapping, "requirementId"), test)
        for mapping in mappings
        for test in _strs(mapping, "testIds")
        if (_str(mapping, "runId"), test) in passed
    }


def proven(previous: JsonObject | None, plan: JsonObject) -> frozenset[tuple[str, str]]:
    """List the tests a completed build proved for each requirement: the pairs that bind every later Task.

    The ledger is written only by a verification that passed. Its ``proven`` list carries every pair proven so
    far, and a test its mappings name for a requirement and its execution records as passed in that mapping's
    run is proven too, which also reads a ledger written before the list existed. A test the plan's
    ``replacements`` name as replacing a proven test of the same requirement is proven in its place. A
    requirement the plan supersedes binds no longer.

    Args:
        previous: The previous ledger, when there is one.
        plan: The final regression mapping.

    Returns:
        Each proven ``(requirementId, testId)`` pair.

    """
    held: set[tuple[str, str]] = {
        (_str(pair, "requirementId"), _str(pair, "testId")) for pair in _optional_objs(previous, "proven")
    }
    held |= _passed_pairs(_optional_objs(previous, "mappings"), _optional_objs(previous, "execution"))
    renamed: set[tuple[str, str]] = {
        (_str(replacement, "requirementId"), new)
        for replacement in _optional_objs(plan, "replacements")
        if (_str(replacement, "requirementId"), _str(replacement, "oldTestId")) in held
        for new in _strs(replacement, "newTestIds")
    }
    dropped: set[str] = _superseded(_objs(plan, "requirements"))
    return frozenset(pair for pair in held | renamed if pair[0] not in dropped)


def proven_record(held: frozenset[tuple[str, str]], plan: JsonObject, evidence: list[JsonValue]) -> list[JsonValue]:
    """Write the ledger's ``proven`` list after a verification that passed.

    The pairs proven before (:func:`proven`) and the pairs whose test passed in this verification, each kept while
    the plan still maps its test to its requirement.

    Returns:
        Each ``{requirementId, testId}`` pair, sorted.

    """
    mappings: list[JsonObject] = _objs(plan, "mappings")
    mapped: set[tuple[str, str]] = {(_str(m, "requirementId"), test) for m in mappings for test in _strs(m, "testIds")}
    records: list[JsonObject] = [record for record in evidence if isinstance(record, dict)]
    kept: frozenset[tuple[str, str]] = (held | _passed_pairs(mappings, records)) & mapped
    return [{"requirementId": requirement, "testId": test} for requirement, test in sorted(kept)]


def required_source_errors(plan: JsonObject, bounds: TaskBounds) -> list[str]:
    """Name each of the Task's required sources the plan's ``sourceFiles`` omits.

    A source listed by its path in another tree of the same repository, or relative to the repository root,
    lists the same file.

    Returns:
        One error per omitted source, naming its path.

    """
    place: Callable[[str], str] = bounds.repository.key if bounds.repository is not None else str
    listed: set[str] = {place(source) for source in _strs(plan, SOURCE_FILES)}
    return [
        f"Required Task source omitted from sourceFiles: {source}"
        for source in bounds.required
        if place(source) not in listed
    ]


def _names(command: str, name: str) -> bool:
    """Tell whether a command names a resource as a whole token.

    Returns:
        True when ``name`` occurs in ``command`` bounded by no name character.

    """
    bounded: str = rf"(?<![{NAME_CHARACTERS}]){re.escape(name)}(?![{NAME_CHARACTERS}])"
    return re.search(bounded, command) is not None


def own_output_errors(plan: JsonObject, outputs: Sequence[str]) -> list[str]:
    """Name each setup command that needs a resource the Task itself creates.

    The baseline runs every setup before the Task's change exists, so a setup that reads the Task's
    own deployed stack, parameter or table can never pass there.

    Returns:
        One error per setup command and Task output it names.

    """
    commands: list[tuple[str, str]] = [
        (_str(run, "id"), _str(setup, "command")) for run in _objs(plan, "runs") for setup in _objs(run, "setup")
    ]
    return [
        f"{run_id}: setup `{command}` needs {name}, which this Task itself creates: "
        "a baseline setup may not depend on the Task's own outputs"
        for run_id, command in commands
        for name in outputs
        if _names(command, name)
    ]


def deferred(run: JsonObject) -> bool:
    """Tell whether a run needs deployed resources, so the build leaves it to story-deploy.

    Returns:
        True for a run of phase deployed.

    """
    return run.get("phase") == DEPLOYED_PHASE


def plan_setups(plan: JsonObject) -> SetupFindings:
    """Judge every setup command of the plan's runs (:func:`setuprules.setup_findings`).

    Returns:
        One error per refused setup command, and the packages ad-hoc installs name.

    """
    return setup_findings(
        [
            SetupCommand(_str(run, "id"), Path(_str(run, "repoPath")), _str(setup, "command"))
            for run in _objs(plan, "runs")
            for setup in _objs(run, "setup")
        ],
    )


@dataclass(frozen=True, slots=True)
class TaskBounds:
    """What the Task itself fixes for its scope: the sources it must list and the resources it creates."""

    required: tuple[str, ...] = ()
    """The Task's sources ``sourceFiles`` must list."""
    outputs: tuple[str, ...] = ()
    """The names of the resources the Task itself creates, which no setup may need."""
    repository: Repository | None = None
    """The repository that places in-repository sources; None compares sources as written."""


NO_BOUNDS: Final[TaskBounds] = TaskBounds()
"""No required source and no Task output: the bounds of a plan checked without the Task's preparation."""


def validate(
    plan: JsonObject,
    previous: JsonObject | None = None,
    *,
    complete: bool = False,
    obligations: Obligations = NO_OBLIGATIONS,
    bounds: TaskBounds = NO_BOUNDS,
) -> list[str]:
    """Reject incomplete discovery, missing old obligations, and unmapped layers.

    Args:
        plan: The regression plan or final mapping.
        previous: The previous ledger, when there is one.
        complete: Whether the mapping must cover every required layer (the final mapping).
        obligations: What binds the Task (:func:`coverage`): each owned requirement is covered as impacted, and an
            impacted requirement holding a proven test is covered too.
        bounds: The Task's sources the plan must list and the resources it creates.

    Returns:
        Every validation error; empty when the plan is acceptable.

    """
    requirements: list[JsonObject] = _objs(plan, "requirements")
    errors: list[str] = _discovery_errors(plan, requirements)
    errors.extend(required_source_errors(plan, bounds))
    errors.extend(own_output_errors(plan, bounds.outputs))
    errors.extend(plan_setups(plan).errors)
    ids: list[str] = [_str(r, "id") for r in requirements]
    errors.extend(_requirement_errors(plan, requirements, ids))
    errors.extend(_run_errors(plan, ids))
    old: dict[str, JsonObject] = {_str(r, "id"): r for r in _optional_objs(previous, "requirements")}
    superseded: set[str] = _superseded(requirements)
    errors.extend(
        f"{missing}: prior requirement dropped without explicit supersession"
        for missing in old.keys() - set(ids) - superseded
    )
    if old and _flag(_obj(plan, "discovery"), "greenfield"):
        errors.append("Existing cumulative requirements contradict greenfield declaration")
    if complete:
        errors.extend(coverage(plan, obligations).errors)
        errors.extend(_prior_mapping_errors(plan, previous, superseded))
        errors.extend(_prior_layer_errors(requirements, old, ids, superseded))
    return errors


def _case_state(case: ET.Element) -> str:
    """Classify one JUnit test case.

    Returns:
        ERRORED when it holds an error, FAILED when it holds a failure, PASSED when it executed and was not
        skipped, else NOT_RUN.

    """
    if case.find("error") is not None:
        return ERRORED
    if case.find("failure") is not None:
        return FAILED
    executed: bool = case.get("status", "run").lower() in {"run", "passed", "success"} and case.get(
        "result",
        "completed",
    ).lower() in {"completed", "passed", "success"}
    if executed and case.find("skipped") is None:
        return PASSED
    return NOT_RUN


def junit_results(report: Path, run_id: str) -> JunitOutcome:
    """Parse the executed cases of a JUnit report; an error outside any test case fails closed.

    Returns:
        The passing and failing test IDs and the report's structural errors.

    """
    tree: ET.ElementTree[ET.Element] = ET.parse(report)  # ruff: ignore[suspicious-xml-element-tree-usage] - Bundled expat 2.7.4 mitigates entity expansion and external entities are never resolved.
    errors: list[str] = []
    if tree.getroot().tag not in {"testsuites", "testsuite"}:
        errors.append(f"{run_id}: unsupported JUnit root")
    errors.extend(
        f"{run_id}: suite reports an error outside its test cases"
        for suite in (node for node in tree.iter() if node.tag in {"testsuite", "testsuites"})
        if suite.find("error") is not None
    )
    states: dict[str, set[str]] = {}
    for case in tree.iter("testcase"):
        states.setdefault(f"{case.get('classname', '')}::{case.get('name', '')}", set()).add(_case_state(case))
    return JunitOutcome(
        passed=frozenset(test for test, seen in states.items() if seen == {PASSED}),
        failed=frozenset(test for test, seen in states.items() if seen & {FAILED, ERRORED}),
        errors=tuple(errors),
    )


def _report_path(run: JsonObject, root: Path) -> Path:
    """Resolve and check a junit run's report path.

    Returns:
        The resolved report path under the repository's report folder.

    Raises:
        ValueError: The report is not a regular XML file under the report folder.

    """
    report: Path = Path(_str(run, "reportPath"))
    if not report.is_absolute():
        report = root / report
    report = report.resolve()
    if (
        not report.is_relative_to(root / ".agent-workforce" / "reports")
        or report.suffix != ".xml"
        or (report.exists() and not report.is_file())
    ):
        message: str = "JUnit report must be a regular XML file under .agent-workforce/reports"
        raise ValueError(message)
    return report


def _tree_digest(root: Path, state: Execution) -> str:
    """Hash the repository tree as tested, within what is left of the execution budget.

    Returns:
        The tree digest gitutils reports.

    """
    with deadline_scope(state.remaining()):
        return cmd_hash_files(argparse.Namespace(tree=str(root), files=[]))["treeDigest"]


def _output_tail(log: Path) -> tuple[int, str]:
    """Read the size of a command's output log and its last OUTPUT_TAIL_BYTES.

    Returns:
        The log's size in bytes and its tail, decoded as UTF-8 with undecodable bytes replaced.

    """
    size: int = log.stat().st_size
    with log.open("rb") as handle:
        handle.seek(max(0, size - OUTPUT_TAIL_BYTES))
        return size, handle.read().decode("utf-8", errors="replace")


def _wait(process: subprocess.Popen[str], limit: int, *, own_group: bool) -> int | None:
    """Wait for a command, then make sure it and every process it started have stopped.

    An interruption stops the command the same way before it propagates.

    Returns:
        The exit status, or None when the command ran out of time and was stopped.

    """
    try:
        return process.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        return None
    finally:
        stop_process(process, own_group=own_group)


@dataclass(slots=True)
class Execution:
    """The state one verification shares across its runs."""

    folder: Path
    deadline: float
    setups: dict[tuple[str, str], int]

    def remaining(self) -> int:
        """Seconds left of the execution budget.

        Returns:
            The remaining seconds.

        Raises:
            ValueError: The budget is exhausted.

        """
        left: int = int(self.deadline - time.monotonic())
        if left <= 0:
            message: str = "Regression execution time budget exhausted; evidence retained"
            raise ValueError(message)
        return left

    def shell(self, command: str, root: Path, record: str, context: JsonObject) -> int:
        """Run one command with /bin/sh in the repository, streaming its output to durable logs.

        The complete stdout and stderr go to `<record stem>.stdout.log` and `.stderr.log` beside the
        record as the command writes them, so memory stays bounded and a timed-out command leaves its
        partial output. The record names both logs and holds their sizes and last OUTPUT_TAIL_BYTES.

        Returns:
            The command's exit status.

        Raises:
            ValueError: The command ran out of the execution budget; it was stopped and its record and
                partial output are kept.

        """
        limit: int = self.remaining()
        self.folder.mkdir(parents=True, exist_ok=True)
        stem: str = Path(record).stem
        stdout_log: Path = self.folder / f"{stem}.stdout.log"
        stderr_log: Path = self.folder / f"{stem}.stderr.log"
        own_group: bool = separate_group()
        with (
            stdout_log.open("w", encoding="utf-8") as stdout_file,
            stderr_log.open("w", encoding="utf-8") as stderr_file,
        ):
            process: subprocess.Popen[str] = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - The reviewed plan's commands run by design.
                ["/bin/sh", "-c", command],
                cwd=root,
                stdout=stdout_file,
                stderr=stderr_file,
                text=True,
                process_group=0 if own_group else None,
            )
            exit_code: int | None = _wait(process, limit, own_group=own_group)
        stdout_bytes, stdout_tail = _output_tail(stdout_log)
        stderr_bytes, stderr_tail = _output_tail(stderr_log)
        write(
            self.folder / record,
            {
                **context,
                "command": command,
                "exitCode": exit_code,
                "timedOut": exit_code is None,
                "stdoutLog": str(stdout_log),
                "stderrLog": str(stderr_log),
                "stdoutBytes": stdout_bytes,
                "stderrBytes": stderr_bytes,
                "stdoutTail": stdout_tail,
                "stderrTail": stderr_tail,
            },
        )
        if exit_code is None:
            message: str = (
                f"`{command}` did not finish within {limit}s of the regression execution budget and was stopped;"
                f" its partial output is kept in {self.folder / record}"
            )
            raise ValueError(message)
        return exit_code


@dataclass(frozen=True, slots=True)
class Verification:
    """What one verification needs besides its runs: the plan's mappings and what binds the Task.

    ``origins`` is :func:`origins`; ``proven`` is :func:`proven`.
    """

    state: Execution
    mappings: list[JsonObject]
    origins: dict[str, str]
    proven: frozenset[tuple[str, str]]


def execute(
    plan: JsonObject,
    folder: Path,
    effective: dict[str, str],
    held: frozenset[tuple[str, str]],
) -> tuple[list[str], list[JsonValue]]:
    """Run each run mapped to an impacted or Task-owned requirement, or holding a proven test, after its setup.

    Exit zero alone never establishes per-test coverage of a junit run.

    Args:
        plan: The final regression mapping.
        folder: Where the evidence is written.
        effective: The origins (:func:`origins`).
        held: The proven pairs (:func:`proven`).

    Returns:
        The execution errors and the per-run evidence records.

    """
    state: Execution = Execution(folder=folder, deadline=time.monotonic() + EXECUTION_BUDGET_SECONDS, setups={})
    verification: Verification = Verification(
        state=state,
        mappings=_objs(plan, "mappings"),
        origins=effective,
        proven=held,
    )
    evidence: list[JsonValue] = []
    errors: list[str] = []
    needed: set[str] = _needed(plan, effective, held)
    for index, run in enumerate(_objs(plan, "runs")):
        if _str(run, "id") not in needed or deferred(run):
            continue
        run_errors, record = _execute_run(run, index, verification)
        errors.extend(run_errors)
        evidence.append(record)
    return errors, evidence


def _needed(plan: JsonObject, effective: dict[str, str], held: frozenset[tuple[str, str]]) -> set[str]:
    """Name the runs mapped to an impacted or Task-owned requirement, or holding a proven test.

    Returns:
        The run IDs.

    """
    impacted: set[str] = {
        _str(r, "id")
        for r in _objs(plan, "requirements")
        if _flag(r, "impacted") or effective.get(_str(r, "id")) == TASK
    }
    return {
        _str(m, "runId")
        for m in _objs(plan, "mappings")
        if _str(m, "requirementId") in impacted or {(_str(m, "requirementId"), t) for t in _strs(m, "testIds")} & held
    }


def _carried_obligations(previous: JsonObject | None, mappings: list[JsonObject]) -> dict[str, set[str]]:
    """Read the previous ledger's deployed-run obligations that the plan still maps.

    Returns:
        Each carried run's binding tests that a mapping of the plan still names for it.

    """
    return {
        _str(entry, "runId"): set(_strs(entry, "testIds")) & _tests_of(mappings, _str(entry, "runId")).keys()
        for entry in _optional_objs(previous, DEPLOYED_RUNS)
    }


def deployed_obligations(
    plan: JsonObject,
    previous: JsonObject | None,
    effective: dict[str, str],
    held: frozenset[tuple[str, str]],
) -> list[JsonValue]:
    """Record what story-deploy must prove of each deployed run after the Story's deploy verifies.

    A deployed run is owed when the build would have run it (:func:`_needed`) or an earlier ledger owed it.
    Its binding tests are the ones the build would have held the Task to (:func:`_binding`), with the binding
    tests earlier ledgers owed that the plan still maps; an exitStatus run binds through its exit status alone.

    Returns:
        One ``{runId, testIds}`` per owed deployed run, in plan order.

    """
    needed: set[str] = _needed(plan, effective, held)
    mappings: list[JsonObject] = _objs(plan, "mappings")
    carried: dict[str, set[str]] = _carried_obligations(previous, mappings)
    owed: list[str] = [
        _str(run, "id")
        for run in _objs(plan, "runs")
        if deferred(run) and (_str(run, "id") in needed or _str(run, "id") in carried)
    ]
    return [
        {
            "runId": run_id,
            "testIds": [*sorted(_bound_tests(mappings, run_id, effective, held) | carried.get(run_id, set()))],
        }
        for run_id in owed
    ]


def _bound_tests(
    mappings: list[JsonObject],
    run_id: str,
    effective: dict[str, str],
    held: frozenset[tuple[str, str]],
) -> set[str]:
    """Name a run's mapped tests that bind the Task: its own requirement's, and the proven ones.

    Returns:
        The binding test IDs.

    """
    owned, proven_tests = _binding(_tests_of(mappings, run_id), effective, held)
    return set(owned | proven_tests)


def execute_deployed(ledger: JsonObject, repo: Repository, folder: Path) -> tuple[list[str], list[JsonValue]]:
    """Run each deployed run the ledger owes, after its setup, in the current tree against what is now deployed.

    Each owed run's binding tests must pass; an exitStatus run must exit zero. A mapped test that binds
    nothing and does not pass is recorded as unmet, as the build records it.

    Args:
        ledger: The Story's ledger.
        repo: The tree the ledger is in, where its runs of that repository execute (:meth:`Repository.placed`).
        folder: Where the evidence is written.

    Returns:
        The execution errors and the per-run evidence records.

    """
    state: Execution = Execution(folder=folder, deadline=time.monotonic() + EXECUTION_BUDGET_SECONDS, setups={})
    mappings: list[JsonObject] = _objs(ledger, "mappings")
    runs: dict[str, tuple[int, JsonObject]] = {
        _str(run, "id"): (index, run) for index, run in enumerate(_objs(ledger, "runs")) if deferred(run)
    }
    errors: list[str] = []
    evidence: list[JsonValue] = []
    for entry in _optional_objs(ledger, DEPLOYED_RUNS):
        run_id: str = _str(entry, "runId")
        found: tuple[int, JsonObject] | None = runs.get(run_id)
        if found is None:
            errors.append(f"{run_id}: the ledger owes this deployed run but holds no deployed run of that id")
            continue
        linked: dict[str, set[str]] = _tests_of(mappings, run_id)
        proven_pairs: frozenset[tuple[str, str]] = frozenset(
            (requirement, test) for test in _strs(entry, "testIds") for requirement in linked.get(test, set())
        )
        verification: Verification = Verification(state=state, mappings=mappings, origins={}, proven=proven_pairs)
        run_errors, record = _execute_run(json_object(repo.placed(found[1])), found[0], verification)
        errors.extend(run_errors)
        evidence.append(record)
    return errors, evidence


def collected(evidence: list[JsonValue], name: str) -> list[JsonValue]:
    """Collect one list field of every run record, in run order.

    Returns:
        The entries of each record's ``name`` list.

    """
    values: list[JsonValue] = [record.get(name) for record in evidence if isinstance(record, dict)]
    return [entry for value in values if isinstance(value, list) for entry in value]


def prepare_tree(plan: JsonObject, tree: Path, repos: list[str], folder: Path) -> tuple[list[str], list[JsonValue]]:
    """Run, in ``tree``, the setup of every run of the plan that runs in that tree or in one of ``repos``.

    Each command runs once, in plan order, as verify runs it (:func:`_setup_errors`), so a suite
    run in the tree finds the preconditions the reviewed plan declares.

    Returns:
        The setup errors and the setup records.

    """
    state: Execution = Execution(folder=folder, deadline=time.monotonic() + EXECUTION_BUDGET_SECONDS, setups={})
    root: Path = tree.resolve()
    held: set[Path] = {root, *(Path(repo).resolve() for repo in repos)}
    errors: list[str] = []
    records: list[JsonValue] = []
    for index, run in enumerate(_objs(plan, "runs")):
        if deferred(run) or Path(_str(run, "repoPath")).resolve() not in held:
            continue
        run_errors, run_records = _setup_errors(run, f"run-{index}", root, state)
        records.extend(run_records)
        if run_errors:
            errors.extend(run_errors)
            break
    return errors, records


def _setup_errors(run: JsonObject, label: str, root: Path, state: Execution) -> tuple[list[str], list[JsonValue]]:
    """Run the run's setup commands in order, each once per repository per verification.

    Args:
        run: The run whose setup is run.
        label: The stem of each setup record's name, unique to the run and the tree it runs in.
        root: The tree the setup runs in.
        state: The verification's shared execution state.

    Returns:
        The setup errors (the first failing command stops the setup) and the setup records.

    """
    run_id: str = _str(run, "id")
    records: list[JsonValue] = []
    for position, setup in enumerate(_objs(run, "setup")):
        command: str = _str(setup, "command")
        key: tuple[str, str] = (str(root), command)
        if key not in state.setups:
            record: str = f"{label}-setup-{position}.json"
            state.setups[key] = state.shell(command, root, record, {"runId": run_id, "setup": setup})
            records.append({"command": command, "exitCode": state.setups[key], "output": str(state.folder / record)})
        if state.setups[key] != 0:
            return [f"{run_id}: setup `{command}` exited {state.setups[key]}; the run did not execute"], records
    return [], records


def _fresh_report(run: JsonObject, root: Path) -> Path | None:
    """Resolve a junit run's report path and remove any stale report there.

    Returns:
        The report path, or None for an exitStatus run.

    """
    if _str(run, "format") != "junit":
        return None
    report: Path = _report_path(run, root)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    return report


def _archive(report: Path, archived: Path, run_id: str) -> JunitOutcome | None:
    """Move a fresh report into the evidence folder.

    Returns:
        None when the command wrote no report; otherwise what the report shows, parsed before it is moved.

    """
    if not report.is_file():
        return None
    outcome: JunitOutcome = junit_results(report, run_id)
    archived.write_bytes(report.read_bytes())
    report.unlink()
    return outcome


def _execute_run(run: JsonObject, index: int, verification: Verification) -> tuple[list[str], JsonObject]:
    """Run one mapped run after its setup and archive its output and, for a junit run, its report.

    Returns:
        The run's errors and its evidence record.

    """
    state: Execution = verification.state
    run_id: str = _str(run, "id")
    root: Path = Path(_str(run, "repoPath")).resolve()
    report: Path | None = _fresh_report(run, root)
    errors, setups = _setup_errors(run, f"run-{index}", root, state)
    record: JsonObject = {"runId": run_id, "format": _str(run, "format"), "setup": setups}
    if errors:
        return errors, record
    revision: str = _tree_digest(root, state)
    output: str = f"run-{index}.json"
    exit_code: int = state.shell(_str(run, "command"), root, output, {"run": run})
    record |= {"output": str(state.folder / output), "testedTreeDigest": revision, "exitCode": exit_code}
    if report is None:
        return ([f"{run_id}: check exited {exit_code}"] if exit_code else []), record
    archived: Path = state.folder / f"run-{index}.xml"
    outcome: JunitOutcome | None = _archive(report, archived, run_id)
    if outcome is None:
        return [f"{run_id}: missing fresh JUnit report"], record
    record |= {
        "report": str(archived),
        "reportSha256": hashlib.sha256(archived.read_bytes()).hexdigest(),
        "passedTestIds": [*sorted(outcome.passed)],
        "failedTestIds": [*sorted(outcome.failed)],
    }
    judged_errors, judged = _judge(run_id, exit_code, outcome, verification)
    return [*outcome.errors, *judged_errors], record | judged


def _tests_of(mappings: list[JsonObject], run_id: str) -> dict[str, set[str]]:
    """Map each test ID a run's mappings name to the requirements mapped to it.

    Returns:
        The requirement IDs of each mapped test of the run.

    """
    linked: dict[str, set[str]] = {}
    pairs: list[tuple[str, str]] = [
        (test, _str(m, "requirementId")) for m in mappings if _str(m, "runId") == run_id for test in _strs(m, "testIds")
    ]
    for test, requirement in pairs:
        linked.setdefault(test, set()).add(requirement)
    return linked


def _binding(
    linked: dict[str, set[str]],
    origins: dict[str, str],
    proven_pairs: frozenset[tuple[str, str]],
) -> tuple[frozenset[str], frozenset[str]]:
    """Split a run's mapped tests into the Task's own and the proven ones, the two kinds that bind the Task.

    Returns:
        The tests mapped to a requirement of effective origin task, and the other tests a completed build proved
        for a requirement they are mapped to.

    """
    owned: frozenset[str] = frozenset(
        test for test, requirements in linked.items() if any(origins.get(r) == TASK for r in requirements)
    )
    held: frozenset[str] = frozenset(
        test for test, requirements in linked.items() if any((r, test) in proven_pairs for r in requirements)
    )
    return owned, held - owned


def _judge(
    run_id: str,
    exit_code: int,
    outcome: JunitOutcome,
    verification: Verification,
) -> tuple[list[str], JsonObject]:
    """Hold the Task to its own requirements in full and to existing ones only as far as the pipeline proved them.

    A mapped test binds the Task when a requirement it is mapped to is the Task's own, or when a completed build
    proved it for such a requirement (:func:`proven`); it must pass. Every other mapped test belongs to an existing
    requirement the pipeline never proved: one that does not pass is recorded as unmet for the requirement, and a
    failing test no requirement maps is recorded as unmapped, neither as this Task's failure.

    Returns:
        The errors, and the record fields of the unmet requirements and the unmapped failing tests.

    """
    linked: dict[str, set[str]] = _tests_of(verification.mappings, run_id)
    owned, held = _binding(linked, verification.origins, verification.proven)
    errors: list[str] = [
        f"{run_id}: test of the Task's own requirement failed: {test}" for test in sorted(outcome.failed & owned)
    ]
    errors.extend(
        f"{run_id}: test of an existing requirement a completed build proved failed: {test}"
        for test in sorted(outcome.failed & held)
    )
    errors.extend(
        f"{run_id}: mapped test not executed successfully: {test}"
        for test in sorted((owned | held) - outcome.passed - outcome.failed)
    )
    if exit_code and not outcome.failed:
        errors.append(f"{run_id}: exited {exit_code} with no failing test in its report")
    unmet: list[JsonValue] = [
        {"requirementId": requirement, "testId": test, "outcome": FAILED if test in outcome.failed else NOT_RUN}
        for test in sorted(linked.keys() - owned - held - outcome.passed)
        for requirement in sorted(linked[test])
    ]
    unmapped: list[JsonValue] = [*sorted(outcome.failed - linked.keys())]
    return errors, {"unmet": unmet, "unmappedFailing": unmapped}


def _optional_arg(value: object, name: str) -> str | None:
    """Narrow an optional string command-line value.

    Returns:
        The value, or None when it was not given.

    Raises:
        TypeError: The value is neither a string nor None.

    """
    if value is None or isinstance(value, str):
        return value
    message: str = f"--{name}: expected a string"
    raise TypeError(message)


def _strings_arg(value: object, name: str) -> tuple[str, ...]:
    """Narrow a repeatable string command-line value.

    Returns:
        The strings, in the order given.

    Raises:
        TypeError: The value is not a list of strings.

    """
    if not isinstance(value, list):
        message: str = f"--{name}: expected strings"
        raise TypeError(message)
    strings: tuple[str, ...] = tuple(item for item in value if isinstance(item, str))
    if len(strings) != len(value):
        message = f"--{name}: expected strings"
        raise TypeError(message)
    return strings


def _parse_args() -> CliArgs:
    """Parse and narrow the command line.

    Returns:
        The validated command line.

    Raises:
        TypeError: argparse produced a value outside the declared types.

    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(__doc__)
    parser.add_argument("mode", choices=list(MODES))
    parser.add_argument("--plan", help="every mode but merge-ledger")
    parser.add_argument("--ledger", help="every mode but merge-ledger")
    parser.add_argument("--base", help="merge-ledger: the version both sides came from; left out when there is none")
    parser.add_argument("--ours", help="merge-ledger: our version")
    parser.add_argument("--theirs", help="merge-ledger: their version")
    parser.add_argument("--review")
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--approved-plan")
    parser.add_argument("--bindings", help="Source seal written by scope validation, preserved across journal steps")
    parser.add_argument("--output", required=True)
    parser.add_argument("--tree")
    parser.add_argument("--repo", action="append", default=[])
    parser.add_argument(
        "--required-sources",
        help="check, validate and verify: the file prepare wrote naming the Task's sources sourceFiles must list",
    )
    parser.add_argument(
        "--own-output",
        action="append",
        default=[],
        help="check, validate and verify: the name of a resource the Task itself creates, which no setup may need",
    )
    parser.add_argument(
        "--citations",
        help="check and verify: a JSON file of the Task's contract citations, "
        "{requirementIds, specPaths, acceptanceCriteria, definitionOfDone}",
    )
    args: argparse.Namespace = parser.parse_args()
    mode: object = args.mode
    plan: str | None = _optional_arg(args.plan, "plan")
    ledger: str | None = _optional_arg(args.ledger, "ledger")
    output: str | None = _optional_arg(args.output, "output")
    resolved: Mode | None = MODES.get(mode) if isinstance(mode, str) else None
    ours: str | None = _optional_arg(args.ours, "ours")
    theirs: str | None = _optional_arg(args.theirs, "theirs")
    named: tuple[str | None, str | None] = (ours, theirs) if resolved == "merge-ledger" else (plan, ledger)
    if output is None or None in named:
        message: str = "--output is required, with --ours and --theirs for merge-ledger, else --plan and --ledger"
        raise TypeError(message)
    if resolved is not None:
        return CliArgs(
            mode=resolved,
            plan=plan or "",
            ledger=ledger or "",
            base=_optional_arg(args.base, "base"),
            ours=ours or "",
            theirs=theirs or "",
            review=_optional_arg(args.review, "review"),
            source=[*_strings_arg(args.source, "source")],
            approved_plan=_optional_arg(args.approved_plan, "approved-plan"),
            output=output,
            tree=_optional_arg(args.tree, "tree"),
            repos=[*_strings_arg(args.repo, "repo")],
            bindings=_optional_arg(args.bindings, "bindings"),
            citations=_optional_arg(args.citations, "citations"),
            required_sources=_optional_arg(args.required_sources, "required-sources"),
            own_outputs=_strings_arg(args.own_output, "own-output"),
        )
    message = f"unsupported mode: {mode}"
    raise TypeError(message)


def _emit(value: JsonValue) -> None:
    """Write one JSON line to standard output."""
    sys.stdout.write(json.dumps(value) + "\n")


def _check(plan: JsonObject, previous: JsonObject | None, args: CliArgs, repo: Repository) -> None:
    """Check a newly written plan for everything validate later requires that holds without a review.

    The scope is checked as validate checks it; a final mapping (``--approved-plan`` given) also
    as verify checks it before it runs the mapped tests, with the requirements the plan marks task, or the
    ``--citations`` given cite, as the Task's own. A final mapping keeps the approved sources, so one the
    Task deleted from the repository is no error there.
    """
    citations: JsonObject = read_citations(args.citations) if args.citations else NO_CITATIONS
    owned: frozenset[str] = frozenset(
        requirement for requirement, origin in origins(plan, citations).items() if origin == TASK
    )
    sources: list[str] = _strs(plan, SOURCE_FILES)
    if args.approved_plan:
        sources = [value for value in sources if not repo.deleted(value)]
    errors: list[str] = source_errors(sources, repo)
    errors.extend(
        validate(
            plan,
            previous,
            complete=args.approved_plan is not None,
            obligations=Obligations(owned=owned, held=proven(previous, plan)),
            bounds=_bounds(args, repo),
        ),
    )
    if args.approved_plan and scope(plan) != scope(read(args.approved_plan)):
        errors.append("Final mapping changed the approved impact scope")
    error_values: list[JsonValue] = [*errors]
    write(args.output, {"ok": not errors, "errors": error_values})
    _emit({"ok": not errors, "errors": error_values, "path": args.output})


def _setup(plan: JsonObject, args: CliArgs) -> None:
    """Run the setup the plan declares for one tree (:func:`prepare_tree`) and report it.

    Raises:
        ValueError: No ``--tree`` was given.

    """
    if args.tree is None:
        message: str = "setup requires --tree"
        raise ValueError(message)
    errors, records = prepare_tree(plan, Path(args.tree), args.repos, Path(args.output).parent)
    error_values: list[JsonValue] = [*errors]
    write(args.output, {"ok": not errors, "errors": error_values, "setup": records})
    _emit({"ok": not errors, "errors": error_values, "path": args.output, "setup": records})


def _deployed(ledger: JsonObject | None, args: CliArgs) -> None:
    """Run the deployed runs the Story's ledger owes (:func:`execute_deployed`) and report them.

    A tree with no ledger owes none.
    """
    errors, evidence = (
        execute_deployed(ledger, repository(Path(args.ledger)), Path(args.output).parent)
        if ledger is not None
        else ([], [])
    )
    error_values: list[JsonValue] = [*errors]
    result: JsonObject = {"ok": not errors, "errors": error_values, "evidence": evidence, **_found(evidence, [])}
    write(args.output, result)
    _emit({**result, "path": args.output})


def _effective_origins(plan: JsonObject, args: CliArgs) -> tuple[dict[str, str], list[JsonValue]]:
    """Derive the origins verify holds the Task to, from the reviewed scope and the Task's contract.

    The approved plan is the reviewed scope, so its origins, raised by the contract's citations, are the ones
    that count; a mapping cannot weaken them.

    Returns:
        The effective origin of each requirement, and each origin the gate derived or raised.

    Raises:
        ValueError: No ``--citations`` was given.

    """
    if args.citations is None:
        message: str = "verify requires --citations, the Task's contract citations"
        raise ValueError(message)
    reviewed: JsonObject = read(args.approved_plan) if args.approved_plan else plan
    effective: dict[str, str] = origins(reviewed, read_citations(args.citations))
    return effective, origin_corrections(reviewed, effective)


def blocking_findings(review: JsonObject) -> list[JsonValue]:
    """Return the findings of a review that withhold approval.

    A finding the review marks non-blocking is a note; every other finding blocks, a finding
    written as plain text by a review that carried no severity included.

    Args:
        review: The review, as regression-review.schema.json defines it.

    Returns:
        The blocking findings.

    """
    findings: JsonValue = review.get("findings")
    if not isinstance(findings, list):
        return []
    return [
        finding for finding in findings if not (isinstance(finding, dict) and finding.get("severity") == "non-blocking")
    ]


def required_kinds(plan: JsonObject) -> list[JsonValue]:
    """List the test layers a required layer of an impacted requirement names.

    Returns:
        The layer kinds, sorted.

    """
    return [
        *sorted(
            {
                _str(a, "kind")
                for r in _objs(plan, "requirements")
                if _flag(r, "impacted")
                for a in _objs(r, "applicability")
                if _flag(a, "required")
            },
        ),
    ]


def _bounds(args: CliArgs, repo: Repository) -> TaskBounds:
    """Read what the Task fixes for its scope from the command line.

    Returns:
        The required sources prepare recorded, when ``--required-sources`` names them, each ``--own-output``, and
        the repository that places them.

    """
    required: list[str] = _strs(read(args.required_sources), REQUIRED_SOURCES) if args.required_sources else []
    return TaskBounds(required=tuple(required), outputs=args.own_outputs, repository=repo)


def _readable_sources(previous: JsonObject, repo: Repository) -> JsonObject:
    """Point the previous ledger's sources at their files in the current tree, for the assessor to read.

    Returns:
        The ledger without origins and with every layer (:func:`every_layer`), each of its ``sourceFiles`` the
        absolute path :meth:`Repository.resolve` finds, less each the repository has deleted.

    """
    ledger: JsonObject = every_layer(without_origin(previous))
    if SOURCE_FILES not in ledger:
        return ledger
    kept: list[str] = [value for value in repo.stored(_strs(ledger, SOURCE_FILES)) if not repo.deleted(value)]
    return {**ledger, SOURCE_FILES: [str(repo.resolve(value)) for value in kept]}


def _prepare(previous: JsonObject | None, args: CliArgs, repo: Repository) -> None:
    """Write the previous ledger for the assessor without origins, record the Task's sources, report their revision.

    A requirement an earlier Task built is existing for this one unless this Task's contract cites it, so the
    previous origins are not carried forward. Every ``--source`` is a source of the Task the scope must list in
    ``sourceFiles``; they are written to ``REQUIRED_SOURCES_FILE`` beside the output for validation. A previous
    source the repository has deleted is left out; any other source that is no readable file fails the
    preparation, and the output states each one.
    """
    required: Path = Path(args.output).parent / REQUIRED_SOURCES_FILE
    write(required, {REQUIRED_SOURCES: [*sorted(set(args.source))]})
    approved: JsonObject | None = read(args.approved_plan) if args.approved_plan else None
    carried: list[str] = [value for value in _optional_strs(previous, SOURCE_FILES) if not repo.deleted(value)]
    sources: list[str] = sorted(set(repo.stored(args.source + _optional_strs(approved, SOURCE_FILES) + carried)))
    errors: list[JsonValue] = [*source_errors(sources, repo)]
    if errors:
        failure: JsonObject = {"ok": False, "errors": errors}
        write(args.output, failure)
        _emit({**failure, "path": args.output})
        return
    hashes: dict[str, str] = source_hashes(sources, repo)
    write(
        args.output,
        _readable_sources(previous, repo) if previous else {"requirements": [], "mappings": [], "runs": []},
    )
    _emit(
        {
            "ok": True,
            "path": args.output,
            REQUIRED_SOURCES: str(required),
            "sourceRevision": hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
        },
    )


def _review_approved(args: CliArgs) -> bool:
    """Report whether the independent review given with ``--review`` approves, with evidence and no blocking finding.

    Returns:
        True when the review approves.

    """
    review: JsonObject = read(args.review) if args.review else {}
    return review.get("approved") is True and not blocking_findings(review) and bool(review.get("evidence"))


def _found(evidence: list[JsonValue], absent: list[JsonValue]) -> JsonObject:
    """Collect what verification recorded outside the Task's obligations, for the Epics that own it.

    Returns:
        ``unmet``: each ``{requirementId, layer, outcome: absent}`` unmapped required layer (:func:`coverage`) and
        each ``{requirementId, testId, outcome}`` mapped test that did not pass, of an existing requirement that
        does not bind the Task; ``unmappedFailing``: each failing test no requirement maps.

    """
    return {
        "unmet": [*absent, *collected(evidence, "unmet")],
        "unmappedFailing": collected(evidence, "unmappedFailing"),
    }


@dataclass(frozen=True, slots=True)
class Binding:
    """What binds the Task in a verification: its effective origins, the proven pairs, and the absent layers."""

    effective: dict[str, str]
    """The effective origin of each requirement (:func:`origins`)."""
    held: frozenset[tuple[str, str]]
    """The proven pairs (:func:`proven`)."""
    absent: list[JsonValue]
    """The absent layers of the existing requirements that do not bind the Task (:func:`coverage`)."""


def _verify(
    plan: JsonObject,
    previous: JsonObject | None,
    args: CliArgs,
    binding: Binding,
    repo: Repository,
) -> tuple[list[str], list[JsonValue]]:
    """Run the mapped runs, and on success write the ledger with the pairs now proven.

    The ledger records each in-repository source relative to the repository root (:meth:`Repository.key`), so
    the ledger a merged Story leaves holds for every later tree of the repository. It leaves out a source the
    Task deleted, and each layer a requirement does not need.

    Returns:
        The execution errors and the per-run evidence records.

    """
    held: frozenset[tuple[str, str]] = binding.held
    effective: dict[str, str] = binding.effective
    errors, evidence = execute(plan, Path(args.output).parent, effective, held)
    if not errors:
        sources: list[JsonValue] = [
            value for value in repo.stored(_strs(plan, SOURCE_FILES)) if not repo.deleted(value)
        ]
        ledger: JsonObject = {
            **required_layers_only(without_origin(plan)),
            SOURCE_FILES: sources,
            "execution": evidence,
            "proven": proven_record(held, plan, evidence),
            DEPLOYED_RUNS: deployed_obligations(plan, previous, effective, held),
            **_found(evidence, binding.absent),
        }
        write_ledger(Path(args.ledger), ledger)
    return errors, evidence


def _what_binds(plan: JsonObject, previous: JsonObject | None, args: CliArgs) -> tuple[Binding, list[JsonValue]]:
    """Derive what binds the Task: in verify its effective origins and proven tests; outside verify the proven tests.

    Returns:
        The effective origins, the proven pairs and the absent layers (verify only), and the origins the gate
        derived or raised from the Task's contract.

    """
    effective, corrections = _effective_origins(plan, args) if args.mode == "verify" else ({}, [])
    obligations: Obligations = Obligations(
        owned=frozenset(requirement for requirement, origin in effective.items() if origin == TASK),
        held=proven(previous, plan),
    )
    absent: list[JsonValue] = coverage(plan, obligations).absent if args.mode == "verify" else []
    return Binding(effective=effective, held=obligations.held, absent=absent), corrections


def _bindings(args: CliArgs) -> Path:
    """Name the source seal file, which validate writes and verify reads.

    Returns:
        The ``--bindings`` file, or ``source-bindings.json`` beside the output.

    """
    return Path(args.bindings) if args.bindings else Path(args.output).parent / "source-bindings.json"


def sources_changed(bindings: Path) -> bool:
    """Report whether a requirement source the approved scope sealed changed since the approval.

    Only the sources the seal holds are compared, so a source the final mapping adds is no change.
    Only the sources outside the repository are compared (a seal key is absolute exactly when
    :meth:`Repository.key` placed the source outside the repository): an in-repository source is the
    code, tests or tooling the Story's own build and the checks sync change, which the final mapping
    and its review read as built.

    Returns:
        True when there is no seal, or a sealed source outside the repository is missing or holds other bytes.

    """
    if not bindings.is_file():
        return True
    sealed: JsonObject = read(bindings)
    for key, digest in sealed.items():
        source: Path = Path(key)
        if not source.is_absolute():
            continue
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            return True
    return False


def _placed_ledger(path: str, repo: Repository) -> JsonObject:
    """Read a ledger with its sources as the ledger records them and its other paths in the current tree.

    Returns:
        The ledger.

    """
    ledger: JsonObject = read_ledger(Path(path))
    placed: JsonObject = json_object(repo.placed(ledger))
    sources: list[JsonValue] = [*repo.stored(_optional_strs(ledger, SOURCE_FILES))]
    return {**placed, SOURCE_FILES: sources}


def _merge_ledger(args: CliArgs) -> None:
    """Merge two versions of a ledger (:mod:`ledgermerge`), write the result and report what was kept.

    Each version is read whole from its index and the parts beside it (:mod:`ledgerstore`), and the
    result is written as the ``--output`` index and its parts.

    Raises:
        ValueError: No ``--tree`` was given.

    """
    if args.tree is None:
        message: str = "merge-ledger requires --tree"
        raise ValueError(message)
    repo: Repository = repository(Path(args.tree))
    base: JsonObject = _placed_ledger(args.base, repo) if args.base else {}
    merged, kept = merge(base, _placed_ledger(args.ours, repo), _placed_ledger(args.theirs, repo))
    write_ledger(Path(args.output), merged)
    kept_values: list[JsonValue] = [*kept]
    _emit({"ok": True, "path": args.output, "kept": kept_values})


def _run_mode(args: CliArgs) -> None:
    """Run the requested mode on the plan and the ledger it names, and report the result as JSON."""
    if args.mode == "merge-ledger":
        _merge_ledger(args)
        return
    previous: JsonObject | None = read_ledger(Path(args.ledger)) if Path(args.ledger).is_file() else None
    if args.mode == "deployed":
        _deployed(previous, args)
        return
    if args.mode == "setup":
        _setup(read(args.plan), args)
        return
    repo: Repository = repository(Path(args.tree) if args.tree else Path(args.ledger))
    if args.mode == "prepare":
        _prepare(previous, args, repo)
        return
    plan: JsonObject = read(args.plan)
    if args.mode == "check":
        _check(plan, previous, args, repo)
        return
    _judge_plan(plan, previous, args, repo)


def _judge_plan(plan: JsonObject, previous: JsonObject | None, args: CliArgs, repo: Repository) -> None:
    """Validate a reviewed scope, or verify a reviewed final mapping, and report the result as JSON."""
    binding, corrections = _what_binds(plan, previous, args)
    errors: list[str] = validate(
        plan,
        previous,
        complete=args.mode == "verify",
        obligations=Obligations(
            owned=frozenset(requirement for requirement, origin in binding.effective.items() if origin == TASK),
            held=binding.held,
        ),
        bounds=_bounds(args, repo),
    )
    review_approved: bool = _review_approved(args)
    if not review_approved:
        errors.append("Independent source/coverage/supersession review is not approved")
    if args.approved_plan and scope(plan) != scope(read(args.approved_plan)):
        errors.append("Final mapping changed the approved impact scope")
    bindings: Path = _bindings(args)
    if args.mode == "validate":
        errors.extend(source_errors(_strs(plan, SOURCE_FILES), repo))
    changed: bool = args.mode == "verify" and sources_changed(bindings)
    if changed:
        errors.append("Requirement source bytes changed since scope approval; reassess scope before building")
    if args.mode == "validate" and not errors:
        write(bindings, {**source_hashes(_strs(plan, SOURCE_FILES), repo)})
    evidence: list[JsonValue] = []
    if not errors and args.mode == "verify":
        errors, evidence = _verify(plan, previous, args, binding, repo)
    error_values: list[JsonValue] = [*errors]
    found: JsonObject = {**_found(evidence, binding.absent), "undeclared": [*plan_setups(plan).undeclared]}
    write(
        args.output,
        {
            "ok": not errors,
            "errors": error_values,
            "evidence": evidence,
            "sourcesChanged": changed,
            **found,
            "originCorrections": corrections,
        },
    )
    _emit(
        {
            "ok": not errors,
            "errors": error_values,
            "path": args.output,
            "ledger": args.ledger,
            "requiredKinds": required_kinds(plan),
            "reviewApproved": review_approved,
            "sourcesChanged": changed,
            **found,
            "originCorrections": corrections,
        },
    )


def main() -> None:
    """Run the requested mode; an error that stops it is written to the output file and exits 1.

    A check that finds problems exits 0 with ``ok`` false, so a non-zero exit always means the checker itself
    stopped before it could judge.

    Raises:
        SystemExit: An error stopped the mode.

    """
    args: CliArgs = _parse_args()
    try:
        _run_mode(args)
    except (
        ValueError,
        TypeError,
        OSError,
        KeyError,
        ET.ParseError,
        GitError,
    ) as error:
        failure: JsonObject = {"ok": False, "errors": [f"{type(error).__name__}: {error}"]}
        write(args.output, failure)
        _emit(failure)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
