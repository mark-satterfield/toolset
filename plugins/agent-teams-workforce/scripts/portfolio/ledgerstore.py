"""Store a regression ledger as an index and one part per component, so no file grows past the hooks' limit.

The ledger is one JSON object (``regression.py`` reads and writes it whole). On disk it is split:

- ``.agent-workforce/regression.json``, the index: every member of the ledger, each
  requirement-scoped list it holds left empty there, with ``parts``, the sorted names of its parts;
- ``.agent-workforce/regression/<part>.json``: the ``requirements``, ``mappings`` and ``proven``
  entries of one component. A requirement belongs to the part of its first ``componentIds`` entry
  (``unbound`` when it has none); a mapping or proven test belongs to its requirement's part
  (``unbound`` when the ledger holds no such requirement).

Reading puts the index's own requirement-scoped lists (a ledger written as one file holds them
there) first and each part's after it. Writing replaces every part the index listed before, so a
part no requirement fills any more is removed; a ledger written as one file is split by its next
write.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Final

from contracts import JsonObject, JsonValue, json_object

INDEX: Final = Path(".agent-workforce") / "regression.json"
"""The ledger's index, relative to the repository root."""
PARTS: Final = Path(".agent-workforce") / "regression"
"""The folder of the ledger's parts, relative to the repository root."""
PARTS_KEY: Final = "parts"
SCOPED: Final[tuple[str, ...]] = ("requirements", "mappings", "proven")
"""The requirement-scoped lists the parts hold."""
UNBOUND: Final = "unbound"
"""The part of a requirement with no component, and of an entry whose requirement the ledger does not hold."""
PART_NAME: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9._-]+")


def parts_folder(index: Path) -> Path:
    """Name the folder of the parts beside an index.

    Returns:
        ``regression/`` beside ``regression.json`` (the index's stem beside it).

    """
    return index.parent / index.stem


def _list(document: JsonObject, name: str) -> list[JsonValue]:
    """Read one list member of a ledger document.

    Returns:
        The list; empty when the document has none.

    Raises:
        TypeError: The member is not a list.

    """
    value: JsonValue = document.get(name, [])
    if not isinstance(value, list):
        message: str = f"regression ledger member {name} is not a list"
        raise TypeError(message)
    return value


def _read_object(path: Path) -> JsonObject:
    """Read one JSON object file.

    Returns:
        The object.

    """
    return json_object(json.loads(path.read_text(encoding="utf-8")))


def read_ledger(index: Path) -> JsonObject:
    """Read a whole ledger from its index and parts.

    Args:
        index: The ledger's index file.

    Returns:
        The ledger: the index's members without ``parts``, with each requirement-scoped list holding
        the index's own entries and then every part's. A missing part, or one that is not a ledger
        part, raises the ``OSError``, ``ValueError`` or ``TypeError`` its reading raises.

    """
    document: JsonObject = _read_object(index)
    names: list[JsonValue] = _list(document, PARTS_KEY)
    folder: Path = parts_folder(index)
    parts: list[JsonObject] = [_read_object(folder / f"{name}.json") for name in names if isinstance(name, str)]
    ledger: JsonObject = {key: value for key, value in document.items() if key != PARTS_KEY}
    for name in SCOPED:
        merged: list[JsonValue] = [*_list(document, name), *(entry for part in parts for entry in _list(part, name))]
        if merged or name in document:
            ledger[name] = merged
    return ledger


def _part_name(component: str) -> str:
    """Name a component's part file safely.

    Returns:
        The component id with every character outside ``A-Za-z0-9._-`` replaced by ``-``, after its
        ``component:`` prefix.

    """
    return PART_NAME.sub("-", component.removeprefix("component:")).strip("-.") or UNBOUND


def _requirement_parts(ledger: JsonObject) -> dict[str, str]:
    """Assign each requirement to its part.

    Returns:
        The part name by requirement id.

    """
    assigned: dict[str, str] = {}
    for entry in _list(ledger, "requirements"):
        requirement: JsonObject = json_object(entry)
        components: JsonValue = requirement.get("componentIds")
        first: JsonValue = components[0] if isinstance(components, list) and components else None
        assigned[str(requirement.get("id"))] = _part_name(first) if isinstance(first, str) else UNBOUND
    return assigned


def _split(ledger: JsonObject) -> dict[str, JsonObject]:
    """Split the requirement-scoped lists of a ledger by part.

    Returns:
        Each part's lists, by part name.

    """
    assigned: dict[str, str] = _requirement_parts(ledger)
    parts: dict[str, JsonObject] = {}
    for name in SCOPED:
        for entry in _list(ledger, name):
            record: JsonObject = json_object(entry)
            key: str = str(record.get("id") if name == "requirements" else record.get("requirementId"))
            part: JsonObject = parts.setdefault(assigned.get(key, UNBOUND), {})
            part[name] = [*_list(part, name), entry]
    return parts


def _publish(path: Path, value: JsonValue) -> None:
    """Write one file atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def write_ledger(index: Path, ledger: JsonObject) -> None:
    """Write a whole ledger as its index and parts.

    Args:
        index: The ledger's index file.
        ledger: The whole ledger.

    """
    folder: Path = parts_folder(index)
    previous: list[str] = (
        [name for name in _list(_read_object(index), PARTS_KEY) if isinstance(name, str)] if index.is_file() else []
    )
    parts: dict[str, JsonObject] = _split(ledger)
    for name, part in parts.items():
        _publish(folder / f"{name}.json", part)
    for name in set(previous) - set(parts):
        (folder / f"{name}.json").unlink(missing_ok=True)
    names: list[JsonValue] = [*sorted(parts)]
    kept: JsonObject = {key: [] if key in SCOPED else value for key, value in ledger.items()}
    _publish(index, {**kept, PARTS_KEY: names})
