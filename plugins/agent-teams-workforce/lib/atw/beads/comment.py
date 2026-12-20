"""Findings and recommendations recorded about a bead, as comments on that bead."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from atw.ports import Beads

FINDING_PREFIX: Final = "finding:"
RECOMMENDATION_PREFIX: Final = "recommendation:"


async def add_finding(beads: Beads, bead_id: str, kind: str, text: str) -> None:
    """Record a finding as the comment ``finding:<kind> <text>``.

    Args:
        beads: The beads port.
        bead_id: The bead the finding concerns.
        kind: The finding kind.
        text: What was found, as the check said it.

    Raises:
        ValueError: The kind is empty or holds whitespace.

    """
    if not kind or any(character.isspace() for character in kind):
        message: str = f"a finding kind is one word, got {kind!r}"
        raise ValueError(message)
    await beads.comment(bead_id, f"{FINDING_PREFIX}{kind} {text}")


async def add_recommendation(beads: Beads, bead_id: str, text: str) -> None:
    """Record a recommendation as the comment ``recommendation: <text>``.

    Args:
        beads: The beads port.
        bead_id: The bead the recommendation concerns.
        text: The recommendation.

    """
    await beads.comment(bead_id, f"{RECOMMENDATION_PREFIX} {text}")
