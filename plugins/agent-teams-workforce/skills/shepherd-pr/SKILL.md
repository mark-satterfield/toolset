---
name: shepherd-pr
version: 5.0.0
description: Shepherd a PR until it qualifies for merging — work through everything on it that keeps it from qualifying, deciding each thing from the PR and its repository alone, with a defensible audit trail. Invoking the skill runs its own loop (scripts/shepherd-pr.sh), at most 3 working passes by default; each pass is one headless session running the /agent-teams-workforce:fix-pr command. The shepherd asks no person anything and uses no project documentation outside the repository. It ends when the PR qualifies for merging, when it cannot fix what is left, or when something other than the PR blocks it; merging and closing are not its job.
category: github
tags: [pr-review, coderabbit, bot-feedback, thread-resolution, ci-triage, merge-warden]
author: Claude Code Flow
requires:
  - github-cli
  - git
  - jq
capabilities:
  - Work through a PR until GitHub's merge requirement facts show it qualifies for merging
  - Start one headless fix pass whenever GitHub shows something keeping it from qualifying
  - Wait on running checks without spending a session
  - End, naming what is still unfixed, when the limit of working passes is reached and another would be needed, or the wait limit runs out
  - End straight away, giving each cause, when everything left has a cause outside the repository
  - End as blocked, naming the cause, when something other than the PR stops its passes
---

# PR Shepherd Skill

> **Shepherd PR Reviews:** Work through the issues on a PR until it qualifies for merging. Whenever GitHub shows something that keeps it from qualifying, start one pass, up to the limit of working passes, that triages every open thread, decides a disposition itself, executes it, resolves the thread, fixes whatever keeps the PR from qualifying under the rule in `/agent-teams-workforce:fix-pr` ("What a pass fixes"), and leaves behind a defensible audit trail. The shepherd's job ends when the PR qualifies for merging, when it cannot fix what is left, or when something other than the PR blocks it. Merging and closing are not its job: whether a PR is merged by auto-merge or by a person is the owner's choice, and the shepherd neither waits for nor watches it.

## Invocation Model

Invoking this skill means shepherding the PR **until it qualifies for merging, the shepherd cannot fix what is left, or something other than the PR blocks it**. The loop lives in this skill's own script, `scripts/shepherd-pr.sh`, beside this SKILL.md. Run it; do not make a pass yourself — each pass is the `/agent-teams-workforce:fix-pr` command, which the loop starts.

```bash
bash "<this skill's base directory>/scripts/shepherd-pr.sh" <pr-number> [owner/repo] [working-directory]
```

- `<this skill's base directory>` is the directory this SKILL.md was loaded from (Claude Code states it as the skill's base directory when the skill loads; for the plugin copy it is `${CLAUDE_PLUGIN_ROOT}/skills/shepherd-pr`). Use that absolute path; never a path into some other repository.
- `[working-directory]` must be a linked git worktree of the PR's repository holding the PR's head branch — passes rebase, commit and push there, and a primary working tree is never written. Get it from the plugin's one worktree mechanism, which reuses the tree registered for the branch or creates one inside the repository: `python3 "<plugin root>/scripts/portfolio/gitutils.py" provision --repo <repo> --branch <head> --name <repo>-pr<number> --from-origin` (`<plugin root>` is two directories above this skill's base directory). Pass the `worktree` it prints; when it prints `error` or `ok: false`, report that and stop. Never run `git worktree add` yourself and never write a worktree path: `gitutils.py provision` alone decides where a worktree lives.
- The script runs until it ends on its own — often hours. In an interactive session, start it with `run_in_background: true` and wait for its exit notification. In a headless `claude -p` session, which cannot outlive its last turn, run it in the foreground with the largest `timeout` the Bash tool allows (the caller raises the ceiling through `BASH_MAX_TIMEOUT_MS`). If the command is cut off by the tool's timeout before the script exits, run the same command again; the script re-reads GitHub and carries on, with the working passes already made still counted.
- Report the script's exit status and its last line.

### Exit status

