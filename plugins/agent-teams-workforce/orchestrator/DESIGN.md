# DESIGN: the Python orchestrator for the Epic pipeline

Failure handling: bounded transient retries and quota pauses remain. No check stops an item: after its bounded correction attempts the item continues and the problem is recorded as a finding (`core/findings.py`); only a Task's failing tests fail it. An item failure is recorded, and the driver backs the item off and dispatches it again, resuming at the failed step with every earlier output kept; other eligible items continue. Setup, code, schema, and runtime type defects preserve the original diagnostic and cost only their item; the plugin never requests the run-wide stop (`ATW_STOP_FILE`), and the driver stops a lane only for a known lane-wide cause (the flow fails to load, a handback states the cause `lane-wide`, `bd` cannot be executed, git or GitHub authentication fails, a required tool is missing). Named within-step corrective passes remain bounded content work; failed runs do not dispatch repair or diagnosis agents.

This document describes how the Epic (elaboration) pipeline runs as a Python orchestrator: where
the code lives, how a step is declared and run, where a run begins, how agent sessions are started
and costed, how failures get a structured cause, what runs in parallel, how owner questions travel,
what the driver does for the elaboration lane, and how the matrix is stored and fed. The documents
under `specs/epic/` describe each part of the flow step by step.

Names used throughout:

- `<plugin>` = the `agent-teams-workforce` plugin (`$ATW_PLUGIN_ROOT`)
- `<orch>` = `<plugin>/orchestrator`
- `<control>` = `$ATW_CONTROL_REPO`, the control repository
- `<driver>` = `<control>/ops/sdlc-automation`
- `<work>` = `<control>/.claude/workflow-runs/artifacts/<epic-id>/` (the Epic's work directory;
  `core/io.py` `work_directory`)
- `<arch>` = `$ATW_ARCH_PATH`
- `<config>` = `$CLAUDE_CONFIG_DIR` of the pipeline
- `<installPath>` = the installed plugin the pipeline runs, from `pluginversion.running_dir()`

## 0. Evidence used

Facts about Claude Code were taken from tools on 2026-10-09, not from memory:

- `claude --version`: `2.1.296 (Claude Code)`.
- `claude --help` (same version). The flags this design relies on: `-p`, `--output-format
  stream-json`, `--verbose`, `--agent <agent>`, `--agents <json-or-file>` ("with --print the path
  to a file that holds one"), `--model` (aliases include `fable`, `opus`, `sonnet`),
  `--session-id <uuid>`, `-r/--resume`, `--setting-sources`, `--settings <file-or-json>`,
  `--plugin-dir`, `--strict-mcp-config`, `--permission-mode`, `--add-dir`. `--bare` makes
  Anthropic auth "strictly ANTHROPIC_API_KEY or apiKeyHelper (OAuth and keychain are never read)".
- Context7 `/websites/code_claude`:
  - `code.claude.com/docs/en/sub-agents`: `--agent` "applies a subagent's tool restrictions,
    model, and system prompt to the main session thread. Custom subagent system prompts replace
    the default Claude Code prompt, while CLAUDE.md files and project memory still load"; a
    plugin agent is named `plugin:agent`. The verifier's query of the same page adds: the
    `--agents` file form needs v2.1.281 or later, and a definition accepts `description`, `tools`,
    `disallowedTools`, `model`, `permissionMode`, `mcpServers`, `hooks`, `maxTurns`, `skills`,
    `effort`, `omitClaudeMd` and `isolation`.
  - `code.claude.com/docs/en/plugins/components`: in a plugin agent's frontmatter `permissionMode`,
    `hooks`, `mcpServers` and `initialPrompt` are ignored; `isolation` accepts only `worktree`.
  - Taken 2026-10-27: `code.claude.com/docs/en/settings-reference`: `skillOverrides` hides a
    skill from the model's listing but "Overrides don't apply to plugin skills"; `disableBundledSkills`
    `true` removes the skills and workflows bundled with Claude Code, and leaves plugin skills
    unaffected. `code.claude.com/docs/en/cli-reference`: `--strict-mcp-config` "Only use MCP
    servers from --mcp-config, ignoring all other MCP configurations".
  - `code.claude.com/docs/en/agent-sdk/python`: the result message has `subtype` (`success`,
    `error_during_execution`, `error_max_turns`, `error_max_budget_usd`,
    `error_max_structured_output_retries`), `is_error`, `api_error_status` (HTTP status of the
    terminating API error), `terminal_reason` (`completed`, `max_turns`, `api_error`,
    `aborted_streaming`, `aborted_tools`), `session_id`; `ClaudeAgentOptions.env` is "passed to the
    CLI subprocess", that is, the SDK runs the same CLI.
- `python3 -c "import claude_agent_sdk"` fails: the SDK is not installed. `python3` is 3.14.8 with
  `jsonschema` 4.26 and `yaml` installed.
- The driver code read for this design: `dispatch.py`, `headless.py`, `headlessenv.py`,
  `ledger.py`, `failurecause.py`, `breaker.py`, `runcost.py`, `pluginversion.py`, `mcpconfig.py`,
  `fablerecovery.py`, `fablewall.py`, `handbackio.py`, `artifactio.py`, `workitems.py`,
  `beadsio.py`; in the plugin `scripts/portfolio/beadgraph.py`, `beadwrite.py`, `archstate.py`, and
  `skills/polyrepo-repo/scripts/polyrepo.py`; `<control>/ops/lib/central-beads-lock.sh`;
  `<config>/settings.json`; `<control>/.claude/settings.json`.
- Read-only checks run for this design:
  - `bd show ssbd-zzzzzz-nonexistent --json`: exit 1; the JSON error object carries only `error`,
    `hint`, `schema_version`, no error code.
  - `bd show ssbd-mb689 ssbd-hdqid ssbd-guuuz --json`: all three carry the elaboration state
    `bead_metadata.ELABORATION_IN_PROGRESS` (beads-contract schema).
  - `ls $SKILLSPOKE_APPS`: the application repositories fall in the app spaces
    `personal-agent`, `shared`, `marketing` and `employer`.

## 1. Where it lives (S02 item 1)

**Decision.** The orchestrator is a Python package in the plugin, `<orch>/`, with `run.py` as its
entry point. `supervisor.py` stays the driver: it selects work and starts the orchestrator as a
child process per dispatch, with the command line `ops/sdlc-automation/dispatchargs.command` builds
(the one place that defines the `run.py` options and the scratch file names).

`<python>` is the driver's own interpreter (`sys.executable`), so the orchestrator imports the same
installed `jsonschema` and `yaml` the portfolio scripts use; no `uv`, no new dependency.

Layout:

| Path | Holds |
|---|---|
| `<orch>/run.py` | argument parsing, the flow registry, handback writing, signal handling, the top-level handler of section 6.7 |
| `<orch>/core/` | the step journal (`step_journal.py`) and its runner (`journal_run.py`, `journal_steps.py`, `journal_changes.py`), the registry of step code (`journal_registry.py`), the session runner and launcher (`agents.py`, `agent_context.py`, `agent_process.py`, `frontmatter.py`), the tools layer for `bd`, git, `gh`, `polyrepo.py` and `cdk` (`tools.py`, `tool_locks.py`), the section 2 guard (`constraints.py`), the event writer (`events.py`), the handback contract and classification (`handback_contract.py`, `handback.py`), the run record (`manifest.py`) and the driver modules the plugin loads (`driver_contracts.py`) |
| `<orch>/flows/` | the steps of the Epic's journal: `prd_to_spec.py` (the dispatch and the open-run step), `architecture.py`, `architecture_check.py`, `architecture_ruling.py`, `architecture_promotion.py`, `architecture_earlier.py`, `architecture_files.py`, `trd_steps.py`, `trd_authoring.py`, `repo_scoping.py`, `repo_placement.py`, `spec_authoring.py`, `spec_authoring_ui.py`, `spec_review.py`, `task_decomposition.py`, `task_edges.py`, `elaboration_steps.py`, `elaboration_files.py`, `elaboration_support.py`, `elaboration_result.py` |
| `<orch>/port_journal.py` | builds the step journal of a bead that has saved run data and no journal; the driver's `journalport.py` calls it |
| `<orch>/specs/`, `<orch>/measurements/`, `<orch>/DESIGN.md` | documents |

There is no brief template folder: a brief is built in code from facts only (section 2.3).

**Verification.** The agent that changes pipeline tooling sanity-checks its own change once before
committing: it imports the module and calls the changed function or entry point once with a
realistic input, as a throwaway probe scoped to what changed, plus lint and strict type checking on
the changed files and the generators' `--check` when a schema or shared block changed. No test or
check suite exists for the pipeline tooling and none is written; a sanity check is not kept,
committed, wired into a hook or run again by a later step. The owner's pipeline run is the test.

The elaboration lane dispatches two flows. `prd-to-spec` elaborates an Epic: its work is the steps
of the Epic's journal (section 2.1), not separate flows. `elaboration-correction` runs the correction
records a done Epic owns, each from a journal of its own with its own step registry, and never
reads or writes the Epic's state or journal (`blueprint/design/pipelines-elaboration.md` section
9). The only entry into either is the driver (CONTEXT 7.18).

**Reasons and evidence.**
- The flows call the plugin's agent definitions, skills and `scripts/portfolio/` modules, and must
  run against the same version of them. The driver resolves the installed version
  (`pluginversion.running_dir()` reads `installed_plugins.json` `installPath`), so a dispatch that
  runs `<installPath>/orchestrator/run.py` gets matching code and agents.
- A child process per dispatch keeps a crash out of the supervisor, picks up a newly installed
  version on the next dispatch, and lets the driver stop it by process group.
- The Agent SDK is not used (section 5.1), so the package needs nothing beyond the interpreter the
  driver runs.

## 2. Step model (S02 item 2)

### 2.1 The step journal and its two kinds of step

One elaboration dispatch is a loop over the step journal of the Epic
(`<control>/.claude/workflow-runs/step-journals/<epic-id>.step-journal.json`,
`core/step_journal.py`, schema `skills/pipeline-contracts/schemas/step-journal.schema.json`). The
dispatch creates the journal when its file does not exist, with every outermost step planned, then
asks the journal for the next step, runs it, and repeats until no step is left or one fails
(`core/journal_run.py`). There is no other cursor: a restart is the same loop on the same file, so
it begins at the first step without child steps that is not done.

The outermost steps of an Epic's journal are Open the run, Architecture, TRD, Specs and Stories,
Tasks, Task edges, Score the Tasks, Apply the done rule and Mark the Epic elaborated
(`flows/prd_to_spec.py` `outermost_steps`). A step with child steps is never run itself. Steps
found at run time are added by the step that finds them: the open-run step plans the architect's
Analyze step and the check after it, each architect step plans the specialists, the next Decide or
the document writes after it, the check plans the promotion, the span step plans
one container per repository with its first step, that first step plans the repository's spec
steps, and the Story bead write plans the repository's container under Tasks.

A step without child steps is one of two kinds, and the registry (`core/journal_registry.py`) finds
its code:

