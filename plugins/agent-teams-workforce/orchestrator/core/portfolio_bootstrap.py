"""Step execution and durable artifact contracts."""

import sys
from pathlib import Path

# Portfolio tools use a single top-level module namespace in both source and cache.
_PORTFOLIO: str = str(Path(__file__).resolve().parents[2] / "scripts" / "portfolio")
if _PORTFOLIO not in sys.path:
    sys.path.insert(0, _PORTFOLIO)

_BEADS: str = str(Path(__file__).resolve().parents[2] / "skills" / "beads-contract" / "scripts")
if _BEADS not in sys.path:
    sys.path.insert(0, _BEADS)

_WSJF: str = str(Path(__file__).resolve().parents[2] / "skills" / "wsjf" / "scripts")
if _WSJF not in sys.path:
    sys.path.insert(0, _WSJF)

# agents.py, tools.py and tool_locks.py import driver_surface_types right after this module.
_PIPELINE_CONTRACTS: str = str(Path(__file__).resolve().parents[2] / "skills" / "pipeline-contracts" / "scripts")
if _PIPELINE_CONTRACTS not in sys.path:
    sys.path.insert(0, _PIPELINE_CONTRACTS)

_ARTIFACT_HANDOFF: str = str(Path(__file__).resolve().parents[2] / "skills" / "artifact-handoff" / "scripts")
if _ARTIFACT_HANDOFF not in sys.path:
    sys.path.insert(0, _ARTIFACT_HANDOFF)

_RESOURCE_NAMING: str = str(Path(__file__).resolve().parents[2] / "skills" / "resource-naming" / "scripts")
if _RESOURCE_NAMING not in sys.path:
    sys.path.insert(0, _RESOURCE_NAMING)

_SHARED_LIBRARY: str = str(Path(__file__).resolve().parents[2] / "lib")
if _SHARED_LIBRARY not in sys.path:
    sys.path.insert(0, _SHARED_LIBRARY)
