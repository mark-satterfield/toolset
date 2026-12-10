"""Settle, with no session, the conflicts whose result a rule decides.

Parallel Stories of a repository all change its regression ledger, its version line and its lock
files. After a merge or a pick conflicts, :func:`settle` resolves and stages, in this order:

- the regression ledger (its index ``.agent-workforce/regression.json`` and its per-component
  parts in ``.agent-workforce/regression/``, ``ledgerstore``), merged by entry
  (``regression.py merge-ledger``) and written back as index and parts;
- a ``pyproject.toml`` whose only conflict is the package version: the higher numeric version
  stays, and the release Task's build decides the real one;
- a ``uv.lock``, once no ``pyproject.toml`` conflicts: our file, locked again with the versions
  that only the other side moved or added, and no other upgrade.

A path whose rule does not apply or fails keeps its conflict for the specialist.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

import ledgerstore
from typeguard import check_type

from orchestrator.flows import release_proof
from orchestrator.flows.build_state import REGRESSION
from orchestrator.flows.build_tree import unmerged

if TYPE_CHECKING:
    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:integrate"
LEDGER: Final = ledgerstore.INDEX.as_posix()
PARTS: Final = ledgerstore.PARTS.as_posix()
LOCK: Final = "uv.lock"
LOCK_SECONDS: Final = 600.0
BASE, OURS, THEIRS = 1, 2, 3
"""The index stages of an unmerged path."""
SIDES: Final[dict[str, int]] = {"base": BASE, "ours": OURS, "theirs": THEIRS}
"""Each version of a conflicting ledger, by the index stage that holds it."""
VERSION_LINE: Final = re.compile(r"(^\[project\]\s*$(?:\n(?!\[).*)*?\nversion\s*=\s*)([\"'])[^\"']*\2", re.MULTILINE)


def _run(tools: Tools, tree: Path, *argv: str, seconds: float | None = None) -> CommandResult:
    if seconds is None:
        return tools.command([*argv], stage=STAGE, cwd=tree, check=False)
    return tools.command([*argv], stage=STAGE, cwd=tree, check=False, timeout=seconds)


def _side(tools: Tools, tree: Path, stage: int, path: str) -> str | None:
    """Read one side of a conflicting path.

    Returns:
        Its text, or None when that side does not hold the path.

    """
    shown: CommandResult = _run(tools, tree, "git", "show", f":{stage}:{path}")
    return None if shown.exit else shown.stdout


def _stage(tools: Tools, tree: Path, path: str) -> None:
    tools.git(tree, ["add", "--", f":(literal){path}"], stage=STAGE)


def _ledger_path(path: str) -> bool:
    """Tell whether a path is one of the regression ledger's files.

    Returns:
        True for the index and for a part.

    """
    return path == LEDGER or PurePosixPath(path).parent == PurePosixPath(PARTS)


def _ledger_files(tools: Tools, tree: Path) -> dict[str, dict[str, str]]:
    """Read every version of the ledger's files from the index.

    A file that does not conflict is the same in every version; a conflicting file has the version
    each stage holds.

    Returns:
        By version (base, ours, theirs), each ledger file's text by its path.

    """
    listed: str = tools.git(tree, ["ls-files", "--stage", "-z", "--", LEDGER, PARTS], stage=STAGE).stdout
    versions: dict[str, dict[str, str]] = {name: {} for name in SIDES}
    for entry in (item for item in listed.split("\0") if item):
        meta, path = entry.split("\t", 1)
        stage: int = int(meta.split()[2])
        if not _ledger_path(path):
            continue
        text: str | None = _side(tools, tree, stage, path)
        named: list[str] = [name for name, number in SIDES.items() if stage in {0, number}]
        for name in named:
            versions[name].update({path: text} if text is not None else {})
    return versions


def _replace(merged: Path, tree: Path) -> None:
    """Put the merged ledger's index and parts in place of the worktree's conflicting ones."""
    if (tree / PARTS).is_dir():
        shutil.rmtree(tree / PARTS)
    if (merged / PARTS).is_dir():
        shutil.copytree(merged / PARTS, tree / PARTS)
    shutil.copyfile(merged / LEDGER, tree / LEDGER)


def _ledger(tools: Tools, tree: Path) -> str:
    """Merge the regression ledger's two versions by entry, and stage it as its index and parts.

    Returns:
        Why the merge could not be made; empty when it is staged.

    """
    versions: dict[str, dict[str, str]] = _ledger_files(tools, tree)
    if LEDGER not in versions["ours"] or LEDGER not in versions["theirs"]:
        return f"{LEDGER} was removed on one side"
    with tempfile.TemporaryDirectory() as folder:
        sides: list[str] = []
        for name, files in versions.items():
            for path, text in files.items():
                (Path(folder) / name / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder) / name / path).write_text(text, encoding="utf-8")
            sides.extend([f"--{name}", str(Path(folder) / name / LEDGER)] if LEDGER in files else [])
        merged: Path = Path(folder) / "merged"
        done: CommandResult = _run(
            tools,
            tree,
            *(sys.executable, str(REGRESSION), "merge-ledger", *sides),
            *("--tree", str(tree), "--output", str(merged / LEDGER)),
        )
        if done.exit:
            return f"{LEDGER} could not be merged by entry: {(done.stdout + done.stderr)[-1000:]}"
        _replace(merged, tree)
    tools.git(tree, ["add", "-A", "--", f":(literal){LEDGER}", f":(literal){PARTS}"], stage=STAGE)
    return ""


def _versioned(text: str, version: str) -> str | None:
    """Put one version into a ``pyproject.toml``.

    Returns:
        The text with it, or None when the file declares no version that can be replaced.

    """
    changed: str = VERSION_LINE.sub(rf"\g<1>\g<2>{version}\g<2>", text, count=1)
    declared: release_proof.Declared | None = release_proof.declared(changed)
    return changed if declared is not None and declared.version == version else None


def _project(tools: Tools, tree: Path, path: str) -> None:
    """Resolve a ``pyproject.toml`` when the package version is its only conflict."""
    sides: list[str | None] = [_side(tools, tree, stage, path) for stage in (OURS, BASE, THEIRS)]
    texts: list[str] = [text for text in sides if text is not None]
    if len(texts) != len(sides):
        return
    declared: list[release_proof.Declared | None] = [release_proof.declared(text) for text in (texts[0], texts[2])]
    ranked: dict[tuple[int, int, int], str] = {
        key: found.version
        for found in declared
        if found is not None and (key := release_proof.version_key(found.version)) is not None
    }
    if len(ranked) != len(declared):
        return
    placed: list[str | None] = [_versioned(text, ranked[max(ranked)]) for text in texts]
    with tempfile.TemporaryDirectory() as folder:
        files: list[Path] = [Path(folder) / name for name in ("ours", "base", "theirs")]
        for file, text in zip(files, placed, strict=True):
            if text is None:
                return
            file.write_text(text, encoding="utf-8")
        merged: CommandResult = _run(tools, tree, "git", "merge-file", "-p", *(str(file) for file in files))
    if merged.exit:
        return
    (tree / path).write_text(merged.stdout, encoding="utf-8")
    _stage(tools, tree, path)


def _versions(text: str | None) -> dict[str, str]:
    """Read the packages a lock file resolves to exactly one version.

    Returns:
        Package -> version.

    """
    rows: list[dict[str, object]] = check_type(tomllib.loads(text or "").get("package", []), list[dict[str, object]])
    found: dict[str, set[str]] = {}
    for row in rows:
        found.setdefault(str(row.get("name")), set()).add(str(row.get("version") or ""))
    return {name: next(iter(held)) for name, held in found.items() if len(held) == 1 and "" not in held}


def _moved(base: dict[str, str], ours: dict[str, str], theirs: dict[str, str]) -> list[str]:
    """Name the versions only the other side moved or added.

    Returns:
        Each as ``package==version``.

    """
    return [
        f"{name}=={version}"
        for name, version in sorted(theirs.items())
        if version != base.get(name) and ours.get(name) == base.get(name)
    ]


def _lock(tools: Tools, tree: Path, path: str) -> str:
    """Lock our file again with the versions only the other side moved or added.

    Returns:
        Why it could not be locked, with the conflict put back; empty when it is staged.

    """
    texts: list[str | None] = [_side(tools, tree, stage, path) for stage in (BASE, OURS, THEIRS)]
    if texts[1] is None or texts[2] is None:
        return f"{path} was removed on one side"
    try:
        base, ours, theirs = (_versions(text) for text in texts)
    except tomllib.TOMLDecodeError as error:
        return f"{path} cannot be read: {error}"
    (tree / path).write_text(texts[1], encoding="utf-8")
    upgrades: list[str] = [part for wanted in _moved(base, ours, theirs) for part in ("--upgrade-package", wanted)]
    locked: CommandResult = _run(tools, (tree / path).parent, "uv", "lock", *upgrades, seconds=LOCK_SECONDS)
    if locked.exit:
        tools.git(tree, ["checkout", "--merge", "--", f":(literal){path}"], stage=STAGE)
        return f"`uv lock` failed for {path}: {locked.stderr.strip()[-1000:]}"
    _stage(tools, tree, path)
    return ""


def settle(tools: Tools, tree: Path) -> list[str]:
    """Resolve and stage the conflicting paths whose result a rule decides.

    Args:
        tools: The command boundary.
        tree: The worktree, with a merge or a pick that conflicts.

    Returns:
        Why a rule that applied could not settle its path, one line per path.

    """
    paths: list[str] = unmerged(tools, tree)
    notes: list[str] = [_ledger(tools, tree)] if any(_ledger_path(path) for path in paths) else []
    for path in paths:
        if PurePosixPath(path).name == release_proof.PYPROJECT:
            _project(tools, tree, path)
    left: list[str] = unmerged(tools, tree)
    if not any(PurePosixPath(path).name == release_proof.PYPROJECT for path in left):
        notes.extend(_lock(tools, tree, path) for path in left if PurePosixPath(path).name == LOCK)
    return [note for note in notes if note]