- **Script step.** The step's `script` text is the key of a handler (`@script_step("<key>")`). The
  keys are defined in `flows/architecture_files.py`, `flows/repo_scoping.py` and
  `flows/elaboration_files.py`: `prd_to_spec.open_run`, `architecture.earlier_work`,
  `atw-matrix check; atw-matrix review-scope`, `atw-matrix sync-documents`, `trd.seed`, `trd.confirm`,
  `atw-matrix epic --closure`, `spec_authoring.context`, `spec_authoring.not_applicable`,
  `cdsbundles.list_bundles`, `spec_authoring.normalize_ui`, `specui.spec_ui_append`,
  `spec_review.settle`, `spec_authoring.story_document`,
  `beadwrite.write_story`, `task_decomposition.context`, `beadwrite.plan_story_tasks`,
  `beadwrite.write_story_tasks`, `beadwrite.write_task`, `beadwrite.retire_superseded_tasks`, `beadwrite.write_story_task_edges`, `task_decomposition.record`,
  `beadwrite.closure_task_edges`, `task_edges.listing`, `beadwrite.write_all_task_edges`,
  `elaboration.score`, `elaboration.done_rule`, `elaboration.finish`. A
  handler returns a `Completion` or raises `StepError(stage, cause, evidence)` (section 6).
- **Agent step.** The step's `agent` name is the key of a launch builder (`@agent_step(...)`). A
  builder of the architecture team is registered for every agent whose definition states its role;
  the builders of the spec, Task and Task edge agents are registered by agent name. The builder returns an
  `AgentLaunch`: the output path, the validator of the output, the one-line outcome, the readable
  directories, the labelled files of the brief, and an `accept` function that says what the step
  records when the output is accepted.

Both receive a `StepRun` (`core/journal_steps.py`): the step, the journal, the run context, the
tools, and the step's inputs resolved from the journal, which are the artifacts, by name, of the
steps its `inputs` name and of the steps below them. A handler never looks for an earlier output by
a file name, a glob or a derived path. Parameters of a step planned at run time are a value
artifact named `for <step id>` on the step that planned it.

The runner marks a step running before its code or its session starts, with the agent session id
for an agent step. When the output is accepted, one journal change records the step's artifacts,
adds every step the result plans and marks the step done (`core/journal_changes.py`
`apply_completion`). A step that raises is marked failed with a structured cause and the dispatch
ends; the next dispatch starts at that step. A stop request leaves the step running.

