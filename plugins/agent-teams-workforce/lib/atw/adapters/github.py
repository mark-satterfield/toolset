"""``GitHubCli``: the :class:`atw.ports.GitHub` adapter over ``gh`` and the project's pull request command."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from atw import env
from atw.command import CommandResult, run_command

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from atw.ports import PullRequestState

PR_URL: Final[re.Pattern[str]] = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)")


class GitHubError(RuntimeError):
    """A GitHub call failed."""


def _query(urls: Sequence[str]) -> str:
    parts: list[str] = []
    for index, url in enumerate(urls):
        match: re.Match[str] | None = PR_URL.search(url)
        if match is None:
            message: str = f"not a pull request URL: {url}"
            raise GitHubError(message)
        owner, name, number = match.groups()
        parts.append(
            f'p{index}: repository(owner: "{owner}", name: "{name}") {{ pullRequest(number: {number}) {{ state }} }}',
        )
    return "query { " + " ".join(parts) + " }"


def _state(raw: object) -> PullRequestState:
    if raw == "MERGED":
        return "merged"
    if raw == "CLOSED":
        return "closed"
    return "open"


@dataclass(frozen=True)
class GitHubCli:
    """Read pull request states and open pull requests."""

    executable: str = "gh"
    pr_command: str | None = None

    async def pull_request_states(self, urls: Sequence[str]) -> Mapping[str, PullRequestState]:
        """Read the state of every pull request in one ``gh api graphql`` call.

        Returns:
            URL to state.

        Raises:
            GitHubError: A URL is not a pull request URL, or the call failed.

        """
        if not urls:
            return {}
        argv: list[str] = [self.executable, "api", "graphql", "-f", f"query={_query(urls)}"]
        result: CommandResult = await run_command(argv, time_limit=env.seconds(env.Var.GIT_TIMEOUT))
        if not result.ok:
            message: str = f"gh api graphql exited {result.returncode}: {result.stderr.strip()}"
            raise GitHubError(message)
        document: object = json.loads(result.stdout)
        data: object = document.get("data", {}) if isinstance(document, dict) else {}
        states: dict[str, PullRequestState] = {}
        for index, url in enumerate(urls):
            entry: object = data.get(f"p{index}") if isinstance(data, dict) else None
            pull: object = entry.get("pullRequest") if isinstance(entry, dict) else None
            states[url] = _state(pull.get("state") if isinstance(pull, dict) else None)
        return states

    async def open_pull_request(self, worktree: Path, base: str, *, title: str, body: str) -> str:
        """Open the worktree branch's pull request with ``ATW_PR_COMMAND``.

        Returns:
            The pull request URL.

        Raises:
            GitHubError: The command failed or printed no pull request URL.

        """
        command: str = self.pr_command or env.required(env.Var.PR_COMMAND)
        result: CommandResult = await run_command(
            [command, "--title", title, "--body", body, "--base", base],
            time_limit=env.seconds(env.Var.GIT_TIMEOUT),
            cwd=worktree,
        )
        match: re.Match[str] | None = PR_URL.search(result.stdout)
        if not result.ok or match is None:
            message: str = f"{command} in {worktree} exited {result.returncode} without a pull request URL"
            raise GitHubError(message)
        return match.group(0)
