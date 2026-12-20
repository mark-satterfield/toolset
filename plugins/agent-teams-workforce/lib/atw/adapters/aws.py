"""``AwsCli``: the :class:`atw.ports.Aws` adapter over the AWS CLI; reads only."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.command import CommandResult, run_command

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

AWS: Final = "aws"
STACK_MISSING: Final[re.Pattern[str]] = re.compile(r"does not exist", re.IGNORECASE)
SSM_BATCH: Final = 10


class AwsError(RuntimeError):
    """An AWS CLI call failed."""


async def _aws(
    executable: str,
    arguments: Sequence[str],
    *,
    profile: str,
    ok_missing: bool = False,
) -> object | None:
    ok_codes: frozenset[int] = frozenset({0, 254}) if ok_missing else frozenset({0})
    argv: list[str] = [executable, *arguments, "--profile", profile, "--output", "json"]
    result: CommandResult = await run_command(
        argv,
        time_limit=env.seconds(env.Var.GIT_TIMEOUT),
        ok_codes=ok_codes,
    )
    if ok_missing and result.returncode != 0 and STACK_MISSING.search(result.stderr):
        return None
    if result.returncode != 0:
        message: str = f"{' '.join(argv)} exited {result.returncode}: {result.stderr.strip()}"
        raise AwsError(message)
    parsed: object = json.loads(result.stdout or "{}")
    return parsed


@dataclass(frozen=True)
class AwsCli:
    """Read stacks and SSM parameters."""

    executable: str = AWS

    async def stack_tags(self, stack: str, *, profile: str) -> Mapping[str, str] | None:
        """Read a stack's tags.

        Returns:
            Tag key to value, or None when the stack does not exist.

        """
        document: object | None = await _aws(
            self.executable,
            ["cloudformation", "describe-stacks", "--stack-name", stack],
            profile=profile,
            ok_missing=True,
        )
        if not isinstance(document, dict):
            return None
        stacks: object = document.get("Stacks", [])
        first: object = stacks[0] if isinstance(stacks, list) and stacks else {}
        tags: object = first.get("Tags", []) if isinstance(first, dict) else []
        return {
            str(tag["Key"]): str(tag["Value"])
            for tag in (tags if isinstance(tags, list) else [])
            if isinstance(tag, dict) and "Key" in tag and "Value" in tag
        }

    async def ssm_parameters_exist(
        self,
        names: Sequence[str],
        *,
        profile: str,
        region: str | None = None,
    ) -> Mapping[str, bool]:
        """Check which SSM parameters exist, ten names per call.

        Args:
            names: The parameter names.
            profile: The AWS profile.
            region: The region to read them in; the profile's own when None.

        Returns:
            Name to whether it exists.

        """
        found: set[str] = set()
        for start in range(0, len(names), SSM_BATCH):
            batch: Sequence[str] = names[start : start + SSM_BATCH]
            document: object | None = await _aws(
                self.executable,
                ["ssm", "get-parameters", *(["--region", region] if region else []), "--names", *batch],
                profile=profile,
            )
            parameters: object = document.get("Parameters", []) if isinstance(document, dict) else []
            found |= {
                str(item["Name"])
                for item in (parameters if isinstance(parameters, list) else [])
                if isinstance(item, dict)
            }
        return {name: name in found for name in names}
