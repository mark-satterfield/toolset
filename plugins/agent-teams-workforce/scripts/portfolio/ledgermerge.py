"""Merge two versions of a regression ledger against the version both came from.

Parallel Stories of a repository each write the regression ledger (``ledgerstore``). The merge is by
entry and then by field, never by line: what only one side changed, added or removed is taken from
that side, so an entry only the base and theirs hold stays out. Two changes of the same list of
values are both applied. Any other two changes of one field keep ours, and an entry one side
changed and the other removed is kept, so no obligation is lost; both are reported. The execution
evidence is ours: it describes a run of our tree, and the next verification writes it again.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from contracts import JsonObject, JsonValue, json_object

if TYPE_CHECKING:
    from collections.abc import Sequence

KEYS: Final[dict[str, tuple[str, ...]]] = {
    "components": ("id",),
    "requirements": ("id",),
    "mappings": ("requirementId", "kind", "runId"),
    "runs": ("id",),
    "replacements": ("requirementId", "kind", "oldTestId"),
    "deployedRuns": ("runId",),
}
"""The ledger's lists of entries, and the fields that identify an entry of each."""
OURS: Final = "execution"
PROVEN: Final = "proven"


def _rows(ledger: JsonObject, name: str) -> dict[str, JsonObject]:
    """Index one list of a ledger by its entries' keys.

    Returns:
        Each entry by its key; empty when the ledger has no such list.

    Raises:
        ValueError: Two entries have the same key.

    """
    listed: JsonValue = ledger.get(name)
    rows: list[JsonObject] = [json_object(row) for row in (listed if isinstance(listed, list) else [])]
    found: dict[str, JsonObject] = {json.dumps([row.get(field) for field in KEYS[name]]): row for row in rows}
    if len(found) != len(rows):
        message: str = f"{name}: two entries have the same {', '.join(KEYS[name])}"
        raise ValueError(message)
    return found


def _merged_list(base: Sequence[JsonValue], ours: Sequence[JsonValue], theirs: Sequence[JsonValue]) -> list[JsonValue]:
    """Apply both sides' additions and removals to a list whose order carries no meaning.

    Returns:
        Our values without those they removed, then the values they added.

    """
    before, left, right = ({json.dumps(value, sort_keys=True) for value in side} for side in (base, ours, theirs))
    kept: list[JsonValue] = [
        value for value in ours if (text := json.dumps(value, sort_keys=True)) in right or text not in before
    ]
    added: list[JsonValue] = [
        value for value in theirs if (text := json.dumps(value, sort_keys=True)) not in left and text not in before
    ]
    return [*kept, *added]


def _merged_value(
    where: str,
    base: JsonValue,
    ours: JsonValue,
    theirs: JsonValue,
    kept: list[str],
) -> JsonValue:
    """Merge one value; None stands for an absent one.

    Args:
        where: The value's place, for the report.
        base: The value both sides came from.
        ours: Our value.
        theirs: Their value.
        kept: Receives each place where both sides changed a value and one was kept.

    Returns:
        The merged value, or None when it is removed.

    """
    if theirs == ours:
        return ours
    if theirs == base:
        return ours
    if ours == base:
        return theirs
    if isinstance(ours, list) and isinstance(theirs, list):
        return _merged_list(base if isinstance(base, list) else [], ours, theirs)
    if isinstance(ours, dict) and isinstance(theirs, dict):
        return _merged_fields(where, base if isinstance(base, dict) else {}, ours, theirs, kept)
    kept.append(where)
    return theirs if ours is None else ours


def _merged_fields(
    where: str,
    base: JsonObject,
    ours: JsonObject,
    theirs: JsonObject,
    kept: list[str],
) -> JsonObject:
    """Merge an object field by field.

    Returns:
        The merged object.

    """
    merged: JsonObject = {
        name: _merged_value(f"{where}.{name}", base.get(name), ours.get(name), theirs.get(name), kept)
        for name in dict.fromkeys((*ours, *theirs))
    }
    return {name: value for name, value in merged.items() if value is not None or name in ours}


def _merged_rows(name: str, sides: Sequence[JsonObject], kept: list[str]) -> list[JsonValue]:
    """Merge one list of entries by key, in our order and then theirs.

    Returns:
        The merged entries.

    """
    base, ours, theirs = (_rows(side, name) for side in sides)
    merged: list[JsonValue] = [
        _merged_value(f"{name} {key}", base.get(key), ours.get(key), theirs.get(key), kept)
        for key in dict.fromkeys((*ours, *theirs))
    ]
    return [row for row in merged if row is not None]


def _errors(ledger: JsonObject) -> list[str]:
    """Find what a merge left pointing at nothing.

    Returns:
        One line per mapping, requirement or deployed run that names a removed entry.

    """
    requirements: dict[str, JsonObject] = _rows(ledger, "requirements")
    runs: set[str] = {str(row["id"]) for row in _rows(ledger, "runs").values()}
    components: set[str] = {str(row["id"]) for row in _rows(ledger, "components").values()}
    ids: set[str] = {str(row["id"]) for row in requirements.values()}
    mappings: list[JsonObject] = [*_rows(ledger, "mappings").values()]
    errors: list[str] = [
        f"mapping of {row['requirementId']} names an unknown requirement or run {row['runId']}"
        for row in mappings
        if row["requirementId"] not in ids or row["runId"] not in runs
    ]
    errors.extend(
        f"requirement {row['id']} names an unknown component"
        for row in requirements.values()
        if not {str(name) for name in _listed(row, "componentIds")} <= components
    )
    errors.extend(
        f"deployed run {row['runId']} is no run of the ledger"
        for row in _rows(ledger, "deployedRuns").values()
        if row["runId"] not in runs
    )
    return errors


def _listed(row: JsonObject, name: str) -> list[JsonValue]:
    value: JsonValue = row.get(name)
    return value if isinstance(value, list) else []


def _mapped(ledger: JsonObject) -> set[str]:
    """List the pairs of requirement and test the ledger's mappings name.

    Returns:
        Each pair as JSON text.

    """
    return {
        json.dumps([row["requirementId"], test])
        for row in _rows(ledger, "mappings").values()
        for test in _listed(row, "testIds")
    }


def merge(base: JsonObject, ours: JsonObject, theirs: JsonObject) -> tuple[JsonObject, list[str]]:
    """Merge two versions of a ledger, whose paths name the same tree, against the version both came from.

    Args:
        base: The version both came from; empty when there is none.
        ours: Our version.
        theirs: Their version.

    Returns:
        The merged ledger, and each place where both sides changed a value and one was kept.

    Raises:
        ValueError: A version repeats an entry's key, or the result points at a removed entry.

    """
    kept: list[str] = []
    sides: tuple[JsonObject, ...] = (base, ours, theirs)
    merged: JsonObject = {}
    for name in dict.fromkeys((*ours, *theirs)):
        if name in KEYS:
            merged[name] = _merged_rows(name, sides, kept)
        elif name == OURS:
            merged[name] = ours.get(name, [])
        else:
            merged[name] = _merged_value(name, base.get(name), ours.get(name), theirs.get(name), kept)
    mapped: set[str] = _mapped(merged)
    pairs: list[JsonObject] = [json_object(pair) for pair in _listed(merged, PROVEN)]
    merged[PROVEN] = [pair for pair in pairs if json.dumps([pair["requirementId"], pair["testId"]]) in mapped]
    errors: list[str] = _errors(merged)
    if errors:
        raise ValueError("; ".join(errors))
    return merged, kept
