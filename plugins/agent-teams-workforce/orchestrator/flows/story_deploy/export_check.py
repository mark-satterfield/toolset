"""The exports check: which CloudFormation exports a synthesized assembly imports that AWS dev lacks.

A stack imports an export by a literal name (``Fn::ImportValue``). An export another stack of the
same assembly declares is created by this deploy, so it is not looked for. Every other imported
export AWS dev does not hold in the importing stack's region is missing: the matrix records no
producer of exports, so the deploy waits until another repository's deploy creates it.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from orchestrator.flows.story_deploy.ssm_check import Reads, SsmCheckError, qualified

if TYPE_CHECKING:
    from collections.abc import Sequence

    from atw.ports import Aws

    from orchestrator.flows.story_deploy.ssm_check import Stack

IMPORT_VALUE: Final = "Fn::ImportValue"


def _template(stack: Stack) -> dict[str, object]:
    """Read a stack's synthesized template.

    Returns:
        The template.

    Raises:
        SsmCheckError: The template cannot be read.

    """
    try:
        template: object = json.loads(stack.template.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        message: str = f"the template {stack.template} of {stack.name} could not be read: {error}"
        raise SsmCheckError(message) from error
    return {str(key): value for key, value in template.items()} if isinstance(template, dict) else {}


def _imported(node: object) -> set[str]:
    """Collect the literal export names a template node imports.

    Returns:
        The names.

    """
    if isinstance(node, list):
        return {name for value in node for name in _imported(value)}
    if not isinstance(node, dict):
        return set()
    named: object = node.get(IMPORT_VALUE)
    own: set[str] = {named} if isinstance(named, str) else set()
    return own | {name for value in node.values() for name in _imported(value)}


def _declared(template: dict[str, object]) -> set[str]:
    """Collect the literal export names a template's outputs declare.

    Returns:
        The names.

    """
    outputs: object = template.get("Outputs")
    rows: list[object] = list(outputs.values()) if isinstance(outputs, dict) else []
    exports: list[object] = [row.get("Export") for row in rows if isinstance(row, dict)]
    names: list[object] = [export.get("Name") for export in exports if isinstance(export, dict)]
    return {name for name in names if isinstance(name, str)}


def imports(stacks: Sequence[Stack]) -> Reads:
    """Collect the exports the stacks import that no stack of the same assembly declares.

    A template that cannot be read raises ``SsmCheckError`` (:func:`_template`).

    Returns:
        Each export name with the regions it is imported in.

    """
    templates: list[tuple[Stack, dict[str, object]]] = [(stack, _template(stack)) for stack in stacks]
    declared: set[str] = {name for _, template in templates for name in _declared(template)}
    pairs: list[tuple[str, str | None]] = [
        (name, stack.region) for stack, template in templates for name in _imported(template) - declared
    ]
    return {name: {region for named, region in pairs if named == name} for name, _ in pairs}


async def missing_exports(aws: Aws, needed: Reads, profile: str) -> list[str]:
    """Find the imported exports AWS dev does not hold in the regions they are imported in.

    Returns:
        Each missing export (``qualified``), sorted.

    Raises:
        SsmCheckError: AWS dev's exports could not be read.

    """
    regions: list[str | None] = sorted({region for wanted in needed.values() for region in wanted}, key=str)
    missing: set[str] = set()
    for region in regions:
        try:
            held: frozenset[str] = await aws.exports(profile=profile, region=region)
        except (RuntimeError, ValueError) as error:
            message: str = f"AWS dev's CloudFormation exports could not be read: {error}"
            raise SsmCheckError(message) from error
        missing |= {qualified(name, region) for name, wanted in needed.items() if region in wanted and name not in held}
    return sorted(missing)
