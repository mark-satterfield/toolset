## Instructions for Agent Teams Workforce

This project uses Agent Teams Workforce (the `agent-teams-workforce` plugin): bounded
specialist agents that run the SDLC through workflow scripts, with maker, checker and approver
kept separate.

- **How the SDLC pipelines behave** (lanes, steps, statuses, holds, retries, tests, who runs
  them): `blueprint/` at the root of the installed plugin, starting at `blueprint/README.md`. It
  is the one authority; a rule about the pipelines stated anywhere else yields to it. Only the
  owner runs `keeper.py` and `supervisor.py`.
- **Agent taxonomy, teams, full roster:** `AGENT-TEAMS-WORKFORCE.md` at the root of the installed
  plugin. The installed plugin root is the `installPath` of
  `agent-teams-workforce@mark-satterfield` in `$CLAUDE_CONFIG_DIR/plugins/installed_plugins.json`
  (`$CLAUDE_CONFIG_DIR` defaults to `~/.claude`).
- **Commands:** the plugin's slash commands, `/agent-teams-workforce:<command>`.
