---
name: pipeline-contracts
description: The one place for the pipeline contracts agents and code share outside a handback or a bead — the driver surface and ATW_* environment every orchestrator and headless session runs in, the Claude CLI rate-limit event, the composite ids, their phases, phase titles and role sets, the step journal, the steps of the build and deploy pipelines, and the build's public tooling-path rule (which changed paths a checkpoint commits and which tooling it preserves). Use whenever an agent reads an ATW_* variable, requests a stop, names a composite or a phase, or prints progress; never restate a name or value below from memory.
---

# Pipeline contracts

Five contracts live here. Each is defined once, in this skill's `schemas/`; agents read this file
and the schema, and code loads the generated module or reads the definition through one loader.
Nothing outside this skill restates a variable name, a denied tool, a composite id, a phase id or
title, a role set, a progress marker, a field of the step journal, a journal change line, a step
kind of the build and deploy pipelines or a finding kind.
This skill also documents the one public rule of the plugin the driver runs, the build's
tooling-path rule (below); its definition is code, not a schema.

| Contract | Definition | Generated module | Generator | Staleness check |
|---|---|---|---|---|
| Driver surface and environment | [schemas/driver-surface.schema.json](schemas/driver-surface.schema.json) | `scripts/driver_surface_types.py` | `scripts/generate_types.py` | `scripts/check_generated.py` |
| Composite names and phases | [schemas/composites.json](schemas/composites.json) under [schemas/composites.schema.json](schemas/composites.schema.json) | `scripts/composites_contract.py`, `scripts/shared-blocks/composite-phases.js` (plugin root) | `scripts/generate_composites.py` | `scripts/check_composites_contract.py` |
| Step journal (one file per bead: its steps, each with its status, its session, its inputs and its artifacts), and the journal change a workflow script reports on its log (`definitions/journalChange`) | [schemas/step-journal.schema.json](schemas/step-journal.schema.json) | `scripts/step_journal_contract.py` | `scripts/generate_step_journal_contract.py` | the same script with `--check` |
| Build and deploy steps (every step kind, what it records and reads, which steps its result adds, and the steps planned up front) | [schemas/pipeline-steps.json](schemas/pipeline-steps.json) under [schemas/pipeline-steps.schema.json](schemas/pipeline-steps.schema.json) | none: `orchestrator/core/pipeline_steps.py` reads and validates the file, and `scripts/shared-blocks.mjs` copies it into the `step-journal` shared block | none | `node scripts/shared-blocks.mjs --check` for the shared block |
| Findings (the kinds of problem a check records without stopping, and the `findings.jsonl` line the plugin and the driver both append) | `scripts/finding_contract.py` (hand-written; it imports only the standard library so the driver loads it by path) | none | none | `orchestrator/check_driver_contracts.py` compares every finding kind the driver writes with it |

The SDLC process (`sdlc.py`) and the item process it starts (`orchestrator/run.py`) share two
more contracts, read and written on both sides through the plugin's shared library
`lib/atw/contracts.py`:

| Contract | Definition | Written by | Read by |
|---|---|---|---|
| Item handback: the item process's one outcome (`advanced`, `again`, `failed`, `paused`) and the facts settling needs | [schemas/item-handback.schema.json](schemas/item-handback.schema.json) | the item process, `contracts.write_handback`, at its `--handback` path | the SDLC process's item runner, `contracts.parse_handback` |
| Item events: one JSON line per event on the item process's stdout (`log`, `step`, `cost`, `rate-limit`) | [schemas/item-event.schema.json](schemas/item-event.schema.json) | `lib/atw/log.py` (`log`), `contracts.emit_event` (the others) | the SDLC process's item runner, `contracts.parse_event` |

Every record either process logs has eight fields, `Execution Start | Lane | Item | Time | Level |
Phase | Step | Message`, set through `lib/atw/log.py` (`log_scope`, `start_loop_thread`,
`child_context`); every external command runs through `lib/atw/command.py` (`run_command`), which
logs a failed command's whole output.

An agent reads and changes a step journal only through the command `atw-step-journal` (plugin
`bin/`), whose behaviour is `orchestrator/core/step_journal.py`; the orchestrator and the driver
call the same module. A run of any pipeline begins at the first step of the bead's journal that is
not done, and nothing else decides where it begins.

A journal file and an Epic run record (`artifacts/<bead>/run.json`) each name the format they are
written in (`formatVersion`). A reader brings a file in an older format, or with none (format 0),
to the current one through the file's migration table (`step_journal.JOURNAL_MIGRATIONS`,
`manifest.RUN_MIGRATIONS`) before it validates it; a change to what either file holds adds the
next format and its migration there. The preflight command `atw-preflight --runs
<control repository>/.claude/workflow-runs` (plugin `bin/`, `orchestrator/preflight.py`) reads every step journal, journal change log and run record
with the current validators and the journal rules that need the plugin's code
(`step_journal.code_problems`), writes nothing, and exits 1 naming each file and defect; the
keeper runs it before it launches a supervisor.

