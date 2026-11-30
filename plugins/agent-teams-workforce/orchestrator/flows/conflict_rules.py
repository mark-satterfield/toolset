"""Settle, with no session, the conflicts whose result a rule decides.

Parallel Stories of a repository all change its regression ledger, its version line and its lock
files. After a merge or a pick conflicts, :func:`settle` resolves and stages, in this order:

- the regression ledger, merged by entry (``regression.py merge-ledger``);
- a ``pyproject.toml`` whose only conflict is the package version: the higher numeric version
  stays, and the release Task's build decides the real one;
- a ``uv.lock``, once no ``pyproject.toml`` conflicts: our file, locked again with the versions
  that only the other side moved or added, and no other upgrade.

A path whose rule does not apply or fails keeps its conflict for the specialist.
"""

from __future__ import annotations

import re
import sys
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from typeguard import check_type

from orchestrator.flows import release_proof
from orchestrator.flows.build_state import REGRESSION
from orchestrator.flows.build_tree import unmerged

if TYPE_CHECKING:
    from orchestrator.core.tools import CommandResult, Tools

STAGE: Final = "build:integrate"
LEDGER: Final = ".agent-workforce/regression.json"
LOCK: Final = "uv.lock"
LOCK_SECONDS: Final = 600.0
BASE, OURS, THEIRS = 1, 2, 3
"""The index stages of an unmerged path."""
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


def _ledger(tools: Tools, tree: Path) -> str:
    """Merge the regression ledger's two versions by entry.

    Returns:
        Why the merge could not be made; empty when it is staged.

    """
    texts: dict[str, str | None] = {
        "base": _side(tools, tree, BASE, LEDGER),
        "ours": _side(tools, tree, OURS, LEDGER),
        "theirs": _side(tools, tree, THEIRS, LEDGER),
    }
    if texts["ours"] is None or texts["theirs"] is None:
        return f"{LEDGER} was removed on one side"
    with tempfile.TemporaryDirectory() as folder:
        files: dict[str, Path] = {name: Path(folder) / f"{name}.json" for name, text in texts.items() if text}
        for name, file in files.items():
            file.write_text(texts[name] or "", encoding="utf-8")
        output: Path = Path(folder) / "merged.json"
        sides: list[str] = [part for name, file in files.items() for part in (f"--{name}", str(file))]
        done: CommandResult = _run(
            tools,
            tree,
            *(sys.executable, str(REGRESSION), "merge-ledger", *sides),
            *("--tree", str(tree), "--output", str(output)),
        )
        if done.exit:
            return f"{LEDGER} could not be merged by entry: {(done.stdout + done.stderr)[-1000:]}"
        (tree / LEDGER).write_text(output.read_text(encoding="utf-8"), encoding="utf-8")
    _stage(tools, tree, LEDGER)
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
    notes: list[str] = [_ledger(tools, tree)] if LEDGER in paths else []
    for path in paths:
        if PurePosixPath(path).name == release_proof.PYPROJECT:
            _project(tools, tree, path)
    left: list[str] = unmerged(tools, tree)
    if not any(PurePosixPath(path).name == release_proof.PYPROJECT for path in left):
        notes.extend(_lock(tools, tree, path) for path in left if PurePosixPath(path).name == LOCK)
    return [note for note in notes if note]
