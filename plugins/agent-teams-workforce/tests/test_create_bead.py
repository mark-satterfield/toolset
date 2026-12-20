"""Test 5: create_bead over the bd adapter, with bd itself faked at the command line."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest
from atw.adapters import bd as bd_adapter
from atw.adapters.bd import BdCli
from atw.beads.create import create_bead
from atw.command import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from atw.beads.model import Bead, BeadKind


def _key_of(bead: dict[str, object]) -> object:
    metadata: object = bead["metadata"]
    return metadata.get("elab_key") if isinstance(metadata, dict) else None


class FakeBd:
    """Answer bd list and bd create from memory, recording every command line."""

    def __init__(self) -> None:
        """Start with no beads."""
        self.calls: list[list[str]] = []
        self.created: list[dict[str, object]] = []

    def _children(self, argv: Sequence[str]) -> list[dict[str, object]]:
        parent: str | None = argv[argv.index("--parent") + 1] if "--parent" in argv else None
        wanted: str = argv[argv.index("--metadata-field") + 1].split("=", 1)[1]
        return [bead for bead in self.created if bead["parent"] == (parent or "") and _key_of(bead) == wanted]

    def _create(self, argv: Sequence[str]) -> dict[str, object]:
        parent: str = argv[argv.index("--parent") + 1] if "--parent" in argv else ""
        metadata: object = json.loads(argv[argv.index("--metadata") + 1])
        siblings: int = sum(1 for bead in self.created if bead["parent"] == parent)
        bead_id: str = f"{parent}.{siblings + 1}" if parent else f"ssbd-e{len(self.created) + 1}"
        bead: dict[str, object] = {
            "id": bead_id,
            "title": argv[argv.index("--title") + 1],
            "issue_type": argv[argv.index("--type") + 1],
            "status": "open",
            "parent": parent,
            "metadata": metadata,
        }
        self.created.append(bead)
        return bead

    async def __call__(self, argv: Sequence[str], **_options: object) -> CommandResult:
        """Run one fake bd command.

        Returns:
            A successful result whose stdout is bd's JSON answer.

        """
        await asyncio.sleep(0)
        self.calls.append(list(argv))
        answer: object = self._children(argv) if argv[1] == "list" else self._create(argv)
        return CommandResult(tuple(argv), 0, json.dumps(answer), "", 0.0, False)


@pytest.fixture
def fake_bd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeBd:
    """Replace the bd adapter's command runner with the fake.

    Returns:
        The fake.

    """
    fake: FakeBd = FakeBd()
    monkeypatch.setattr(bd_adapter, "run_command", fake)
    monkeypatch.setenv("ATW_STATE_DIR", str(tmp_path))
    return fake


def test_child_gets_parent_and_no_inherited_labels(fake_bd: FakeBd) -> None:
    """A Task is created with --parent and --no-inherit-labels and gets a hierarchical id."""
    beads: BdCli = BdCli()
    task: Bead = asyncio.run(
        create_bead(beads, kind="task", parent="ssbd-a.1", key="t1", title="Task", description="Do it"),
    )
    create_call: list[str] = next(call for call in fake_bd.calls if call[1] == "create")
    assert create_call[create_call.index("--parent") + 1] == "ssbd-a.1"
    assert "--no-inherit-labels" in create_call
    assert task.id == "ssbd-a.1.1"
    assert task.meta("elab_key") == "t1"


def test_same_key_twice_creates_once(fake_bd: FakeBd) -> None:
    """A second call with the same key under the same parent returns the first bead."""
    beads: BdCli = BdCli()

    async def twice() -> tuple[Bead, Bead]:
        first: Bead = await create_bead(beads, kind="story", parent="ssbd-a", key="s1", title="S", description="")
        second: Bead = await create_bead(beads, kind="story", parent="ssbd-a", key="s1", title="S", description="")
        return first, second

    first, second = asyncio.run(twice())
    assert first.id == second.id
    assert sum(1 for call in fake_bd.calls if call[1] == "create") == 1


def test_epic_takes_no_parent_and_children_need_one(fake_bd: FakeBd) -> None:
    """An Epic is created without --parent; an Epic with a parent and a Story or Task without one are refused."""
    beads: BdCli = BdCli()
    epic: Bead = asyncio.run(create_bead(beads, kind="epic", parent=None, key="e", title="E", description=""))
    assert epic.type == "epic"
    assert "--parent" not in next(call for call in fake_bd.calls if call[1] == "create")
    with pytest.raises(ValueError, match="takes no parent"):
        asyncio.run(create_bead(beads, kind="epic", parent="ssbd-x", key="e2", title="E", description=""))
    child_kinds: tuple[BeadKind, ...] = ("story", "task")
    for kind in child_kinds:
        with pytest.raises(ValueError, match="needs a parent"):
            asyncio.run(create_bead(beads, kind=kind, parent=None, key="k", title="T", description=""))