## The build and deploy steps

A Task's journal lists the steps of the build pipeline and a Story's the steps of the deploy
pipeline. Each such step carries its kind (for example `build:green-check`) as its `script` text.
`pipeline-steps.json` defines every kind: its description and purpose, what runs it (the driver or
a workflow script), the parameters the step that adds it always hands it (`params`, which the
preflight requires) and those it hands only in some cases (`optionalParams`), the artifacts it
records and reads, the steps its result adds, the rule by
which it declines to add another correction, and what it waits for. `plan` lists the kinds planned
up front; `inner` lists the child steps a workflow script plans under a step it performs.
A Task's build ends with `build:pull-request` and `build:merge-wait`, which open the Task's own pull
request with `skillspoke-pr` and wait for its merge into `develop`
([pipelines-build.md](../../blueprint/design/pipelines-build.md), "The Task's pull request"); the
deploy plans no pull request step of its own.

- Python: `orchestrator/core/pipeline_steps.py` gives the up-front plan (`plans`), the plan of one
  step a result adds (`step_plan`) and `open_journal`, which opens a bead's journal for its pipeline.
- The build owns its steps (`CODE_PLANNED`; [pipelines-build.md](../../blueprint/design/pipelines-build.md),
  "Execution and resumption"). `plan_next` adds the next up-front kind from the current
  plan once no step is left to run (the kind after the furthest up-front kind the journal holds; an
  up-front step is an outermost step of a plan kind no step records planning), `coming` lists the
  up-front steps still to reach for the dashboard's count, and `retired_steps` names the steps not
  done whose kind the definition no longer has, which the build takes out and the preflight does
  not report. `journal_changes.create_child_journal` creates a Task's journal with the creating
  step alone, and a Story's with the deploy pipeline's up-front plan after it.
- Workflow scripts: the `step-journal` shared block (`scripts/shared-blocks/step-journal.js`) holds a
  copy of the journal, runs its steps from the next one with a table from step kind to function,
  and reports each change as a log line.

## Journal changes a workflow script reports

A workflow script cannot write a file. It reports each change to the journal as one log line:
`x-changePrefix` followed by a `journalChange` object (`run`, `n`, `op`, `step`, and `artifacts`,
`add` or `failure` by `op`). An object longer than `x-changeChunk` characters is written as
`x-changePartPrefix` lines, each `<n> <i>/<k> <text>`. The driver hands every log line of the
session to `orchestrator/core/journal_lines.py` (`ChangeReader.feed`), which applies each change
once, in the order of `n`: a change of another run or one already applied changes nothing, and a
change that skips a number is refused.

Change a contract by editing its schema or `composites.json`, then run its generator. Each check exits
1 when a generated file differs from what its source generates.

## The build's tooling-path rule