| Exit | Outcome (`ending` file) | Meaning |
|:--|:--|:--|
| `0` | `qualifies` | The PR qualifies for merging. The job is done. |
| `0` | `merged` or `closed` | The PR was already merged or closed. Nothing is left for the shepherd. |
| `1` | — | The shepherd could not start: bad arguments, a missing tool, or the script is not in the plugin. |
| `2` | `could-not-fix` | The shepherd could not fix the PR. The message says that the limit of working passes was reached and names what is still unfixed, or gives the cause of everything left when all of it is outside the repository, or names what it was still waiting on. |
| `3` | `blocked` | Something other than the PR stopped the shepherd: its passes could not work (below), or GitHub could not be read. The message names the cause. Nothing is known to be wrong with the PR; once the cause is cleared, run the shepherd again. |

Every ending the loop reaches is also written as one tab-separated line, `<exit> <outcome> <message>`, to `ending` in `SHEPHERD_LOG_DIR`, so a caller that runs the skill inside a session and cannot see the exit status reads it there.

Why this scheme: both `0` endings mean the shepherd's job is done and a caller has nothing to do about the shepherd; `2` says the PR holds a problem, `3` says something else has to be cleared before a shepherd can work, and `1` says the shepherd never ran.

### How a pass is started

Each pass is a fresh headless `claude --print` session, run in the working directory, whose prompt is the command. The session loads this plugin with `--plugin-dir <plugin root>` (the plugin the loop script belongs to), so the command exists whatever repository the working directory is in, including one where the plugin is not enabled:

```text
/agent-teams-workforce:fix-pr <pr-number> <owner/repo> "<working-directory>"
```

Each pass's full output is kept as stream-json in `pass-<time>-<n>.jsonl`, and the loop's own lines in `loop.log`, under `SHEPHERD_LOG_DIR` (default `${CLAUDE_CONFIG_DIR:-~/.claude}/shepherd-pr/<owner>-<repo>-<pr>`). After each pass the loop prints whether the fix-pr command was loaded, how many tools the pass called and its result. What the session printed on stderr is in `pass-<time>-<n>.stderr`.

The loop removes the pipeline's stop variables (`ATW_STOP_FILE`, `ATW_KEEPER_STOP_FILE` and `ATW_KEEPER_STOP_FD`) from its environment before it starts anything: a shepherd is not a pipeline session, so a pipeline stop never stops a pass. Every other variable reaches the pass sessions.

The pass session runs with `SHEPHERD_PR_PASS=1` in its environment. A session that sees `SHEPHERD_PR_PASS=1` is inside a pass: it never runs `scripts/shepherd-pr.sh`, so a pass never starts a loop of its own.

### When the loop starts a pass, and when it ends

What the loop does, every iteration, deciding only from GitHub's own state:

| GitHub reports | The loop |
|:--|:--|
| `MERGED` or `CLOSED` | ends quietly, exit 0 |
| a failing or cancelled check, an unresolved review thread, a `CHANGES_REQUESTED` review newer than the last pass, a review decision of `CHANGES_REQUESTED` with a changes-requested review none of whose threads is still open (the pass dismisses it), a reviewer question or comment, a CodeRabbit reply or a review body (CodeRabbit's outside-diff findings live there) newer than the last pass, a merge conflict (`DIRTY`) or a branch behind its base (`BEHIND`) | starts ONE headless pass session (`/agent-teams-workforce:fix-pr`), unless one of the next two rows applies |
| something to fix, all of it covered by the last pass's record of causes outside the repository (below) | ends, exit 2, giving each cause, without starting another pass; while a check is still running or `mergeStateStatus` is `UNKNOWN`, it waits and polls again first, within `SHEPHERD_MAX_WAIT_SECONDS` |
| something else to fix, after `SHEPHERD_MAX_PASSES` (default 3) working passes (below) | ends, exit 2, saying that the limit was reached and naming what is still unfixed |
| nothing to fix, and the PR qualifies for merging: no review decision of `CHANGES_REQUESTED`, no unresolved review thread, every required check passed (`gh pr checks --required`; a repository that requires none passes), and `mergeStateStatus` is `CLEAN`, `HAS_HOOKS` or `UNSTABLE` | prints `PR #N qualifies for merging` and ends, exit 0 — it does not wait for the merge |
| nothing to fix, but the PR does not qualify yet: required checks still running, `mergeStateStatus` `BLOCKED`, `UNKNOWN` or `DRAFT` | waits and polls again — no session is spent; after `SHEPHERD_MAX_WAIT_SECONDS` (default 7200) of waiting since the last pass it ends, exit 2, saying what it is still waiting on |
| the PR, its review threads or its required checks cannot be read | waits and polls again; after `SHEPHERD_MAX_WAIT_SECONDS` since the last pass it ends, exit 3, giving GitHub's error |
| any of the above, and the pass it started was blocked (below) | waits and starts another pass; ends, exit 3, once its waits between blocked passes in a row add up to `SHEPHERD_MAX_WAIT_SECONDS` |

`BEHIND` appears only when the repository requires the branch to be current, so the loop rebases a branch behind its base exactly when GitHub's requirements call for it.

### The limit of working passes

A working pass is every pass that is not blocked (below): one that changes nothing and one that pushes new commits both count. The loop makes at most `SHEPHERD_MAX_PASSES` of them (default 3), counted over the whole run. The limit is applied only when the loop has read GitHub again and would have to start another pass. So after the last working pass, a PR that qualifies still ends as `qualifies`, and one that is only waiting, for example on running checks, is still waited for.

The count is kept in `working-passes` in `SHEPHERD_LOG_DIR`. A run that was cut off before it reached an ending is carried on by the next run with the same `SHEPHERD_LOG_DIR`, with its count. After an ending, the next run starts its count again.

### When everything left has a cause outside the repository

A pass never works around a cause outside the repository and asks nobody about it. It records the cause in the audit comment, and in the file the loop names in `SHEPHERD_OUTSIDE_FILE` (`outside-pass-<n>.tsv` in `SHEPHERD_LOG_DIR`; see `/agent-teams-workforce:fix-pr`, "When the cause is outside the repository"): one line for each failing check or refused dismissal of a changes-requested review that it keeps unfixed, with the head commit the pass left. Nothing else can be covered by the record. "Blocked" is different: it means that the pass itself could not do its work.

The loop never trusts the record alone. It reads GitHub again and ends, exit 2, with the causes, only when all of these hold:

- The PR still does not qualify, and its head is the recorded commit.
- The record covers everything there is to fix: no other failing check, and no open thread, merge conflict, branch behind its base, other review to dismiss or new reviewer activity.
- The checks, threads and reviews could be read, no check is still running, and `mergeStateStatus` is not `UNKNOWN`. Until then the loop waits.

The record counts only until the next pass starts; each pass gets a new, empty file.

### When something other than the PR blocks a pass

A pass is blocked when any of these holds:

- Its session did not start, ended in an error (the Claude account limit, for example), ended before it finished, did not load the fix-pr command, or made no tool call.
- The pass wrote what blocked it to the file the loop names in `SHEPHERD_BLOCKED_FILE` (`blocked-pass-<n>.txt` in `SHEPHERD_LOG_DIR`; see `/agent-teams-workforce:fix-pr`, "When something other than the PR blocks the pass").
- A plugin hook refused to start one of the session's agents, and the open threads and the head commit are as they were before the pass.

A blocked pass never counts as a working pass, and any record of causes outside the repository is dropped. The loop waits before the next pass: the poll interval, doubled for each blocked pass in a row. A pass that is not blocked starts those waits again from the beginning. The wait does not depend on when an account limit resets, so a limit that outlasts `SHEPHERD_MAX_WAIT_SECONDS` ends the shepherd as `blocked`, and the message gives the reset time.

### Guards

The loop never merges and does not wait for a merge. Every pass session runs with deny rules on three commands: `gh pr merge`, because a pass never merges, and `obsidian-cli` and `bd`, because a pass judges and fixes using only the PR and the files of its repository, never project documentation outside it, a bead, a Story or a specification (`/agent-teams-workforce:fix-pr`, "What a pass uses"). Deny rules match the commands the pass itself runs, not what a git hook runs, and they cannot stop every route, so the written rule is what a pass follows. The script never decides what to do about a thread. Every decision is the pass's, and no pass asks a person for anything.

---

## 📖 Related

- **`scripts/shepherd-pr.sh`** (in this skill's directory): the deterministic loop. Starts one `/agent-teams-workforce:fix-pr` pass session whenever GitHub shows something to fix (a resolved but undismissed change request included), up to its limit of working passes, polls while the PR does not qualify yet and nothing is left to fix, and ends when the PR qualifies for merging (or is already merged or closed), when it cannot fix what is left, or when something other than the PR blocks it.
- **`/agent-teams-workforce:fix-pr`**: one pass — what a pass uses, how it decides, what it may read of the environment, causes outside the repository, the argument contract, the pass guards, Phases 1 to 6 and the safety checklist.