No Epic agent starts another agent. An agent that plans steps for the script
(`architecture-team-lead`) adds child steps and a last child step "Finish" under its own step with
`atw-step-journal`, by the protocol in `helper-steps.schema.json` that the `subagent-contract`
skill applies. After such a session the runner reads the journal again: a step whose child steps
are all done and end with a "Finish" the agent closed in its own session is completed through that
"Finish" (the accept of its launch, its result recorded on the agent's step); one whose child steps
end with no done "Finish" gets a planned "Finish"; a child left not done is the next step. A helper
is launched as its own session from the request file its step holds; "Finish" is launched as the
same agent, continuing its session. The solutions architect plans nothing itself: each of its
steps writes a file, and the step that accepts it plans what follows among its siblings
(section 11.1).

A step that already holds a session id, a "Finish" step, and a later step of an agent that holds a
session earlier in the journal continue that session (`claude --resume`); when the conversation is
gone a new session starts. A session is continued only when it was made under the agent definition
and contracts of now: each new session records its agent, the contract schema its output is
validated against and their fingerprint (`agents.agent_fingerprint`: the definition file and each
schema with the schema files it references, by path and content) in
`<work>/sessions/<session id>.json`, written once its process runs with a live pid, so a launch
that fails leaves no record to continue. A session whose fingerprint differs now, or one with no
record, starts anew; a plugin release that changes neither file keeps it.

No agent work runs twice on the same inputs. When an agent step's output is accepted, the runner
records beside it, as `<output>.inputs.json`, the fingerprint of what the session was given and
read (`core/input_fingerprint.py`): the request and outcome, the step's input artifacts as the journal
records them, and the content of every file and directory they name, of the launch's files and of
the directories the session may read (a directory in a git work tree by its tree at `HEAD` and its
uncommitted changes); the journal file itself is left out. The agent definition, the output
contract and the plugin version are not inputs, so an accepted output is reused under any plugin
version. A record written while the fingerprint still held the agent fingerprint is matched on the
same inputs with each agent fingerprint a session mark of that agent and contract records
(`AgentRunner.recorded_fingerprints`). Before a new session of an agent step
starts, for whatever reason the step is planned again (set back by a stale input,
an ownership change, a retired plan, a re-run Epic, a failed step that was not a failure of this
step's work, a supervisor restart or relaunch), the runner computes the fingerprint again; when it
equals the recorded one, the output is the file recorded and it passes its check, the step is
recorded from that output and no agent starts. A step re-runs only when an input changed, it
failed in its own work, or it plans child steps.

An architecture context file the open-run step wrote to an earlier contract is written again in
place to the current one by the step that reads it (`architecture_files.read_context`), and no
step is set back to planned. A step that reads another file an earlier step wrote, and finds that
it does not satisfy the contract the step reads it by (a request the step that planned a helper wrote),
is not failed (`StaleInputError`, which names the file, its errors file and its check): once the
steps running with it end, the agent that wrote the file corrects it in place to the current
contract (`JournalRunner._correct_stale`: its session resumed when it is current, otherwise a new
session of the same agent working on the existing file), and nothing is set back; the step that
read it runs again. Only when that correction fails is a writer that planned no steps set back
alone, to run again on its existing output (`step_journal.replan_step`); a writer that planned
steps is never set back, and the reading step fails as an item failure that the driver backs off
and dispatches again. A missing architecture pack is assembled in place for the step that reads it
(`architecture_pack.pack_file`). The architecture check holds the architect's filled element
checklist (`elementValues`, `scripts/portfolio/matrixchecklist.py`, from
`skills/effective-architecture/element-checklist.json` and the criteria A15 to A20) to the values
each element the Epic adds or changes must state, and sends each one with no entry, an empty entry
or no home back to the architect through the mechanical correction, and each filled one whose home
heading does not exist or does not state it to one `architecture-maintainer` step in the same
round, while corrections remain. The architect runs those checks itself before it finishes
(`atw-architecture-check`). A journal whose architecture was promoted before
any check listed the checklist is never held to it (`architecture_check.checklist_applies`). A spec
includes every fact the architecture and design state and leaves out what they do not, writing
nothing about it. When the same writer of a
stale file is named twice in one dispatch, the step fails; when that writer is a script step, its code wrote the file to a
contract other than its readers', and the failure is `PipelineDefectError`. A change of the Epic
that owns an entry, or of the elements the Stories build (`OwnershipChangedError`,
`ScopeChangedError`), names no file: the span step alone runs again (`step_journal.reset_step`),
keeping the repository containers it planned, and sets back only the first step of each container
whose placed items changed, up to `OWNERSHIP_REPLANS` times in a dispatch, after which the step
records an `ownership-race` finding and continues with the ownership as it stands. A file a step reads
that is missing, is not JSON or is refused by its contract is the item's failure; a contract whose
schema cannot be loaded or applied is a `PipelineDefectError` (`architecture_files.checked_file`).
The solutions architect's result and a document maintainer's result are read the same way as a
helper's request (`architecture_files.checked_output`): refused when the writer's step is done (its
output passed its check when it was accepted, so the contract changed since), or under a writer
session of another fingerprint, they are stale and the writer runs again; refused under a current
one of a writer that is not done, the item fails. A helper's request is stale only when the session of the step
above it was made under another agent definition or contracts (or that step holds none); a request
that session wrote wrongly under the current ones (`MalformedRequestError`) is corrected in place
by continuing that session with the errors, and the helper runs again, with nothing set back to
planned; the same request malformed twice in one dispatch fails the helper's step. The solutions architect writes its result as the work goes, and every
step of it keeps a result already at the result path, so a new session continues from the partial
result and the design work done before the stop is not done again. Any other agent step that
starts a new session while its output is already on disk is handed that output as its earlier
output and asked to correct or complete it in place; when that correction fails, its failure
stands and the step's next session is handed it as the previous failure, and no session rewrites
the output from nothing (`JournalRunner._launch`). A planned step whose script key or
agent was retired is removed and the step that planned it keeps its state
(`journal_run.drop_retired`). A plugin version change or a change to the step plan never creates
a new journal for a bead that has one and never sets a done step back.

When a spec step creates a Story bead and a Task step creates Task beads, the same step creates
that bead's journal in the same directory (pipeline `deploy` for a Story, `build` for a Task), with
the creating step as its first, done step and the files the bead's later steps are handed as its
artifacts. A Story's journal holds the deploy pipeline's up-front steps after it. A Task's journal
holds no build step: the build owns its steps (`pipelines-build.md`, "Execution and resumption"),
so elaboration plans none of them.

The dispatch result (the handback, section 4.4) is assembled from the journal's artifacts
(`flows/elaboration_result.py`), so it is the same whichever dispatch ran a step.

### 2.2 How `scripts/portfolio/` and the other tools are called

**Decision.** In-process import for every `scripts/portfolio/` module the flow uses (`matrixstore`,
`matrixsync`, `matrixreview`, `matrixquery`, `beadgraph`, `beadwrite`,
`hierarchy`, `elaboration`, `cdsbundles`, `specui`, `archstate`).
Subprocess, argv list, no shell, with a timeout, for executables: `bd` (through
`beadgraph.run_bd`), `git`, `gh`, `uv run <plugin>/skills/polyrepo-repo/scripts/polyrepo.py <cmd>
--json`, `cdk` (`core/tools.py` `Tools.command`, `git`, `polyrepo`, `cdk`).

**Reasons.**
- `depscore.py` is the command line over these modules for the workflows and the owner; calling it
  as a subprocess returns only an exit status and printed JSON.
- The modules raise typed exceptions, and `beadgraph.GraphError` carries a `cause` field set from
  structured facts (section 6.2). An in-process call keeps the exception and its cause.
- The orchestrator runs from the same plugin version as the modules (section 1). The driver modules
  it loads from the control repository are the ones `core/driver_contracts.py` names.

**What an in-process call handles.**
- A step calls a module function through `Tools.portfolio` (one call that may write),
  `Tools.portfolio_read` (one read-only call: a tracker or matrix read) or `Tools.operation` (a
  whole operation that re-reads its inputs before it writes). An exception that is not a `StepError`
  becomes `StepError(<stage>, <cause>, <path of an evidence file holding the traceback>)`; the
  cause is the `GraphError`'s own, and `other` for every other exception (section 6.1).
- `Tools.portfolio` calls run one at a time under the process's portfolio lock (`_PORTFOLIO_LOCK`);
  `Tools.portfolio_read` calls take no lock, so a read never waits for another thread's write.
  Both send stdout to stderr for the call through one counted diversion (`_StdoutDiversion`: the
  first call to enter diverts it, the last to leave restores it), so nothing a module prints can
  enter the event channel (section 4.1).
- `run.py`'s top-level handler catches `BaseException` (section 6.7), so `SystemExit` or
  `KeyboardInterrupt` raised in a worker thread and re-raised by `future.result()` still produces a
  handback.
- Every subprocess the tools layer starts has a timeout.

The scoring step calls `elaboration.score_epic_tasks` and the marking step `elaboration.mark_elaborated`
(section 11.6).

### 2.3 Briefs carry facts only

A brief is built in code (`core/agent_context.py` `brief`), never from a prose template, and holds
exactly:

1. the bead id;
2. the input file paths (absolute), each with a label: either the name of the journal artifact
   that holds the file, or the label the agent's definition names (for example `prd`, `criteria`,
   `context`, `findings`, `step journal`);
3. the output file path (absolute);
4. a one-line expected outcome;
5. for a journal step, `request` (what is asked: the builder's text, or the step's description)
   and `step` (the journal step id).

It carries no instructions, no rules, no procedures, no schemas and no file content. Everything
else an agent needs is in its definition (`<plugin>/agents/<name>.md`) and in the skills its
front matter names, which Claude Code loads when the session starts as that agent, or the skills
it loads itself with the Skill tool (section 5.1). The
validation errors of a corrective retry are written by Python to a file and listed as one more
input.

### 2.4 One set of criteria for the architecture team

`<plugin>/skills/effective-architecture/review-criteria.json` holds every criterion as data: its id,
its level (architecture, technical requirement or implementation), its home document and its text;
and, for each level, the agents responsible for it and the agent that reviews and approves it.
`review-standard.md` beside it is written from that file by
`skills/artifact-handoff/scripts/review_criteria.py`.

`aws-solutions-architect` develops the architecture and the TRD to exactly these criteria, answers
each architecture and technical-requirement criterion in its result, and reviews and approves its
own architecture against them; nothing else reviews it. Criterion P10 requires that no decision is
made by instinct: every AWS resource the design defines is reviewed with the AWS tools, the design
has a Well-Architected review, and every decision between two or more options states the options
and the reason. The architect records all of it in the Epic's review log, whose contract is the
`log-architecture-review` skill (`schemas/review-log.schema.json`, written and checked by
`scripts/review_log.py`). A criterion is satisfied by the document that is its home. No brief
carries any part of the criteria: agents read them in `effective-architecture/review-standard.md`.

### 2.5 Where the contracts and schemas live

Every file an agent produces or consumes has one JSON Schema in
`<plugin>/skills/artifact-handoff/schemas/`. Python validates each result against the same file and
reads it through a module generated from it: `scripts/architecture_work_contract.py` (from
`architecture-result.schema.json`, which defines every shape of the architecture team's files
once; each file has a wrapper schema that refers to its definition), `scripts/matrix_contract.py`
(from `matrix.schema.json`), and the other
generated contracts the `artifact-handoff` skill lists. An agent of the architecture team finds
the schemas through the `effective-architecture` skill; the spec and Task agents through
`artifact-handoff`. A contract only code produces and consumes is one typed Python module, named in
the register. No schema text is placed in a prompt.

## 3. Where a run begins, and what the phases still record

### 3.1 The journal decides

Nothing but the step journal decides whether a step runs: no file hash, timestamp, changed
document or freshness check. A step's output is recorded as an artifact of the step right after it
is written (a file by path, or a value such as a count of findings); later steps are handed
those artifacts from the journal. A missing file is found only when a step reads it, and is then
that step's failure. An earlier start is made by invalidating a step (`atw-step-journal
invalidate`), which resets it and every step after it; only the owner asks for it.

Files stay flat under `<work>`, with the architecture part's files under `<work>/architecture/`
(`specs/epic/INDEX.md` lists them). Run facts that are not about one file (session ids, model,
effort, timings, the cause of a failed step) go in the run record `<work>/run.json` (section 4.4).

### 3.2 The spec, Task and Task edge steps

Every step of spec authoring, the spec review, Task decomposition, the Task edges and the finish is
its own journal step, planned by the step that discovers it: the span step plans one container per
repository, each repository's first step plans that repository's steps, a review plans the
correction its result calls for, a plan plans one step per Task bead write. `specs/epic/` lists
them. The journal is the one record of what is done; a step keeps none of its own. A step that
writes a bead finds the bead by its elaboration key,
so running it again after an invalidation updates that bead and creates no second one.

### 3.3 What the orchestrator names itself

The orchestrator names the Epic's work directory (`core/io.py` `work_directory`) and the directory
that holds step journals (`core/step_journal.py` `journals_directory`). It loads no artifact code
from the driver.

## 4. Ledger, dashboard and cost (S02 item 4)

### 4.1 Events on stdout

**Decision.** The orchestrator writes one JSON object per line on stdout and nothing else there
(diagnostics go to stderr, and imported code runs with stdout redirected to stderr, section 2.2).
The driver captures stdout to the run's `.out` file and routes each event to its own callbacks
(`<driver>/orchestrated.py` `Events.feed`), which write the ledger's phase and verdict events.

The event names, their fields, the session states and the note kinds are defined in one place,
`orchestrator/core/handback_contract.py` (`EventName`, `OrchestratorEvent` and its member
TypedDicts, `validate_event`, and the event builders). `core/events.py` `EventWriter` validates
each event before it writes the line. The driver loads the contract through
`ops/sdlc-automation/handbackcontract.py`, validates every line with `validate_event`, and branches
on the `Wire` event values. How the driver routes each event:

- a phase event is announced with the composite contract's progress prefix before the phase;
- a verdict event goes to the verdict callback with its fields;
- a session event is announced as `agent <agent> <state>`; when a session starts and its process
  group is verified, the driver registers the group with `childproc`, `spendguard` and
  `sessionregistry`, and forgets it when the session ends;
- a heartbeat is announced nowhere; it counts as progress for the dispatch's idle timeout
  (section 9);
- a note is announced as `note <kind>`;
- a fable-wall event is recorded with `fablewall.record`;
- a step event is kept in the run's `.out` file and announced nowhere.

Each step the journal runner runs ends with a step event (`handback_contract.StepEvent`): the
step's id, description, outermost container, script key or agent, journal file, status after the run, wall
time in seconds and time budget, its tokens and its token budget. The tokens
(`handback_contract.StepTokens`, measured by `core/step_tokens.py`) are what the step's sessions
used while the step ran: the session the step holds and each writer's session continued to
correct a request for it, each with its helpers, read from their Claude Code transcripts, each
API request counted once and only when made between the step's start and end, so a session
continued in a later step or dispatch is counted in each only for its own turns. They are the
step's usage (input, cache writes, cache reads, output, their total and the number of requests)
and one part per transcript (the session, its agent, whether it is a helper); a step that ran no
session has none. Each transcript is read incrementally from where the last measurement stopped;
a replaced or shortened file is read again from its start, and a request whose usage lacks a
component is reported as unknown usage. The event's `io` (`handback_contract.StepIO`) counts,
with no content, what the step read and wrote: step journal reads, full checks, writes and their
bytes, the files its session was handed and their size, the transcript bytes read, the file reads
its sessions requested and the requests with unknown usage. The driver sums the events of a run's `.out` file per Epic, agent and step
(`<driver>/stepcost.py`). The budgets are data, in one table,
`orchestrator/step-budgets.json` (read by `core/step_budgets.py`): a script step's time budget by
its script key, an agent step's time and token budgets by its agent, and one pair for any other
agent; a script step runs no session and has no token budget. A step over a budget also emits a
`warning` note naming its time or tokens and the budget, so every run measures itself against the
budgets; a step over budget is never failed.

A session's runner writes a heartbeat every `ATW_HEARTBEAT` seconds (default 300) while the session
has written a stream line since its last heartbeat (`core/agent_process.py`). Session and note
texts carry no progress prefix, so `outcomes._phase_name` records them and counts only phases.

### 4.2 Phase names

The phases of `prd-to-spec` that the orchestrator emits as phase events are, in run order:
`architecture`, `trd-authoring`, `repo-scoping`, `spec-authoring`, `task-decomposition`,
`task-edges`, `finish`. They are defined once as `handback_contract.PrdToSpecPhase`; the composite's
display list is `skills/pipeline-contracts/schemas/composites.json`. The open-run step enters
`architecture`, and the steps of the Architecture container run under it; `trd.confirm` enters
`trd-authoring`; the span step enters `repo-scoping`; each spec step, Task step and the Task edge
step enters its own phase, with the repository where it has one; the scoring, done rule and
marking steps enter `finish`. The handback's `artifacts.phases` holds `trd` and one `spec:<slug>`
per repository, each read from the journal.

### 4.3 Verdict events

No step of the elaboration emits a verdict event. What the check step found, what the lead routed and
what the decider ruled are artifacts of their journal steps.

### 4.4 Handback and run record (QUESTIONS 22)

**Decision.** The handback is a file. `run.py` writes it atomically before it exits. Its keys, value
types and value vocabularies (failure classification, failure cause, stop stages, phase statuses,
refusal codes) are defined in one place, `orchestrator/core/handback_contract.py`
(`HandbackDocument`, `validate`, `Wire`); the driver loads it through
`ops/sdlc-automation/handbackcontract.py`.

The flow's report is projected to the wire contract by `handback_contract.wire_result`; a report
that fails validation is saved beside the handback as `.invalid.json` and replaced by the
contract's `rejected` document.

`detailPath` is the run record `<work>/run.json`, whose shape is `orchestrator/core/manifest.py`
`RunManifest`; each of its sessions is a `handback_contract.Session`. The record names its
format (`formatVersion`); a record in an older format, or with none (format 0), is brought to the
current one on read by the migration table `manifest.RUN_MIGRATIONS` and written back in the
current shape; any key the current contract does not define fails the read. It also carries the flow's
report and the note and verdict events of the dispatch. For a failure that escapes the flow
(section 6.7) `detailPath` is the traceback file beside the handback.

`run.py` exits 0 whenever it wrote a handback, whatever `ok` says; a process that ended without
one is a failed dispatch at the driver's stage `no-handback`, built from the child's last
exception line (`orchestrated.failed_handback`). Once the dispatch-arguments contract is loaded, a
command line the full parse refuses still writes a handback, classification `setup`, to the
handback path the command line names (`run._handback_options`); only an unloadable contract or a
command line that names no handback path leaves none.

The driver sets the failure origin from the handback's structured failure
(`<driver>/pluginhandback.py`): a cause of `api` or `quota`, and the classification `interrupted`,
are `environment`; every other failure is `work`.

The dispatch arguments the orchestrator reads, the scratch file names and the `run.py` command line
are defined in one place, `ops/sdlc-automation/dispatchargs.py` (`DispatchArguments`,
`build_arguments`, `parse_arguments`, `command`); the plugin reads them through
`orchestrator/core/driver_contracts.py`.

### 4.5 Cost attribution and the run unit (QUESTIONS 21)

**Decision.** The run unit is one dispatch: one cost record per orchestrator run, at
`costsidecar.sidecar_for(<run log>)`, summing every agent session that run started. Each agent
session is its own top-level Claude Code session, so the record lists them:

- The journal runner chooses each session's id (`--session-id <uuid>`, section 5.2) and records it
  on the journal step; the session runner records it in `run.json` and the handback's `sessions[]`.
  A resumed session (sections 2.1, 5.5, 6.3) keeps its id.
- The driver measures the sessions the handback names together (`runcost.measure_sessions`), each
  from its transcript, and builds the per-phase and per-role totals from the session rows. The
  record's shape and its deduplication key are defined in one place,
  `ops/sdlc-automation/costsidecar.py` (`CostSidecar`, `record_key`).

**What proves a run is running (CONTEXT 7.12).** The Epic shows "running" only while the driver's
lease is live and the orchestrator's process is verified, as for any dispatch
(`sessionregistry`, `childproc`). An agent step shows "running" only between its `session started`
and `session ended` events and only while its `pid` is alive (`os.kill(pid, 0)`, with the `pgid`
from the event matching `os.getpgid(pid)`). The phase shown is the last `phase` event the run wrote;
no phase is inferred. No counter is shown that the records cannot compute.

## 5. Agent runner (S02 item 5)

### 5.1 The headless CLI, with the agent started by name

**Decision.** Each agent step runs the Claude Code CLI as a subprocess (`claude -p`), not the Agent
SDK. Reasons: the driver already starts, supervises, kills and costs `claude` processes
(`headless.py`, `childproc.py`, `runcost.py`) under `CLAUDE_CONFIG_DIR=<config>`; the SDK is not
installed (section 0) and its own documentation says it passes its options to "the CLI subprocess",
so it would add a dependency and run the same binary.

An agent is defined in one place, its own definition file. The launcher (`core/agent_context.py`)
starts the session as that agent by name; Claude Code loads the agent, and the prompt is only the
brief (section 2.3):

1. The launcher reads from `<plugin>/agents/<agent>.md` only the front matter fields it decides
   something with (`load_agent`): `model` (required; it drives the Fable fallback), `role` (the
   matrix role, section 5.2), `x-sessionLimit`, whether `tools` and `disallowedTools` leave the
   agent `Agent` or `Workflow` (no `tools` list leaves it every tool), `mcpServers`, and the names
   in `skills` and `x-onDemandSkills` (section 5.2). It reads no body and no skill text.
2. It launches the session with `--agent <agent>`, the agent's bare front matter `name`.
   User and project sources load (`--setting-sources user,project`), so Claude Code resolves
   a user-level copy in `~/.claude/agents/` before the plugin definition. A bare name also
   resolves a plugin-provided agent when no higher-priority definition exists. Claude Code
   loads the selected definition's body, tools, disallowed tools, model, effort, turn limit
   and front matter skills. The launcher writes strict MCP configuration (section 5.2).
   The launcher writes no agent definition
   and no skill text, and adds no tool or skill.
   `--model` is the definition's model, or `opus` in its place on a Fable fallback (section 5.5).
3. An agent loads a skill on demand with the Skill tool, with that skill's scripts and relative
   paths intact. An agent that cannot start agents is listed only the skills its front matter
   `skills` and `x-onDemandSkills` name; an agent that can is listed every skill of the plugin.
   No code reads a skill's text and feeds it to an agent.
4. An agent the launched agent starts with the Agent tool is named by its bare name and runs
   with its own front matter under Claude Code's definition precedence. Workflow dispatch
   preserves the same bare name; `scripts/check-agent-types.mjs` fails a prefixed agentType
   literal in a workflow script. The step journal records the plain agent name a step is planned with.
5. The brief is written on stdin.

No schema text, rule text, agent text, skill text or file content is placed in the brief.

**Minimum CLI version.** The runner requires 2.1.281 or later (section 0). Before its
first session the runner reads `claude --version` once; a version below 2.1.281, or one it cannot
parse, is a session setup failure (classification `setup`) before any session starts.

### 5.2 The command line and minimal context

```
claude -p --output-format stream-json --verbose
  --session-id <uuid>            (or --resume <uuid> to continue a session)
  --agent <agent>
  --model <model>
  --setting-sources user,project
  --settings <session dir>/settings.json
  --mcp-config <session dir>/mcp.json
  --strict-mcp-config
  --plugin-dir <plugin, or <prepared>/<digest>>
  --plugin-dir <prepared>/<digest>   (once per other plugin whose skills the agents name)
  --permission-mode bypassPermissions
  --add-dir <each directory the launch names>
```

For example, the launch of `aws-solutions-architect`:

```
claude -p --output-format stream-json --verbose --session-id <uuid>
  --agent aws-solutions-architect --model opus --setting-sources user,project
  --settings <session dir>/settings.json --mcp-config <session dir>/mcp.json --strict-mcp-config
  --plugin-dir <prepared>/<digest> --plugin-dir <prepared>/<digest of the aws-core folder>
  --permission-mode bypassPermissions
```

- **Working directory.** A per-session directory outside every repository,
  `<temporary directory>/atw-session-<session id>/`, made before the session and removed after it.
  It is named for the session id, so a later dispatch that resumes the id runs in a directory of
  the same name. It holds `settings.json`. Reason: with the working
  directory inside `<control>`, Claude Code auto-discovers the control repository's
  `AGENTS.md`/`CLAUDE.md` and the ones above it; an Epic agent needs none of them, because its
  brief names every path it reads and its definition and skills hold its rules.
- **Settings.** `--setting-sources user,project` loads user settings and user agents, skills,
  commands and rules, plus any project sources discovered from the session directory and added
  directories. Bare agent names give user copies precedence over plugin definitions.
  `--settings <session dir>/settings.json` holds (`agent_context.session_settings`):
  every `PreToolUse` hook of `<config>/settings.json` whose command names one of
  `no-verify-blocker.sh`, `pipeline-run-blocker.sh`, `bd-init-blocker.sh`,
  `aws-profile-required.sh` (a constant list, matched by script file name, so the hook commands
  themselves are read from the owner's file); every `PostToolUse` hook group of
  `<control>/.claude/settings.json` (`<control>` is `ATW_CONTROL_REPO`), so an edit is checked by
  the edit hook the control repository declares for its own sessions;
  `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`, so every start
  blocks; `bashOutputMaxChars` at Claude Code's largest value, so a command's output reaches
  the session whole; and `disableBundledSkills`, so none of the skills bundled with Claude Code is
  listed. The settings are the same for every session; none depends on the agent.
- **Plugins and skills.** The first `--plugin-dir` loads `agent-teams-workforce`
  (`agent_context.session_plugin`). A session whose agent can start agents (its tools include
  `Agent` or `Workflow`) loads `<plugin>`, since the agents it starts run with their skills in it.
  Any other session loads a prepared folder `<prepared>/<digest>` (`<prepared>` is
  `<temporary directory>/atw-prepared-plugins`, `agent_context._prepared`): a link to every entry
  of `<plugin>`, except that `skills/` lists only the skills the agent's front matter `skills` and
  `x-onDemandSkills` name, and `commands/` and `workflows/` hold only the files whose stem they
  name. Every other skill folder is there without its `SKILL.md`, so it is not listed while its
  scripts, schemas and references keep their paths. Reason: Claude Code lists every skill,
  command and workflow of a loaded plugin to the model on every turn, and `skillOverrides` does
  not apply to plugin skills. The agent's front matter skills load with the agent (section 5.1);
  an `x-onDemandSkills` skill the agent loads itself with the Skill tool.
  A skill of another plugin that the agent's front matter names (`<plugin>:<skill>`, for example
  `aws-core:aws-serverless`) loads from one more prepared folder,
  `--plugin-dir <prepared>/<digest>` (`agent_context.foreign_plugins`): a link to the installed plugin's
  `.claude-plugin` manifest and its `skills/` listing only the named skills, so nothing else of
  that plugin (agents, hooks, commands, MCP servers) loads. A session whose agent can start agents
  gets the skills every agent of the plugin names. The installed plugin is the one
  `<config>/plugins/installed_plugins.json` records for the control repository, else the
  user-scope install; a named plugin installed for neither fails the launch.
  A prepared folder is named by the digest of every folder and link it holds, which follow from
  the plugin's actual listing and the skills selected, so the same listing and selection share
  one folder across sessions, attempts and corrective resumes, and any change to either is a new
  folder. It is made in a staging folder and moved into place in one rename, never changed
  after, and remade when found incomplete. Each use marks the folder used, and making a folder
  first removes every prepared folder unused for seven days or linking to a plugin entry that no
  longer exists (an old install). Only this read-only listing is shared; settings, MCP
  configuration and the working directory stay per session. Reason: preparing the same folder
  again for every launch and resume is repeated filesystem work with the same result.
- **MCP servers.** `--mcp-config <session dir>/mcp.json` (`agent_context.session_servers`) with
  `--strict-mcp-config`, so no other MCP configuration loads: the servers the agent names in its
  front matter `mcpServers`, or, when the agent can start agents, every server some agent of the
  plugin names there, each with its definition taken from the user-scope `mcpServers` of Claude
  Code's global configuration file (`<config>/.claude.json` when `CLAUDE_CONFIG_DIR` is set,
  otherwise `~/.claude.json`); a name the file does not define is left out. Reason: Claude Code
  ignores `mcpServers` on a plugin agent, `--setting-sources project` does not load the user-scope
  servers, and an agent the session starts reaches only the session's servers, while a session
  that starts no agent needs only its own; each agent's `tools` allow-list still decides which of
  their tools it may call.
- **Tools.** An agent's tools are the allow-list its front matter `tools` field states, which
  Claude Code enforces: every tool it does not list is denied. The launcher passes no tool flag,
  so nothing is added to or taken from that list. Which tools an agent gets is the owner's
  decision, made in its definition file.
- **What loads besides.** `<config>` holds `rules`, `skills` and `agents` entries and may hold a
  user `CLAUDE.md`. The selected user source loads that content; a different `CLAUDE_CONFIG_DIR` for agent sessions
  would also move the transcripts and the login the driver relies on. The descriptions of the
  skills the session's plugin folder lists load with `--plugin-dir`. The `system`/`init` event at the top of an agent
  session's transcript lists what loaded (tools, skills, MCP servers, plugins).
- **Not used:** `--bare` (it accepts only `ANTHROPIC_API_KEY` auth, and the pipeline runs on the
  subscription: `breaker.exhausted_reset` reads the subscription windows); `--json-schema` (results
  are files, section 5.6); `--no-session-persistence` (the transcript is the cost record).
- **Environment.** `headlessenv.child_env(<work>/scratch/<run id>)`, with the plugin's `bin`
  folder first on `PATH` (so a session runs `atw-matrix` and `atw-step-journal` by name) and `ATW_MATRIX_ROLE` set to the launched agent's `role` when the matrix contract knows it.

### 5.3 `isolation: worktree` (QUESTIONS 2)

**Decision.** The launcher passes no `--worktree` for the launched agent. An agent the launched
agent starts is the plugin's agent, so its front matter `isolation` applies to it. Every Epic agent writes only under `<work>` (outside every repository) or, for
`architecture-maintainer`, under `<arch>`, and reads repositories by absolute path; a worktree
would isolate nothing it writes. The working directory is outside every repository (section 5.2),
so there is no repository to cut a worktree of.

### 5.4 The agents the Epic pipeline launches

Model and effort are the definition's front matter (`model`, `effort`), which Claude Code applies
when it loads the agent. The launcher passes `--model` (for the Fable fallback, section 5.5) and
records the model in `run.json`; it passes no effort.

| Agent | Role | Launched |
|---|---|---|
| `aws-solutions-architect` | `solutions-architect` | by the script, each step a fresh session: Analyze, each Decide, a correction, a competing design |
| Any agent the `find-specialists` catalog lists that has no row here (for example `persistence-architecture-specialist`, `c4-diagram-author`, `polyrepo-steward`) | its own, if any | by the script, by the name the architect gave it in a round of its requests (`questions.json` or its result's `requests`), or when the lead asks it for an opinion |
| `trd-author` | | by the script: the TRD write from the architect's decisions, once the check passes; the correction `trd.confirm` plans; when left running |
| `architecture-maintainer` | | by the script: one per group of arc42 sections an accepted architect result changes (1 to 5 with `detailed/`, 6 and 7, 8 to 12), at most three, from the write request the script built |
| `architecture-team-lead` | `architecture-lead` | by the script, only when the architect's result is unsettled |
| `architecture-decider` | `decider` | by the script, only for a step the lead plans |
| `ui-design-source-selector` | | by the script, in a frontend repository's container under Specs and Stories: the UI sources step |
| `api-specification-author`, `data-model-specification-author` | | by the script, in a repository's container under Specs and Stories: the step that writes its documents (`api-specification-author` the contracts, then the criteria, in one session, once the data model is written), and one correction or revision of all its documents the review plans |
| `dynamodb-schema-access-pattern-reviewer` | | by the script, once per repository whose stacks hold a DynamoDB store, beside the contracts and criteria session and before the review |
| `spec-reviewer` | | by the script, once per repository, after the three documents |
| `review-dispute-decider` | | by the script, only when an author disputed a finding of the review |
| `task-decomposer` | | by the script, in a repository's container under Tasks: the decomposition, and one correction when the plan has a gap |
| `task-dependency-mapper` | | by the script, under Task edges, when the span has two or more repositories |

A correction also launches `task-dependency-mapper`, `aws-solutions-architect`,
`architecture-maintainer`, `architecture-conformance-reviewer`, `api-specification-author`,
`data-model-specification-author`, `spec-reviewer` and `task-decomposer`, each from a step its
script plans.

No code chooses an agent for a subject: the architect and the lead choose from the
`find-specialists` catalog, and the script starts the agent they name. `ATW_MATRIX_ROLE` is the
launched agent's role, which decides the `atw-matrix` commands it may run.

### 5.5 Agents declaring `model: fable` (QUESTIONS 1)

**Decision.** The runner uses `fable` as the front matter says; the CLI accepts `fable` as a model
alias (section 0). The Fable allowance is handled per step, from structured facts
(`core/agents.py`):

- When the stream of a session that runs on `fable` carries a rejected `rate_limit_event` whose
  `rate_limit_info` `fablewall.is_refusal` accepts, the runner ends that session, emits a
  `fable-wall` event (the driver records it with `fablewall.record`), and runs **that one step
  again on `opus`**, resuming the same session so its work so far is kept. On the resume the
  launcher passes `--resume <sessionId> --agent <agent> --model opus`,
  together with every other flag of section 5.2. An agent the session starts runs on its own front
  matter model. The model changed, so the retry is reasonable (CONTEXT 7.4). A second refusal, on `opus`,
  fails the step with cause `other`.
- While the Fable wall stands, every `fable` step starts on `opus` (`--model`). The driver passes `fableUntil` (the epoch from
  `fablewall.resets_at()`, or absent) in the dispatch arguments; the orchestrator also honours a
  wall it saw itself during the run.
- The driver's `fablerecovery.py` serves the build and deploy lanes' Workflow sessions and has no
  part in an orchestrated run. `fablewall.py` reads structured fields only.

### 5.6 Output, validation, timeouts, kill and session id

- **Output.** The agent writes its result to the path the brief names: a JSON result or a Markdown document
  to its final path. The runner reads the file, never the transcript. A JSON result is parsed
  strictly (duplicate keys refused) and validated against its schema where it was written; a
  document is checked as its spec says. An accepted output is recorded as an artifact of its
  journal step. When the file is missing or invalid after a normal session end, the corrective
  resumes of section 6.3 run.
- **Session id.** The runner generates the UUID and passes `--session-id`; nothing is parsed out of
  the stream to find it. The transcript is `<config>/projects/<slug of the session cwd>/<uuid>.jsonl`
  (`harnesspaths.project_dir` rule).
- **Stream reading.** The runner reads stdout line by line for three things only: `rate_limit_event`
  (section 6), the final `result` event (section 6), and liveness. It writes the raw stream to
  `<work>/scratch/<run id>/<step>-<session id>-<attempt>.stream.jsonl`, with the session's standard
  error beside it, and a failure names that file as evidence.
- **Timeouts.** A session is killed, and its step fails at its stage with cause `timeout`, when it
  writes no stream line for `ATW_SESSION_IDLE` seconds (default 1800), when it runs longer than its
  hard limit, or when one of its open `Agent` calls stalls. The hard limit is the agent's front
  matter `x-sessionLimit` (seconds; three times the step's time budget), else `ATW_SESSION_LIMIT`
  (default 7200). A call stalls when its subagent's transcript
  (`<config>/projects/<slug of the session cwd>/<session id>/subagents/agent-<id>.jsonl`, matched to
  the call by the `toolUseId` of its `.meta.json`) has written nothing for `ATW_SUBAGENT_IDLE`
  seconds (default 300) while no nested subagent wrote either; a missing directory means no watch.
  The variables are in the driver surface. `timeout` is transient: the driver dispatches again and
  the step continues its held session. After three timeouts of an item in a row with no journal
  step newly done, the driver fails the item.
- **Kill.** Each session starts in its own process group (`start_new_session=True`), so the runner
  can kill one session with its MCP server children (`SIGTERM`, then `SIGKILL` after
  `childproc.TERMINATE_GRACE`). `run.py` handles `SIGTERM` by killing every live session group,
  writing a handback with stage `interrupted`, and exiting. The driver registers each session's
  `pgid` from the `session started` event, so its reap covers sessions even if the orchestrator is
  killed with `SIGKILL`.

## 6. Failure causes and retry policy (S02 item 6)

### 6.1 Every cause from a structured fact

| Failure point | Structured fact | Cause |
|---|---|---|
| Agent session: account usage wall | a `rate_limit_event` with `rate_limit_info.status == "rejected"` that `fablewall.is_refusal` does not accept | `quota`, with `failure.resumeAt` = `breaker.exhausted_reset(info)` |
| Agent session: Fable allowance | the same event, accepted by `fablewall.is_refusal`, in a session that runs on `fable` | none: the step reruns on `opus` (section 5.5) |
| Agent session: API failure | the `result` event with `terminal_reason == "api_error"`, or `is_error` with `api_error_status` set | `api` |
| Agent session: killed at its idle limit, its hard limit or a stalled subagent (section 5.6) | the runner's own timer | `timeout` |
| Agent session: ended with no `result` event, a failure exit status, or a `result` whose `subtype` is not `success` | the exit status and the absence or `subtype` of the `result` event | `other` |
| Agent session: stopped because another session of the run hit the usage wall or an API failure | the stop the runner recorded for the run's sessions | the cause of that stop (`quota` with its `resumeAt`, or `api`) |
| Agent session: ended by a `SIGTERM` the runner did not send (exit status 143 or -15, no `result` event, no usage wall, no timeout, no cancellation), as the driver sends when another dispatch hits the usage wall | the `rate_limit_event` of one tool-less `haiku` prompt the runner then runs (`SessionProcesses.account_wall`, which reads `wall_probe_result`, the probe the driver also runs through `orchestrator/wall_probe.py` while a quota hold stands), saved beside the stream as `.stream.wall-probe.jsonl` | `quota` with `failure.resumeAt` = `breaker.exhausted_reset(info)` when that event is rejected; otherwise `other` |
| Agent session: no valid output file after the corrective resumes | the parse or schema exception | `other` |
| Agent session: its schema file cannot be read or applied | the exception of the schema load or of the validation machinery | `other`, classified `pipeline-code-defect` |
| `bd` call: the call outlived its timeout | `subprocess.TimeoutExpired` (timeout `ATW_BD_TIMEOUT`, default 180 s) | `bd-timeout` |
| `bd` call: a lock was not acquired in time | the lock acquisition's own result (section 6.2) | `contention` |
| `bd` call: any other non-zero exit | the exit status | `other` |
| git: the index lock is held | the failing subcommand's exit is non-zero and the file `git rev-parse --git-path index.lock` names exists | `contention` |
| git push rejected because the branch moved | after the failed push, `git fetch` then `git merge-base --is-ancestor <remote>/<branch> HEAD` exits 1 | `contention`, after a pull with rebase |
| any executable (`git`, `gh`, `uv run polyrepo.py`, `cdk`): the call outlived its timeout | `subprocess.TimeoutExpired` | `tool-timeout` |
| any executable: the connection failed | `ConnectionError` | `network` |
| any executable: any other non-zero exit | the exit status (the JSON results of `polyrepo.py` carry only `error` text, no code) | `other`, except the setup checks of section 11.3 |
| the section 2 guard: its lock wait expired | the lock's own result (section 7.3) | `contention` |
| a portfolio module raises `beadgraph.GraphError` | the exception's `cause` field | as the field says |
| a portfolio module raises any other exception (the matrix file missing or not valid, its lock wait expired, a refused matrix command, a scoring or UI-source error) | the exception type | `other`, with the traceback in the evidence file |
| section 2 changed by a session | the guard's comparison (section 7.3) | `other`, at stage `constraints-written` |

No cause is set from message text. CONTEXT 7.4 settles this for every row. The cause constants are
defined once, in `core/handback_contract.py`.

### 6.2 `bd`: the structured fact for `bd-timeout` and `contention` (QUESTIONS 6)

**Decision.** `bd` reports no structured lock or server code: its JSON error object carries only
`error`, `hint` and `schema_version` and it exits 1 for every error (section 0). So the facts are
made at the call site, `beadgraph.run_bd`, which every `bd` call of the orchestrator and of the
owner-run portfolio commands goes through:

- **Concurrent `bd` calls; one lock around the edge write.** Every `bd` database of the pipeline
  is served by the shared `dolt sql-server` in server mode (each repository's
  `.beads/metadata.json` names `dolt_mode: server`), which takes concurrent writers itself, so
  `bd` calls run concurrently and take no lock of the pipeline's. A conflict the server reports
  (a lock wait or a transaction another client committed first) rolls the command back, so the
  command is made again (`contention`, below). The one lock is the edge lock
  (`core/tool_locks.py` `edge_lock`), an exclusive `fcntl.flock` on
  `<driver>/state/bd-edges.lock`, held around `beadgraph.Writer.add_blocks`: its read of every
  blocking edge, its cycle check and its edge write. Two processes that each added an edge safe
  alone could close a cycle together, so that read, check and write run one process at a time.
  While it holds the lock, a process writes `<pid> bd dep add <bead>` into the file, so a waiter
  that times out names the holder. Every `blocks` edge the pipeline writes goes through
  `add_blocks`, `edgeset.py` apply-edges included. Nothing else the pipeline writes reads first
  and writes on what it read across processes: a bead's children are found and created under
  their keys only by the one process that elaborates its Epic, and a metadata write merges its
  keys inside the one `bd update`, so concurrent writes of different keys to one bead all land.
  `bd create --parent` reads the parent's highest child number and inserts the next; a create
  under the same parent committed in between makes it fail with `already exists`, nothing
  created, and that failure is `contention` too. The central beads lock the Linear sync and the
  fleet sync take (`<control>/ops/lib/central-beads-lock.sh`) keeps those two from running
  together; the pipeline does not take it. Both syncs make ordinary `bd` writes (`bd create`,
  `bd update`, the import of `bd repo sync`), the kind the server takes concurrently; no `bd` of
  this installation pushes after a write (`dolt.auto-push` is not set), and the passive JSONL
  export (`export.auto`) is written to a temporary file and renamed.
- **Cycle check here, not in `bd`.** A bead's blocking edges are added in one
  `bd dep add --file - --no-cycle-check` request after `beadgraph.Writer.add_blocks` has checked,
  over every `blocks` and `parent-child` edge read in one query, that none closes a cycle. An
  edge that would close one refuses the whole write, except for a writer made with
  `skip_cycles`, which every elaboration edge step uses: it leaves that one edge out, writes the
  others and keeps the edge with the loop it would close in `skipped_cycles`, and the step records
  each as a `dependency-cycle` finding for its Epic (`core/findings.py`
  `record_skipped_cycles`), so the Epic goes on. Before that, the Task-edge step's output check
  refuses a mapper edge that closes a cycle with the same-Story or closure edges and names the
  loop, so the mapper withdraws it; an edge the Task-edge write still leaves out also becomes a
  `missing-work` correction for the blocker Story's repository that splits the blocker Task, and
  the dependent Task waits for it (`task_edges._route_cycles`). `bd`'s
  own per-edge check is a recursive query that outgrows the database client's read timeout once the graph is dense,
  and only the bulk `--file` form skips it: a positional `bd dep add` runs it whatever its flags.
- **The workspace gate is a wait, not a failure.** While a `bd` maintenance operation (the
  `bd -C <repo> bootstrap --yes` that `polyrepo create` runs) holds the shared server's workspace
  gate, `bd` refuses every other command before running it (`beads_contract.MAINTENANCE_GATE`,
  on stdout or stderr). `beadgraph.run_bd` waits inside the call, through the pauses of
  `beads_contract.MAINTENANCE_BACKOFF`, and runs the command again, so the step does not fail;
  each pause names the holder (`beads_contract.gate_holder`: its `bd` subcommand, its `-C`
  repository and its pid). Only a gate held for the whole backoff fails the call with
  `contention`, naming the holder, and that is retried as section 6.3 says.
- **`contention`** = the edge lock not acquired within its wait (twice `ATW_BD_TIMEOUT` plus 30 s,
  longer than its holder's two `bd` calls), `bd` reporting a lock or transaction conflict on the
  server (`beads_contract.LOCK_CONTENTION`), or `bd create --parent` finding its child id taken.
- **`bd-timeout`** = `subprocess.TimeoutExpired` on the `bd` call.
- **`other`** = any other non-zero exit, with the command and `bd`'s output in the failure's
  evidence.

`beadgraph.run_bd` reads `bd`'s output only for the workspace gate, the conflicts and the connection failures named above;
a `GraphError` carries one of the three causes above.

### 6.3 Retry policy

- **`contention`, `bd-timeout`, `tool-timeout` and `network`**: retried at the call site
  (`core/tools.py` `retry_call`), the same call or the same whole operation again, three attempts
  in all, waiting 30 s and then 60 s. A write is retried as a whole operation (`Tools.operation`)
  whose body reads the beads again before it writes, so an applied write is updated, never created
  twice (the bead writes are keyed by the elaboration key, `bead_metadata.KEY_ELAB_KEY` in the
  beads-contract schema). Exhaustion is a `RetryExhaustedError`, classified `item`.
- **`api` and `quota`**: not retried in the orchestrator. Every live session of the run is stopped
  with that cause, the journal keeps every done step, and the run returns `ok:false` with
  `failure.cause` (and `failure.resumeAt` for `quota`). The driver's breaker pauses and
  dispatches again; that dispatch begins at the first step that is not done, and a step that holds
  a session continues it.
- **Corrective resumes** with specific feedback (CONTEXT 7.4): when an agent step's output is
  missing or invalid after a normal session end, Python writes the exact validation errors to
  `<output>.errors.json` (a short `headline`, then every problem in full under `errors`: for a JSON
  output its path, the field names it is about, the field names allowed there, the schema rule
  quoted and the schema file with the pointer and definition of that rule, as
  `strictschema.explain_all` states them; for a Markdown document the lines and the item its check
  found wrong and what the item must state; for any other output its check refused, each problem
  the check found; for a step whose agent writes several files, every problem of every file,
  each line naming its file, since `agents.check_files` checks each file whatever the others
  found), with the instruction for that kind of output (`SCHEMA_CORRECTION` for an
  output checked against its schema, `DOCUMENT_CORRECTION` for a Markdown document,
  `CHECK_CORRECTION` for any other output), and resumes the same session (`--resume <sessionId>`, with the flags
  of section 5.2) with a brief whose inputs add that file, labelled `validation errors`, whose
  `correction` carries the same instruction, headline and every problem inline, and whose outcome
  line tells the session to correct the output from `correction`. The session keeps what it
  already read, and the prompt cache makes the resume cheaper than a new session. It gets up to
  three such resumes (`OUTPUT_CORRECTIONS`); two consecutive resumes that end with the identical
  errors spend the rest (`agents._repeated`). An output still refused after them fails the step
  with cause `other`. A launch can switch the corrective resumes off; the decomposer's correction
  step does.
- **Corrections that are journal steps.** A correction the flow plans is a step of its own, with
  the file that states what to correct among its inputs: the architect's correction of a
  mechanical defect (at most 3, section 11.1), a correction the lead plans for a finding, an
  author's correction and revision of a spec document, and the decomposer's one correction of a
  plan with a gap.
- **A session that cannot be resumed.** When a session that was asked to resume ends with a failure
  status and no result, or a zero-turn `error_during_execution` result whose sole error is
  `No conversation found with session ID: <requested session id>`, with no usage wall, timeout or
  cancellation, the journal runner handles `SessionNotResumedError`. It accepts a finished,
  validated output recorded before this attempt; otherwise it gives the same step a new session
  id and starts it once in a new session. Other error results keep their normal failure handling.
- **Never**: rerunning a step with nothing changed. `other` fails the step with its stage, its
  cause and the evidence paths, in the journal and in the handback.

### 6.4 Bead writes have one retry layer (QUESTIONS 7)

**Decision.** `beadwrite.write_story`, `write_story_tasks` and `write_task` raise on the first `GraphError`; the
orchestrator's call site applies the retry of section 6.3. Reason: two retry layers multiply
attempts and hide the cause.

### 6.5 The usage-wall pause and the API-outage origin (QUESTIONS 8)

**Decision.** For orchestrated runs the pause and origin come from the handback's structured
fields, not from text:
- `failurecause.pause_for` uses `pause_from_cause` whenever the handback states a known cause: it
  reads `failure.resumeAt` (a number) for `quota`, and pauses without a reset time for `api`.
- The driver sets the failure origin from `failure.cause` and the classification (section 4.4).
- `breaker.pause_of`'s text paths, `handbackio._died_of_outage`, `handbackio.step_defect_origin`
  and `headless._resume_unavailable` read the output of the build and deploy lanes' Workflow
  sessions; a handback that states its cause does not reach them.

### 6.6 The `relay` cause (QUESTIONS 5)

**Decision.** The orchestrator never produces `relay`. `failurecause.CAUSE_RELAY` is the driver's
own cause for the relay of the build and deploy lanes' Workflow scripts; the handback contract
does not define it.

### 6.7 The top-level handler

A step that raises is recorded as failed in the journal (section 2.1) and the flow reports the
failure itself: it releases the Epic (`elaboration.release`) when it had claimed it and the Epic is
not marked done, writes the run record, and returns a report with `ok:false`.

`run.py` wraps the whole flow in `try ... except BaseException` for what escapes it (`SystemExit`,
`KeyboardInterrupt`, an exception re-raised from a worker thread, or a failure before the flow
starts). It writes the traceback to a file beside the handback (suffix `.traceback.txt`), runs
the cleanup the run registered (stop every live session group, then release the Epic), and writes
a handback with `ok:false`, the stage of the step that was running, the cause and classification
of section 6.8, and the traceback file as `detailPath`, then exits 0. `SIGINT` and `SIGTERM` raise
`InterruptedError` in the main thread; the run stops its sessions and reports the stop stage
`interrupted`. Only a failure to write the handback file itself, or a failure before the handback
path is known (the control repository variable unset, the dispatch-arguments contract unloadable),
leaves the driver's `no-handback`.

### 6.8 Classification

Every failure carries a classification beside its cause (`core/handback.py` `failure_for`,
vocabulary in `core/handback_contract.py`). It is decided from the exception chain:

| Classification | When | What the driver does |
|---|---|---|
| `interrupted` | the stop file was seen between sessions (`PipelineStoppedError`, stage `shutdown`), a session cleanup error caused by a `BrokenPipeError` (the supervisor stopped before the session's end reached it, stage `shutdown`), or a signal or keyboard interrupt (stage `interrupted`); the stage that was running is kept as `interruptedStage` | never an item failure, never counted toward repeated failures |
| `pipeline-code-defect` | a session cleanup error not caused by a `BrokenPipeError`, a runtime type check failure, a handback validation failure, a `PipelineDefectError`; a `TypeError`, `ValueError`, `AttributeError`, `KeyError`, `NameError` or `IndexError` in the chain, or the cause `lane-wide`; an `ImportError` after an agent session started; any failure that is no `StepError` and fits no other row. An exception raised `from None` ends the chain: the content failure a step found in a file or an agent's output and stated in its evidence is raised that way, so it is an `item` failure | recorded for the item; stops its lane only for a known lane-wide cause |
| `setup` | a failure before the flow started, a session setup error, or a `StepError` at stage `input`; an `ImportError` before any agent session started | recorded for the item; stops its lane only for a known lane-wide cause |
| `item` | a retry allowance used up; any other `StepError` whose cause is not transient | recorded for the item; other items continue |
| `transient` | a cause among `quota`, `api`, `bd-timeout`, `contention`, `timeout`, `tool-timeout`, `network`, or a timeout or connection error in the chain, with retries left to the driver | pauses or backs off, then dispatches again |

The rows are tested in the order `pipeline-code-defect` (the first four conditions), `setup`,
`pipeline-code-defect` (the named exception types and the cause `lane-wide`), `item` (retries used
up), `transient`, `item`.

The cause `lane-wide` (`LANE_WIDE_CAUSE`) marks a failure every item of the lane meets. A step
states it for `ATW_DEPLOY_ENV` unset where a synth check needs it (`build_checks`); `failure_for` gives it
to an exception chain holding plugin code that fails to load: an `ImportError` raised by an import
in a plugin file or naming a plugin file, or a `SyntaxError` in a plugin file (a product file the
plugin parses is never one). The driver's `storydeploy` states it for a template check that cannot
run and for a step journal or driver contract that cannot be read or drifted.

No classification touches the stop file `$ATW_STOP_FILE`: it is the supervisor's run-wide stop,
and a failure of one item never stops another item's work. The driver decides what a failure
stops from the handback: its lane, until the supervisor restarts, for a known lane-wide cause (the
flow fails to load, the cause `lane-wide`, `bd` cannot be executed, git or GitHub authentication
fails, a required tool is missing), otherwise only its item. Of concurrent jobs of one item (`elaboration_support.parallel`), a job's own failure is
handed back ahead of an interruption, so the real cause reaches the ledger.

## 7. Concurrency (S02 item 7)

### 7.1 What runs in parallel

One orchestrator process per Epic dispatch; the driver's lanes keep their slots. Steps run in the
journal's walk order, with two exceptions. Consecutive sibling steps that each have an agent, have
no child steps and name only done steps in their inputs run as concurrent sessions
(`journal_run.concurrent_group`); that is how the contracts author and the data-model author of one
repository run together. And the child containers of a container a flow names with
`journal_registry.children_together` (Specs and Stories, Tasks: one container per repository) run
at the same time, at most `ATW_ORCH_SESSIONS` of them (`journal_run.concurrent_containers`): each
runs its own steps in walk order and closes only its own finished steps, and a stale file is
replanned once every container of the group has ended. Imported portfolio calls that may write
stay serialized under the portfolio lock, and read-only tracker and matrix reads run without it
(section 2.2); journal changes are serialized by the journal lock, and blocking-edge writes by
the edge lock (section 6.2).

**The cap.** At most `ATW_ORCH_SESSIONS` agent sessions at once per run (default 4). Steps beyond
the cap wait. The account-wide number is this cap times the driver's `--elaboration-concurrency`;
the owner sets both.

### 7.2 `bd` writes

Concurrent, as section 6.2 sets out: the shared Dolt server takes the orchestrators', the driver's
and the syncs' writers at once, and only `beadgraph.Writer.add_blocks` takes a lock, the edge lock.

### 7.3 The section 2 guard across runs (QUESTIONS 4)

**Decision.** One guard per architecture root, shared by every orchestrator process
(`core/constraints.py` `Section2Guard`), kept in `<driver>/state/section2-guard/<key>/`, where
`<key>` is the first 16 hexadecimal digits of the SHA-256 of the architecture root's path. The
session runner puts every agent session inside it whenever the dispatch names an architecture
root.

- `guard.lock`: an exclusive `fcntl.flock` taken for every guard operation below (wait
  `ATW_ARCH_LOCK_WAIT`, default 120 s), so two orchestrator processes never snapshot, compare or
  restore at the same time.
- `live/<sessionId>`: one file per live agent session of any run, holding the process id of the
  orchestrator that runs it, written before the session starts and removed after its check. An
  entry whose process is not alive is removed under the lock.
- `snapshot.json` and `kept/`: the one standing snapshot
  (`archstate.snapshot_constraints(<arch>, keep=True)`: digest, git status, existence, kept copy),
  with the vault's `HEAD` commit when it was taken.

Rules, each under `guard.lock`:

1. **Snapshot.** Before an agent session starts, when `live/` is empty (no session of any run is
   live), the snapshot is taken. Otherwise the new session shares the standing snapshot.
2. **Check.** When any session ends, section 2 is snapshotted again and compared with the standing
   snapshot (digest, existence, git status).
3. **An owner's committed change is accepted.** When section 2 differs, its git status is clean,
   the vault's `HEAD` moved forward from the snapshot's, at least one commit between the two
   touches section 2 and none of those commits carries a `Pipeline-Run:` trailer, the change is
   the owner's committed work: the snapshot is taken again, nothing is restored, nothing fails.
4. **Any other change is restored.** The changed folder is copied to `changed-<timestamp>/` in the
   guard's folder (so an uncommitted edit the owner made at the same moment is never lost),
   section 2 is restored with `archstate.restore_constraints(<arch>, kept)`, every live session of
   **this** run is stopped, and the step whose session just ended fails at stage
   `constraints-written`, cause `other`. The evidence names the `changed-` copy, the sessions that
   were live (of any run, from `live/`) and what the restore wrote and deleted. Another run's guard
   check that then sees section 2 equal to the snapshot finds nothing to do.
5. A snapshot, check or restore that fails fails the step at stage `constraints-written`, cause
   `other`; a lock wait that expires fails it with cause `contention`.

**Reason.** Sessions of one run and of concurrent Epic runs overlap, so a per-session or per-run
before-and-after cannot attribute a change and two runs would restore from different copies. One
shared snapshot under one lock gives one answer; the outcome (restore and record the failure) does
not depend on which session is blamed. The owner's way to change section 2 while the pipeline runs
is to commit the change: a committed change by the owner is accepted, and an uncommitted change
made while sessions run is restored but kept as a copy and named in the failure's evidence.

### 7.4 Two Epics changing arc42 at the same time

Every change of the matrix is made under the matrix's lock (`matrixstore.update_matrix`). Before
it designs a change to something that exists, the architect asks the matrix what rests on it
(`atw-matrix impact --id`) and which other Epics share it (`atw-matrix related --epic`). The
review scope of an Epic is the documents that Epic reaches that are not effective. The promotion
step sets effective and commits only the documents of its own review scope.

## 8. Owner holds and questions (S02 item 8)

**Decision.** No elaboration step needs a person, and the orchestrator writes no owner inbox
entry and no hold. No step fails at stage `requires-human-action`, and the dispatch result never
carries it:

- the `architecture-decider` rules on every matter the lead sends it, a conflict between two
  business requirements or with a section 2 constraint included, and records the ruling in the
  matrix like any other (section 10);
- the solutions architect's specialist recommendations travel in the handback's
  `toolingRecommendations` (each `agent`, `description`, `reason`;
  `core/handback_contract.ToolingRecommendation`), which the driver records once per Epic and
  agent in its ledger as a `tooling_recommendation` event; they ask nothing of a person and never
  count as a failure.

Every failure returns a `failure.cause` and a classification (section 6.8). The orchestrator releases the Epic's lifecycle
owner (`elaboration.release`) on every exit after a successful claim unless the Epic was marked
done (`prd-to-spec.md`, and section 6.7).

## 9. What the driver does for the elaboration lane

`<driver>/orchestrated.py` starts `run.py` in its own process group with the command line
`dispatchargs.command` builds and the arguments file `dispatchargs.build_arguments` writes,
translates its events (section 4.1), and reads the handback file. `lane.py` selects the Epic,
builds its arguments with `workitems.elaboration_args`, and adds the lifecycle owner and the
execution identity. The arguments name the Epic, its PRD and where things are; they say nothing
about which steps are done.

**The dispatch timeout is an idle timeout.** The driver kills the orchestrator's group only when it
has written no event line (any of section 4.1, the heartbeat included) for `ATW_ORCH_IDLE` seconds
(default 3600, above the 1800 s session idle limit and the 300 s heartbeat). There is no total
cap: an Epic run is many sessions long, and each session is bounded by its hard limit
(section 5.6).

**The step journal.** The driver loads `<orch>/core/step_journal.py` by path
(`<driver>/stepjournal.py`) and never restates its rules.

| Driver module | What it does with a journal |
|---|---|
| `journalprogress.py` (`observe.journal_progress`) | reads it for the dashboard: the outermost steps, the steps running, the next step, a failed step, the counts |
| `journalstart.py`, run by `elabmark.py --bead <id> --start-at <step>` | sets the named step and every step after it back to planned, when the owner asks for an earlier start |
| `elabmark.py --bead <id> --steps` | lists the steps and marks the one the next run begins at |
| `journalport.py` | writes a journal for a bead that has saved run data and none yet, through `<orch>/port_journal.py` |

The driver changes a journal in those two cases only. A run begins at the first step the journal
does not mark done; no other file, state or argument makes it begin anywhere else.

## 10. The matrix

One JSON file, `<driver>/matrix.json`, tracked in git in the control repository, holds three
members: `version`, `entries` and `relationships`. The entries are Epics and their requirements,
features, constraints, disagreements, arc42 documents, services, components, infrastructure,
events, stacks, packages and layers; each entry and each relationship states the side it came
from, `architecture` or `repository`. Its generic shape is
`<plugin>/skills/artifact-handoff/schemas/matrix.schema.json` and its kinds are data, in
`schemas/matrix-kinds.json`; the modules
`<plugin>/scripts/portfolio/matrix*.py` implement it and `<plugin>/bin/atw-matrix` is the one
command. Agents use the command; the orchestrator calls the modules in-process. The
specification is `<plugin>/blueprint/design/matrix.md`.

- **Lifecycle.** A document entry mirrors the `lifecycle_state` of its arc42 file. The check step
  reads the documents an Epic reaches that are not effective (`review-scope`) and records nothing;
  the promotion step sets the approved documents to `lifecycle_state: effective`, mirrors that in
  the matrix (`sync-documents --paths`), and commits and pushes them in the vault.
- **The approved and verified flags.** `blueprint/requirements/pipelines.md` (the Elaboration
  pipeline) and `blueprint/requirements/matrix.md` state what each flag means and when it is set.
- **One home per entry.** An entry has at most one `homeIn` on each side; the command refuses a
  second.
- **Roles.** The role of the session (`ATW_MATRIX_ROLE`) decides which commands it may run.
- **Opening a run.** The open-run step brings the Epic's entry with its requirements, the document
  entries up to date in one change.

## 11. Flow-level decisions

### 11.1 Architecture

The Architecture container holds, in order: the pack; the TRD seed; the architect's Analyze step;
the steps it plans after itself; the index step; the check step; then either a correction by the
architect and, for decided element values their homes do not state, one `architecture-maintainer`
write, an index and a new check, or the lead, an index and a new check, or the TRD write
(when its changes are not yet written) and the promotion step. The architect reviews and approves
its own architecture against the criteria; nothing else reviews it.

- **The architect's sessions** (`flows/architecture.py`, `flows/architecture_rounds.py`). The
  architect starts no agent, and each of its steps is a fresh session; files carry the work from
  one to the next. Analyze writes the state file and `questions.json`, one request per specialist.
  Its acceptance plans one step per request (the specialists run at the same time) and then a
  Decide step, handed every answer and a digest of them (`answers-digest.schema.json`), so the
  architect reads a few KB per answer instead of each answer file. Each request's session is told
  the answer's schema and the rule in its outcome, whichever catalog agent it is. An answer the
  current contract refuses is corrected in place by its writer's agent when the digest is built
  (`StaleInputError`); a reason that holds its
  one source under the retired key `source` is read as one listing it under `sources`
  (`architecture_rounds.read_answer`), so that shape alone sends no writer back. Decide writes the result; one
  that asks a second round gets it and one more Decide, and a Decide of round 2 that still asks
  has its open requests recorded as an `architecture-check-carried` finding and goes on. A result with no open request plans one `architecture-maintainer` per group
  of arc42 sections whose script-built write request changed, at most three, so each session
  reads a neighbouring document once for every fact of its group; its output check renders each
  changed Mermaid block once for syntax, at no token cost, and the step that accepts each write
  records `describedBy` and `covers` for the facts' homes. The architect is handed a short example of
  each file it writes instead of its schema, and the output check returns every problem to the
  same session, the review log's included. Reason: one long Opus session per Epic, resumed for
  every round and correction, grew to 466K tokens of context re-sent on every turn and idled while
  its helpers ran; short fresh sessions keep each turn's context small and nothing waits.

- **The index step** (`flows/architecture_index.py`) runs `$ATW_DOCS_INDEX_COMMAND`, the
  project's re-index of its graph index of the architecture documents, once per pass after every
  document is written and outside any agent session, so no session waits on a rebuild and no agent
  re-indexes. It runs nothing when the variable is unset or when no file under the architecture
  root changed since the last index the journal records (value `indexed documents`, a fingerprint
  of path, size and modification time). A failed re-index is recorded in
  `architecture/index/<step id>/index.json` and does not fail the step.
- **The check step** (`flows/architecture_check.py`) judges nothing; every branch is a rule over
  the matrix, the criteria file, the architect's result and the Epic's review log. It writes
  `architecture/checks/<step id>/check.json`. A problem plans one correction by the agent that
  corrects it and a new check, at most 3 times; after that each matrix defect left becomes an
  `architecture` correction record for the Epic (`flows/correction_architecture.py`) and any other
  problem left fails the step. A matrix defect that names no entry of the Epic is recorded once as
  an `architecture` record for the Epic that owns it, never as this Epic's problem. A problem is a matrix defect, an
  architecture or technical-requirement criterion with no answer, or a problem of the review log
  at the context's `reviewLogPath` as the `log-architecture-review` skill's check reports it: a
  missing or malformed log, a decision without two options, its choice or its reason, an AWS
  resource the design adds or changes (an `addedOrChangedElements` entry whose matrix entry has a
  `resourceType`) with no review entry, and a design with an AWS resource and no Well-Architected
  review. With no problem it reads what is in review, writes `review-scope.json` and
  `unlinked.json`, records nothing in the matrix, and, when the result's conclusion is
  `unsettled` and no lead has run, plans the lead and a new check. Otherwise it plans the TRD write, unless the last one is done and applied the result's TRD
  changes as they stand (`trd_steps.write_current`), and the promotion step.
- **The lead** (`flows/architecture_ruling.py`) writes its routing of the unsettled matters and
  adds the steps it calls for under its own step: a correction by the architect, a specialist's
  opinion, a competing design, or the decider. A routing that rejects every matter adds no step.
- **The decider** (`flows/architecture_ruling.py`) is handed one question file and writes one
  ruling, and settles each disagreement the question cites in the matrix (`atw-matrix settle`);
  the step that accepts the ruling reads each back and fails when `stands` is unset. The decider
  rules on every matter it is sent and hands none to the owner.
- **The promotion step** (`flows/architecture_promotion.py`) sets the documents of the review
  scope to effective, files the review log in the vault at
  `<architectureRoot>/review-logs/<epic id>.json`, mirrors the documents in the matrix and links
  the log from the Epic's entry (attribute `reviewLog`: its path in the vault and its SHA-256),
  removes each settled disagreement whose losing statement was corrected, commits and pushes the
  documents and the log in the vault, and commits and pushes the matrix. A document it cannot set
  effective is recorded as an `architecture-check-carried` finding, naming each with the reason. It plans nothing after itself.
- **An Epic never corrects another Epic.** No step of an Epic's elaboration sets back, marks,
  re-elaborates or writes Tasks into another Epic. Work other Epics planned on an entry this Epic
  changes is treated as built and deployed, and every change it needs is a Task of this Epic's own
  Stories, in the repositories concerned (`aws-solutions-architect`, `trd-author` and
  `task-decomposer` plan it so). An Epic not yet elaborated reads the architecture as it stands
  when it elaborates. A journal that still holds a step of a key no flow plans any more, not done,
  drops it and resumes at the step after it (`journal_run.drop_removed`, `Registry.removed`).

### 11.2 Repository span

The step `atw-matrix epic --closure` (`flows/repo_scoping.py`; the script key keeps its old name)
reads what the Stories build: the architect's `addedOrChangedElements` and the existing elements
it names under `unchangedWorkElements` as where the Epic's work that leaves them unchanged lands;
an Epic can have both, and both empty fails the step. An event is built as part of the service that publishes it. A
Story is one repository's share of that. Each entry's architecture-side stack (`authority_holder`)
and that stack's repository come from the matrix; a stack that names no repository is given the
one the naming rules give it. No agent places anything. Each `story_build_problems` sentence,
a repository that may hold no product entry (the control repository, the architecture folder), and a missing repository whose stacks have more than one type or more than
one app each fail the step. It writes `span-elements.json` and `repo-scoping.json` and plans one
container per repository, each with its first step `spec_authoring.context`.

### 11.3 Repository creation (QUESTIONS 9; the verifier's finding 16)

A repository of a stack a Story builds in exists when its row in `polyrepo.py inventory` shows it
cloned, on GitHub and in the manifest (`present`), its creation finished (`create_unfinished`) and a
commit (`last_commit`). One that does not exist is created by the elaboration lane with
`polyrepo.py create`, which requires `--space` and takes the template from the name. A folder an
earlier failed `create` left is `create`'s own output, which the next `create` replaces or
finishes. Each repository's creation is one correction record with one attempt for each set of
inputs (`flows/repository_creation.py`): a failed one is a finding, the span goes on with the
folder it left, and the record, the repository's first specification step or a span that runs
again makes the next attempt the record allows. Only the elaboration lane creates. A Task of the
repository is held until the record is done.
The tool records the stack the new repository holds in the matrix.

- **The template** is the type of the repository's stacks, the last token of a stack's name
  (`service`, `infra`, `lib`, `web` and so on). A repository is a frontend repository when that
  type is `web`.
- **The app space** is the `app` of the repository's stacks. Stacks of more than one type or more
  than one app and stacks that name no app fail the step. The folder inside
  the space comes from the placement in the steward's `.polyrepo/config.yaml`, which `polyrepo.py create` applies.

**Setup checks.** The span step fails as a setup failure (`SessionSetupError`, classification
`setup`) when the naming command is not configured or cannot run, checked before any other work,
and, before the first `polyrepo.py create` runs, when a preflight whose results are exit statuses
and command output finds this machine cannot create a repository:
1. `gh auth status` exits non-zero: the GitHub CLI is not signed in on this machine.
2. `gh api user/memberships/orgs/<github_owner> --jq .state` (`<github_owner>` is `github_owner`
   of the `polyrepo` tool's `.polyrepo/config.yaml`) exits non-zero or prints a value other than
   `active`: the signed-in GitHub account is not an active member of `<github_owner>`.

**Item failures.** A repository name the naming command refuses, and a `polyrepo.py create` that
fails, fail the step at stage `repo-creation`, cause `other` (its result carries only error text,
section 6.1). Every failure is written to `repo-creation.json`. The next dispatch runs the step
again: a repository present in only some of its places is created again, and `polyrepo.py create`
completes it.

### 11.4 The TRD

The TRD is at the path the architecture context names. The script step `trd.seed`
(`flows/trd_steps.py`) writes it before the architect's step, with no session: one requirement
for each constraint of the matrix with a rule that binds the Epic or an entry of its reach, and for
each constraint of arc42 section 2 that binds every Epic, headed by its constraint id, with its
rule and the headings that state it. The seed is not recorded in the matrix, because its
requirements are the matrix's own constraints, and it starts the TRD over: it removes every
constraint that points at a requirement of this Epic's earlier TRD. The architect works from the
seed and states in its result's `trdChanges` the decisions that add, change or remove a
requirement. Once the check passes, one `trd-author` session (mode `complete`), from a request
the script writes from the result, adds the requirements the PRD implies, applies the
`trdChanges` and writes each shared capability of the result the TRD does not yet state; the
promotion follows it. Every session of `trd-author` is handed the Epic's architecture pack
(`architecture_pack`), an index. Its answer lists every requirement each
write added or changed, and the step that accepts the answer records one constraint for each as
a pointer (`trd`: the Epic and the requirement id, a heading of the TRD), so the requirement's
text lives in the TRD alone. The answer's check fails, for the session's correction, when the
TRD has no heading for a requirement the answer states or for one a constraint of this TRD
points at that the answer does not remove. The step
`trd.confirm` (`flows/trd_authoring.py`) runs after the Architecture container: it checks that the
TRD's front matter and every `decisionIds` entry resolve against the matrix and that every
constraint's pointer names a requirement heading of the TRD, and records the TRD's path and digest
on the Epic bead. When a check fails it plans, once, a `trd-author` update of what it found and
then itself again under it; the second confirmation fails the step when the TRD still does not
resolve. The driver files the TRD in the vault after
elaboration is done.

### 11.5 Spec authoring

- **The Story's title and description are deterministic.** `story-<slug>.json` is `{title:
  "<repository name>: <PRD title>", description: <a fixed template listing the repository, the
  what the Story builds (id and element) and the three spec document paths>, decisionIds}`. The Story is a
  single-repository container and nothing reads its prose to decide anything, so no session writes
  it.
- **One review per repository.** `spec-reviewer` checks the three documents against the
  specs-and-Tasks criteria. For a repository whose stacks hold a DynamoDB store (an
  infrastructure entry with a `dynamodb-` resource type homed in a stack the Story builds in),
  `dynamodb-schema-access-pattern-reviewer` first checks the data-model document's DynamoDB access
  patterns, and its findings (D1, D2 ...) join the review's (F1, F2 ...). A finding goes once to the author of the document it names; a
  disputed finding goes to `review-dispute-decider`; an upheld finding goes back to that author. Each of these
  sessions is its own journal step, planned by the step whose result calls for it
  (`specs/epic/spec-authoring.md`).
- **Every author writes its document.** No structured field says which surface an item touches, so
  no author is skipped; an author with nothing to specify writes a short "not applicable" document.
- **UI design sources.** For a repository whose placement has `frontend: true`,
  `ui-design-source-selector` writes `<work>/candidates/spec-<slug>.ui.json`; which items the Story builds
  are UI items is its judgment; Python checks the file against the supplied bundles and the placed
  item ids. The `frontend` flag of the placement is the only structured field that says a repository
  holds UI.

### 11.6 Task decomposition and finish

- **The Task scope of the scoring steps.** Step `elaboration.score` calls
  `elaboration.score_epic_tasks`, which calls `scoring.score_tasks` for the Tasks under the Epic:
  RR-OE counts over every open Task's edges, walked only from those Tasks, and no Epic is computed
  or written. Step `elaboration.done_rule` reads the Tasks it left unscored, and step
  `elaboration.finish` marks the Epic with `elaboration.mark_elaborated`.
- **Long script steps report progress.** The edge write and the scoring emit a
  `phase` event as each real stage ends, so the driver's idle limit tells a hung run from a working
  one; no timer emits regardless of progress.
- **The task-deps schema check is the mapper session's output check.** The session's output is
  validated against the schema narrowed to the span's Task names, so the exact errors reach the one
  corrective retry; `write_all_task_edges` validates the keys again before it writes.
- **Which metadata marks a Task as started.** A Task is started when its status is neither `open`
  nor `blocked`, or any key of the `BUILD_LIFECYCLE_KEYS` or `CDS_AUDIT_KEYS` group of
  `skills/beads-contract/schemas/bead-metadata.schema.json` (imported from the generated
  `bead_metadata.py`) is present and non-empty. Only the build lane writes those keys, so their
  presence proves the lane worked on the Task and its Story worktree may hold that work. A `deferred`
  Task counts as started: a person set it.
- **A Task bead the plan no longer names.** When a decomposition runs again, an unstarted Task bead
  that elaboration wrote and that no Task of the new plan matches is deleted after the plan's Tasks
  are written (`beadwrite.retire_superseded_tasks`). Before the delete, each `blocks` edge from a
  Task outside the Story onto it is added onto every written Task that cites at least one of the
  same work items. An edge with no such Task is recorded as a warning, not re-added. Each
  `build_prerequisites` producer row of an open Task that names it is then pointed at every
  written Task of the Story whose `builds_entries` share a matrix entry with its `builds_entries`;
  a row with no such Task is removed, and a declaration left with no row is removed, so no row
  names a deleted Task or a later Task that reuses its id. `depscore.py replace-tasks`, which
  deletes a Story's unstarted Tasks before they are written again, takes each such row off its
  consumer and holds it on the Story (`story_replaced_prerequisites`) with the deleted Task's
  `builds_entries`; the Story's next retire step points each held row at the written Tasks by
  the same rule and clears the key.
- **A `web-ui` Task citing UI items of two artifacts: warn and keep the first**, as
  `hierarchy.check_cds_contract` does. The planner can settle it deterministically; refusing would
  fail the Story for a normalization.
- **`surfaces` when the spec does not settle it: `null`.** The bead's description renders null as
  `unknown (none declared)`.