Which changed paths of a Task worktree a build checkpoint commits, and which tooling it leaves
uncommitted for delivery through tier 2 `main`, is stated once, by
`orchestrator.flows.build_workspace.classify_tooling_paths(tools, tree, paths=None)`, which returns
`ToolingPaths(product, preserved, refused)`. The checkpoint commits by it and stops on any refused
path. A caller outside the plugin (for example the driver's supervisor) runs the public command,
never the module's private functions:

```bash
python <plugin root>/orchestrator/tooling_paths.py <worktree> [<path>...]
```

With no path it classifies the worktree's changed paths from `git status`. It needs
`ATW_CONTROL_REPO` and prints one JSON object: `product` (the paths the checkpoint commits),
`preserved` (the tooling paths and transient test reports it leaves uncommitted) and `refused`
(each path whose ownership it refuses, as `<path>: <reason>`). It exits 0 with that object, 2 on a
usage error, and 1 when the rule cannot run, with the reason on standard error. A changed
configuration file it cannot read or decode is a rule that cannot run (exit 1), never a refused path.

## Driver surface and the ATW_* environment

The driver (`ops/sdlc-automation` under `$ATW_CONTROL_REPO`) hands every orchestrator and headless
session the environment `$defs.DriverEnvironment` lists. What an agent uses:

- `ATW_CONTROL_REPO` — the control repository. Always set.
- `ATW_ARCH_PATH` — the architecture root, set only when known. Use the run's `archPath` argument
  first and this variable second.
- `ATW_STOP_FILE` — the stop marker, optional. Its absence means no marker. Touching the file (mode
  0o600) requests a drain; testing whether it exists tells you a drain was requested. It only
  requests a stop: how a stop is classified is the handback contract's business.
- `ATW_EXECUTION_ID` — the driver execution id, always set for an orchestrator dispatch.
- `ATW_ORCH_IDLE` — the orchestrator idle limit in seconds, a positive finite number; default 3600.
- `ATW_DEPLOY_ENV` — the environment every infrastructure command of a build or a deploy targets
  (the build's CDK synth check and the cdk-nag checker included), and the AWS profile every `cdk` command
  names, set by the driver from its own configuration and defaulted nowhere. How a command passes it is in the
  `aws-cdk-development` skill ("Target environment").

The plugin orchestrator reads the driver module named in `x-driver` (storydeploy) from
`$ATW_CONTROL_REPO/<DRIVER_DIR_PARTS>`; the generated `StoryDeploy` protocol is its surface. The
session environment (`orchestrator/core/agent_process.py` `session_environment`), the reading of a
rate-limit info (`orchestrator/core/rate_limits.py`: `is_refusal`, `reset_of`, `exhausted_reset`) and
the termination grace (`TERMINATE_GRACE`) are the plugin's own. `StoryDeploy.build_parameter_wait` is the Story deploy's SSM check, which a Task's build runs
once its deterministic checks pass (`orchestrator/flows/build_checks.py`); the driver ends the hold it
leads to (`holdInputs.parameters`). `DENIED_TOOLS` is the exact,
ordered list of tools the driver denies every headless build and deploy Workflow session with
`--disallowedTools`; a markdown-defined agent session takes its tools from its front matter
instead. `TERMINATE_GRACE` is the seconds a terminated child gets
before it is killed.

`$defs.RateLimitEvent` is the Claude CLI stream-json `rate_limit_event`. One function decides
whether an event is the account wall: `account_blocked(info)` in `driver_surface_types.py`. It is the
wall when `errorCode` is `CREDITS_REQUIRED_ERROR`, or when `status` is `rejected` and purchased usage
credits do not serve the request (`overageStatus` is not one of `OVERAGE_SERVING_STATUSES` and
`isUsingOverage` is not true). A rejected plan window that usage credits serve is not a wall, and the
session goes on. Every reader of a rate-limit event, the plugin's and the driver's, calls it. The account windows are `ACCOUNT_WINDOWS`; any other window is model-specific; a window is
exhausted at `EXHAUSTED_UTILIZATION`.

The account-wall probe is the one way the driver asks whether the account serves while a quota
hold stands. `WALL_PROBE_COMMAND` is its command, relative to the plugin root (`/` between parts):
the driver runs it with its own Python interpreter and `--stream <file>`. It runs one tool-less
`haiku` prompt (at most `WALL_PROBE_TIMEOUT` seconds), saves the prompt's output to that file and
prints one `$defs.WallProbeResult` as JSON: `status` is `allowed` (the latest rate-limit event is
not the account wall by `account_blocked`, or a successful result with no rate-limit event),
`rejected` (the latest rate-limit event is the account wall, with its `rateLimitInfo`, `resetsAt` and `rateLimitType`) or
`unavailable` (the CLI could not run, ran out of time, or printed neither), and `detail` says what
the probe saw. The orchestrator's own probe of a session ended from outside
(`SessionProcesses.account_wall`) runs the same prompt.

This contract carries no handback classification: `orchestrator/core/handback_contract.py` defines
it.

## Composite names and phases

`composites.json` is the one list of composite ids. Each active composite names its runner
(`orchestrator`, `workflow`, `driver` or `probe`), its phases in run order with the title its
workflow shows, its role sets and, for a composite that opens a run budget, its opening kind.
Retired ids remain only to attribute historical cost. A known composite that declares no phases shows
`fallbackPhases`; an unknown id is an error.

A phase with `"event": true` is one the orchestrator emits as a `phase` event. A headless session
must not print a line that begins with `wire.phaseSentinel`; the driver writes those lines.

Workflow scripts carry `scripts/shared-blocks/composite-phases.js` as a shared block and read
`COMPOSITE_CONTRACT`, `compositePhases(id)` and `compositePhaseTitle(id, phase)` from it.

## Loading from code

- Plugin Python imports `driver_surface_types`, `composites_contract` and `finding_contract` from this
  skill's `scripts/` directory.
- The driver loads them through `pluginversion.plugin_file("skills", "pipeline-contracts",
  "scripts", <module>)`, in `driversurface.contract()`, `compositecontract.contract()` /
  `compositecontract.wire()` and `findingrecord.contract()`.
- `driver_surface_types.load_schema()` returns the driver-surface schema document.
