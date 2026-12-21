"""``CdkCli``: the :class:`atw.ports.Cdk` adapter, always ``npx --yes aws-cdk@latest``, never an installed ``cdk``."""

from __future__ import annotations

import asyncio
import json
import re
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
DEPLOY_SECONDS: Final = 7200.0
"""How long one ``cdk deploy`` may run: CloudFormation creates some resources (a distribution) slowly."""
_TERMINAL_ESCAPE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _printed(result: CommandResult) -> str:
    """Join what a command printed, without the terminal color sequences cdk writes.

    Returns:
        Stdout, then stderr.

    """
    return _TERMINAL_ESCAPE.sub("", "\n".join(part for part in (result.stdout, result.stderr) if part))


def _context(values: Mapping[str, str] | None) -> list[str]:
    """Build the ``--context`` options of a command.

    Returns:
        ``--context key=value`` for each value, sorted by key.

    """
    return [part for key, value in sorted((values or {}).items()) for part in ("--context", f"{key}={value}")]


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

    async def synth(self, app_dir: Path, *, profile: str, context: Mapping[str, str] | None = None) -> SynthResult:
        """Synthesize the app into its ``cdk.out``.

        Args:
            app_dir: The CDK app folder.
            profile: The AWS profile.
            context: ``--context`` values, for example ``env``.

        Returns:
            Whether synth succeeded, the assembly folder and what the command printed.

        """
        assembly: Path = app_dir / ASSEMBLY_DIR
        argv: list[str] = [*self.command, "synth", "--profile", profile, *_context(context)]
        argv += ["--output", str(assembly), "--quiet"]
        result: CommandResult = await run_command(argv, time_limit=env.seconds(env.Var.SUITE_TIMEOUT), cwd=app_dir)
        return SynthResult(ok=result.ok, assembly=assembly, output=_printed(result))

    async def deploy(
        self,
        app_dir: Path,
        stacks: Sequence[str],
        *,
        profile: str,
        tags: Mapping[str, str],
        context: Mapping[str, str] | None = None,
    ) -> DeployResult:
        """Deploy stacks without an approval prompt, with tags, and read their outputs.

        Args:
            app_dir: The CDK app folder.
            stacks: The stacks to deploy; every stack of the app (``--all``) when empty.
            profile: The AWS profile.
            tags: Stack tags, for example ``DeployedCommit``.
            context: ``--context`` values, for example ``env``.

        Returns:
            Whether the deploy succeeded, its exit code, what it printed, its stacks and their
            outputs as ``<stack>.<output>``.

        """
        outputs_file: Path = app_dir / OUTPUTS_FILE
        argv: list[str] = [*self.command, "deploy", *(stacks or ("--all",)), "--profile", profile, *_context(context)]
        argv += ["--require-approval", "never", "--output", str(app_dir / ASSEMBLY_DIR)]
        argv += ["--outputs-file", str(outputs_file)]
        argv += [part for key, value in sorted(tags.items()) for part in ("--tags", f"{key}={value}")]
        result: CommandResult = await run_command(argv, time_limit=DEPLOY_SECONDS, cwd=app_dir)
        outputs: dict[str, str] = await asyncio.get_running_loop().run_in_executor(None, _read_outputs, outputs_file)
        return DeployResult(
            ok=result.ok,
            stacks=tuple(stacks),
            outputs=outputs,
            exit_code=result.returncode,
            output=_printed(result),
        )
