# Plugin unit tests

Unit tests the owner asked for: the SDLC process and the orchestrator of the SDLC pipeline. Whole suite under 60 seconds.

Run from this folder with `uv run pytest`. Each test fails when it takes longer than 2 seconds
(`conftest.py`). The tests import only plugin code: `lib/atw` and the orchestrator.
