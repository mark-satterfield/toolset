"""The finding kinds: what a finding comment on a bead names after its ``finding:`` prefix.

A finding is a problem a check found that stops nothing. The plugin records it as a comment on the
bead it is addressed to (``orchestrator/core/findings.py``); this module is the one definition of
its kinds and of how its detail is folded to one line.
"""

from __future__ import annotations

from typing import Literal

type FindingKind = Literal[
    "matrix-problem",
    "architecture-check-carried",
    "output-schema-carried",
    "trd-carried",
    "span-problem",
    "task-decomposition-carried",
    "done-rule-carried",
    "ownership-race",
    "contract-finding",
    "producer-missing",
    "completion-cycle",
    "prerequisite-unscheduled",
    "regression-carried",
    "prerequisite-carried",
    "respec-request-converted",
    "producer-epic-unordered",
    "deploy-stopped",
    "commit-hook-rejected",
    "release-held",
    "repository-creation-failed",
    "dependency-cycle",
    "spend-without-progress",
    "tooling-finding",
    "check-rejected",
    "roster-finding",
    "rounds-without-progress",
]
"""What kind of problem a finding records."""


def one_line(detail: str) -> str:
    """Fold a finding's detail to the one line it is recorded as: whitespace runs become one space.

    Args:
        detail: The detail as the check stated it.

    Returns:
        The detail on one line.

    """
    return " ".join(detail.split())
