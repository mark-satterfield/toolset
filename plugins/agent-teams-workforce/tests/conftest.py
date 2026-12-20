"""Fixtures every plugin unit test runs under."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

import pytest

if TYPE_CHECKING:
    from collections.abc import Generator

TEST_BUDGET_SECONDS: Final = 2.0


@pytest.fixture(autouse=True)
def within_budget() -> Generator[None]:
    """Fail a test that runs longer than its budget.

    Yields:
        Nothing; the test runs inside.

    """
    started: float = time.monotonic()
    yield
    elapsed: float = time.monotonic() - started
    if elapsed > TEST_BUDGET_SECONDS:
        pytest.fail(f"test took {elapsed:.2f}s, over its {TEST_BUDGET_SECONDS}s budget")
