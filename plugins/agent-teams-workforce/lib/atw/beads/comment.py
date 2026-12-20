"""Findings and recommendations recorded about a bead, as comments on that bead."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from atw.ports import Beads

FINDING_PREFIX: Final = "finding:"
RECOMMENDATION_PREFIX: Final = "recommendation:"
_BEAD_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def finding_text(
    detail: str,
    *,
    stage: str = "",
    source: str = "",
    origin: str = "",
    evidence: Sequence[str] = (),
) -> str:
    """Lay out what follows ``finding:<kind>`` in a finding's comment.

    Args:
        detail: What was found, on one line.
        stage: The step that found it, or "".
        source: Which code wrote it, or "".
        origin: The bead whose run found it, when that is not the bead commented on, or "".
        evidence: Paths or quoted text; a repeated one is written once.

    Returns:
        The detail, then one line for each of the stage, the source, the origin and each evidence
        that is set.

    """
    lines: list[str] = [
        detail,
        *([f"stage: {stage}"] if stage else []),
        *([f"source: {source}"] if source else []),
        *([f"from: {origin}"] if origin else []),
        *(f"evidence: {item}" for item in dict.fromkeys(evidence)),
    ]
    return "\n".join(lines)


def finding_comment(kind: str, text: str) -> str:
    """Build the comment ``finding:<kind> <text>``.

    Args:
        kind: The finding kind.
        text: What was found, as the check said it.

    Returns:
        The comment text.

    Raises:
        ValueError: The kind is empty or holds whitespace.

    """
    if not kind or any(character.isspace() for character in kind):
        message: str = f"a finding kind is one word, got {kind!r}"
        raise ValueError(message)
    return f"{FINDING_PREFIX}{kind} {text}"


def recommendation_comment(text: str) -> str:
    """Build the comment ``recommendation: <text>``.

    Returns:
        The comment text.

    """
    return f"{RECOMMENDATION_PREFIX} {text}"


async def add_finding(beads: Beads, bead_id: str, kind: str, text: str) -> None:
    """Record a finding as its comment (:func:`finding_comment`).

    Args:
        beads: The beads port.
        bead_id: The bead the finding concerns.
        kind: The finding kind.
        text: What was found, as the check said it.

    """
    await beads.comment(bead_id, finding_comment(kind, text))


async def add_recommendation(beads: Beads, bead_id: str, text: str) -> None:
    """Record a recommendation as its comment (:func:`recommendation_comment`).

    Args:
        beads: The beads port.
        bead_id: The bead the recommendation concerns.
        text: The recommendation.

    """
    await beads.comment(bead_id, recommendation_comment(text))


async def comment_texts(beads: Beads, bead_id: str) -> set[str]:
    """Read the text of every comment on one bead.

    Args:
        beads: The beads port.
        bead_id: The bead.

    Returns:
        The comments' texts.

    Raises:
        ValueError: The id is not a bead id.

    """
    if not _BEAD_ID.fullmatch(bead_id):
        message: str = f"{bead_id!r} is not a bead id"
        raise ValueError(message)
    rows: list[Mapping[str, object]] = await beads.sql(f"SELECT text FROM comments WHERE issue_id = '{bead_id}'")  # ruff: ignore[suspicious-sql-string-construction] - the id is checked above
    return {str(row["text"]) for row in rows}


async def add_once(beads: Beads, bead_id: str, text: str) -> bool:
    """Add a comment unless the bead already holds one with the same text.

    Args:
        beads: The beads port.
        bead_id: The bead.
        text: The whole comment, as :func:`finding_comment` or :func:`recommendation_comment` builds it.

    Returns:
        True when the comment was added.

    """
    if text in await comment_texts(beads, bead_id):
        return False
    await beads.comment(bead_id, text)
    return True
