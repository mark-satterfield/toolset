"""Paths inside the plugin source, and the plugin's script folders the shared library imports from."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

PLUGIN_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
BEADS_CONTRACT_SCRIPTS: Final[Path] = PLUGIN_ROOT / "skills" / "beads-contract" / "scripts"
ARTIFACT_HANDOFF_SCRIPTS: Final[Path] = PLUGIN_ROOT / "skills" / "artifact-handoff" / "scripts"
PIPELINE_CONTRACT_SCHEMAS: Final[Path] = PLUGIN_ROOT / "skills" / "pipeline-contracts" / "schemas"


def add_script_folders() -> None:
    """Put the plugin's script folders the shared library imports from on ``sys.path``, once."""
    for folder in (str(BEADS_CONTRACT_SCRIPTS), str(ARTIFACT_HANDOFF_SCRIPTS)):
        if folder not in sys.path:
            sys.path.append(folder)
