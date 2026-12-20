"""``CdkCli``: the :class:`atw.ports.Cdk` adapter, always ``npx --yes aws-cdk@latest``, never an installed ``cdk``."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.command import CommandResult, run_command
from atw.ports import DeployResult, SynthResult

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

CDK: Final[tuple[str, ...]] = ("npx", "--yes", "aws-cdk@latest")
ASSEMBLY_DIR: Final = "cdk.out"
OUTPUTS_FILE: Final = "cdk-outputs.json"


def _read_outputs(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        document: object = json.load(handle)
    if not isinstance(document, dict):
        return {}
    return {
        f"{stack}.{key}": str(value)
        for stack, outputs in document.items()
        if isinstance(outputs, dict)
        for key, value in outputs.items()
    }


@dataclass(frozen=True)
class CdkCli:
    """Run the CDK CLI in an app folder."""

    command: tuple[str, ...] = CDK

    async def synth(self, app_dir: Path, *, profile: str) -> SynthResult:
        """Synthesize the app into its ``cdk.out``.

        Args:
            app_dir: The CDK app folder.
            profile: The AWS profile.

        Returns:
            Whether synth succeeded, and the assembly folder.

        """
        assembly: Path = app_dir / ASSEMBLY_DIR
        argv: list[str] = [*self.command, "synth", "--profile", profile, "--output", str(assembly), "--quiet"]
        result: CommandResult = await run_command(argv, time_limit=env.seconds(env.Var.SUITE_TIMEOUT), cwd=app_dir)
        return SynthResult(ok=result.ok, assembly=assembly)

    async def deploy(
        self,
        app_dir: Path,
        stacks: Sequence[str],
        *,
        profile: str,
        tags: Mapping[str, str],
    ) -> DeployResult:
        """Deploy stacks without an approval prompt, with tags, and read their outputs.

        Args:
            app_dir: The CDK app folder.
            stacks: The stacks to deploy.
            profile: The AWS profile.
            tags: Stack tags, for example ``DeployedCommit``.

        Returns:
            Whether the deploy succeeded, its stacks and their outputs as ``<stack>.<output>``.

        """
        outputs_file: Path = app_dir / OUTPUTS_FILE
        argv: list[str] = [*self.command, "deploy", *stacks, "--profile", profile, "--require-approval", "never"]
        argv += ["--outputs-file", str(outputs_file)]
        argv += [part for key, value in sorted(tags.items()) for part in ("--tags", f"{key}={value}")]
        result: CommandResult = await run_command(argv, time_limit=env.seconds(env.Var.SUITE_TIMEOUT), cwd=app_dir)
        outputs: dict[str, str] = await asyncio.get_running_loop().run_in_executor(None, _read_outputs, outputs_file)
        return DeployResult(ok=result.ok, stacks=tuple(stacks), outputs=outputs)
