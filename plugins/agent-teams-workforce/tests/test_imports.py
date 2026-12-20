"""Test 1 (plugin part): every module of lib/atw and the orchestrator imports.

The modules are imported once, in a session fixture, because importing the orchestrator takes
several seconds (its typeguard decorators instrument functions at import); the per-test budget
then measures each module's check, and the whole suite's budget still counts the imports.
"""

from __future__ import annotations

import importlib
import traceback
from pathlib import Path
from typing import Final

import pytest

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parents[1]


def _module_names() -> list[str]:
    orchestrator: list[Path] = sorted((PLUGIN_ROOT / "orchestrator").rglob("*.py"))
    library: list[Path] = sorted((PLUGIN_ROOT / "lib" / "atw").rglob("*.py"))
    names: list[str] = [".".join(path.relative_to(PLUGIN_ROOT).with_suffix("").parts) for path in orchestrator]
    names += [".".join(path.relative_to(PLUGIN_ROOT / "lib").with_suffix("").parts) for path in library]
    return [name.removesuffix(".__init__") for name in names]


MODULE_NAMES: Final[list[str]] = _module_names()


def _import_failure(module_name: str) -> str | None:
    try:
        importlib.import_module(module_name)
    except Exception:  # ruff: ignore[catch-exception-or-base-exception] - any failure to import is the finding this test reports
        return traceback.format_exc()
    return None


@pytest.fixture(scope="session")
def import_failures() -> dict[str, str | None]:
    """Import every module once.

    Returns:
        Module name to its import traceback, or None when it imported.

    """
    return {name: _import_failure(name) for name in MODULE_NAMES}


@pytest.mark.parametrize("module_name", MODULE_NAMES)
def test_imports(module_name: str, import_failures: dict[str, str | None]) -> None:
    """One module imported: a syntax error, a missing name or an import cycle fails here."""
    failure: str | None = import_failures[module_name]
    assert failure is None, failure
