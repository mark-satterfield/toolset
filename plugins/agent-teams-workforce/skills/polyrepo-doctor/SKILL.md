---
name: polyrepo-doctor
description: >-
  Health check for the project's repositories and the steward's records of them: reconcile
  disk, GitHub and the manifest; check that every repo carries the current shared
  `AGENTS.md` blocks; audit every repo's beads and the beads fleet list; check that no
  deprecated repo has an open pull request and none is overdue for archiving; check that every governance entry and
  knowledge-store pointer still resolves; check the template types with the naming command;
  check that every
  repository records a tier. Reports findings, and with `--fix` repairs every finding it can. Use for
  a health check before a release, after significant changes, on a schedule, or on request.
---

# Polyrepo Doctor

The tool is `uv run "${CLAUDE_PLUGIN_ROOT}/skills/polyrepo-repo/scripts/polyrepo.py"` (see
the `polyrepo-repo` skill for its commands). Every check is deterministic and runs in the
tool: start from `doctor --json`, or `doctor --fix --json` to repair first.

## Checks

| Check | What it runs | Clean when |
|---|---|---|
| `reconcile` | `reconcile` | no open finding; a deprecated or archived repo with no local clone is normal (`deprecate` deletes the clone) and raises none. A manifest entry with no tier is a `tier-missing` finding, repaired by `reconcile --fix`. A `create-unfinished` finding has no automatic repair: `create` finishes that repository (the **polyrepo-repo** skill), and the other checks leave it out |
| `agents-sync` | `agents-sync --check` | every repo on disk that is not deprecated has the current shared `AGENTS.md` blocks |
| `hooks-sync` | `hooks-sync --check` | every repo on disk that is not deprecated registers the current shared hooks in its `.claude/settings.json` |
| `checks-sync` | `checks-sync --check` | every repo on disk that is not deprecated has the current canonical code checks of its technologies (`.code-checks/`, the canonical configuration files, the assembled `.pre-commit-config.yaml`, the `lint` task), nothing that contradicts them, every repository file consuming them, and the commit hook installed. A note on a repository's own file (a tsconfig or ESLint config that weakens the base, missing Node devDependencies) is tier 1 work in that repository |
| `tooling-sync` | `tooling-sync --check` | every repo that is not deprecated (the control repo excluded) holds current copies of the tooling the config's `tooling_sync.files` names for it (the GitNexus scripts, the project skills, a library's release script) |
| `control-pointers` | `control-pointers`: the tracked files of every repo that is not deprecated (the control repo excluded), the records `rename.sweep_exclude` lists left out | no line names a variable `control_pointers.variables` lists, the control repo's path or a relative path that climbs into it. Kind: `control-pointer` (the file, line and text). Not repaired by `--fix`: fix the line in the repository (a product file of a product repository through a worktree and a pull request) and its source in the control repo |
| `gitnexus-sync` | `gitnexus-sync --check` | every repo that is not deprecated has `.gitnexusrc`, the `.gitnexus` ignore rule, the current `.claude/skills/gitnexus/` and the re-index git hook; the GitNexus group holds exactly those repos and no other member: a repo missing from the group is named in the finding (added under `--fix`), and a member that is none of them (its clone is missing, or the repository is deprecated or archived) is named in the finding (removed under `--fix`) |
| `beads` | `polyrepo-beads/scripts/audit-fleet.sh --json` over every non-deprecated, non-archived repo on disk, in every app space | no anomaly |
| `beads-setup` | `beads-setup --check`: every non-deprecated, non-archived repo (whatever its lifecycle, `planned` included) has `.beads/config.yaml`, `metadata.json` and `.beads/.gitignore` committed, a beads sync remote and Dolt remote `origin` that name its GitHub repository (`beads-remote-stale` otherwise; `beads-setup` repairs it), an entry in the beads fleet list, and a `.gitignore` with the beads and standard ignores | no gap |
| `beads-fleet` | `beads-fleet`: the beads fleet list (`repos.additional` in the control repo's `.beads/config.yaml`), which the project's fleet-watch launchd agent watches | every listed path exists and is an active fleet repo, and every active repo with a `.beads` folder is listed |
| `environment` | `environment`: every non-deprecated, non-archived Python repo (a `pyproject.toml` and an `install` task in its Taskfile) | `.venv/bin/python` exists and runs, every declared dependency is installed and importable, and `aws_cdk` imports wherever the code uses it. A gap is repaired with `environment <repo> --fix` (removes a `.venv` whose interpreter is missing, a dangling link or does not start, then runs the repo's `task install --force`; it is not part of `doctor --fix`); a failure that needs a change to the repo's code or `pyproject.toml` is reported to the owner |
| `python-names` | `python-names`: every non-deprecated, non-archived repo with a `pyproject.toml` (the control repo excluded) | The repo's `pyproject.toml` name, import package and source folder compared with what the naming command gives the repository name (`name repository-names`); `src` present when the template that builds the repository's type renders a `pyproject.toml` and a `src` folder (never for a type the config makes without a template); `tests` present; no `__init__.py` in a project or team folder. A failure is repaired by `rename <repo> [--also R …]`, which opens a pull request; a missing `tests` folder is the repo's own work and is reported |
| `deprecated-prs` | `deprecated-prs`: every open pull request on GitHub in a repo of the owner whose name starts with `deprecated-` | no deprecated repo has an open pull request |
| `archive-due` | `archive-due --dry-run`: every deprecated repo whose `deprecated_on` is at least `deprecation.archive_after_days` (config) days ago, and every archived repo with a local clone | nothing is due and nothing is kept. Kinds: `archive-planned` (due; `doctor --fix` archives it), `archive-kept` (an open pull request in it), `archive-undated` (no valid `deprecated_on`), `archive-failed`, `archived-clone-kept` (the clone holds work that exists only on this machine) |
| `governance` | each manifest `governance` entry: its `location` exists, and a script or tool's `invoke` (up to its first `<placeholder>`) runs with `--help` | every entry resolves and runs |
| `knowledge` | each `location` or `pointer` entry in the knowledge store: every path in its `resolves` exists | every pointer resolves |
| `templates` | the config's `templates.kinds[].types`, the steward's map from repository types to the template that builds them, each checked with the naming command (`token check <type> --role type --where repository`) | the naming command accepts every listed type. Kind: `type-unknown`, with the command's violations |
| `organization` | the environment variable values the steward's record `organization-structure.md` states, against the environment variables | each stated value equals the variable's value. Kinds: `unset`, `differs`, `missing` |
| `test-command` | every local repo except the control repo and deprecated names | each declares the command that runs its whole test suite: a `test` task in its Taskfile, or a test command written as code in its AGENTS.md or CLAUDE.md, which is what the suite-run workflow runs. Kind: `no-test-command`. Report only: add the `test` task to the repository (tier 1 work in a product repository) |
| `versions` | `versions-sync --check`: every repo that is not deprecated, against the central version file (the `polyrepo-repo` skill's `references/versions.md`) | each `.skillspoke/versions.yaml` equals the central file, every version expression agrees with it, and no Lambda runtime literal of any family is written outside `shared-cdk-lib`. A family whose `selected` trails its `ga` is a notice, and a central file resolved more than 2 days ago is a finding. Report only: `--fix` does not run `versions-sync`; the daily `versions-update` job and the steward's `versions-update` do |
| `deprecated-clones` | every local clone whose name is a deprecated repository name, through the guard every clone deletion passes (the `deprecate` row of the `polyrepo-repo` skill) | no such clone may be the only copy of its work. Kind: `only-copy` (no repository under its name on GitHub, or work that origin lacks). Report only: `--fix` never acts on it and nothing deletes the clone automatically; the owner settles it |

The output is one findings list: each finding with its `check`, `subject` (repo or entry),
`kind` and `detail`, plus the count per check and, under `--fix`, what each repair did.
The project's daily launchd agent runs `doctor --fix`; where it writes its reports is in the
steward's organization record.

## `--fix`

`doctor --fix` runs `reconcile --fix`, `agents-sync`, `hooks-sync`, `checks-sync`, `gitnexus-sync`, `tooling-sync`, `beads-setup --all`, `beads-fleet --fix`,
`deprecated-prs --fix` and then `archive-due` before the checks; each commits and pushes what it changed.
`gitnexus-sync` removes every GitNexus group member that is no active clone: the group entry only, never a file, an index or a clone.
`archive-due` archives every deprecated repo that is due (the project's scheduled
`archive-due` job runs it daily too, so `doctor --fix` catches up a missed day).
`beads-fleet --fix` removes every listed path that is missing or not an active fleet repo
and adds every unlisted active repo with a `.beads` folder. `deprecated-prs --fix` closes
every open pull request in a deprecated repo with the comment "Closed: this repository is
deprecated." and keeps its branch. `agents-sync`, `hooks-sync`, `checks-sync`, `tooling-sync` and the `gitnexus-sync` files commit every repo on `main` and push it, whatever its tier (`AGENTS.md`,
`.claude/`, the GitNexus files and the code-check configuration are tier 2 in every repository): in a temporary `main` worktree when the
primary tree is on `develop`, followed by the same sync on `develop` in the primary tree, pushed directly. A finding names each branch
and its state (for example `main: outdated; develop: current`); a branch that cannot be brought up to origin (`stale-main`, `stale-develop`)
or whose push the remote rejects (`committed`) keeps its finding until that is settled. What stays open needs judgment:

- Reconcile judgment findings: settle them as the `polyrepo-repo` skill's finding table
  says, then run `reconcile` again.
- `archive-kept`: an open pull request (close it with `deprecated-prs --fix`, or report it when
  it must be kept) holds the repo deprecated; the next run
  archives it. `archived-clone-kept`: report the clone and the work that exists only there to
  the owner; never delete it. A repository is never deleted, and you never propose deleting one.
- A beads anomaly: repair the repo with the **polyrepo-beads** skill (`converge-repo.sh`,
  its troubleshooting runbook).
- A governance entry or knowledge pointer that no longer resolves: find where the thing now
  lives and update the entry (**polyrepo-governance** or **polyrepo-info**), or retire it
  with the reason when the thing is gone.
- A `templates` finding (`type-unknown`): the config's template map lists a type the naming
  command refuses. Correct the map in `.polyrepo/config.yaml` to the types the command accepts.

Report exactly what changed and what is still open.

## Boundaries

Every write goes through the tool or the owning skill (**polyrepo-repo**,
**polyrepo-info**, **polyrepo-governance**, **polyrepo-beads**) and its learning protocol.
Every change to a vault document goes to the `filing-clerk`.
