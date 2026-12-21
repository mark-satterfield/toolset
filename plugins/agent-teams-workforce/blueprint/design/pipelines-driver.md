# The pipelines: the SDLC process

Parent: [The pipelines: overview](pipelines.md)

The SDLC process is what runs every pipeline. The owner starts it, and only the owner: the owner
runs `sdlc.py` in the control repository's `ops/sdlc-automation`. It takes in the beads that are
ready for work and starts, for each, one item process that works it: elaboration once per ready
Epic, build once per Task, deploy once per Story. Its work begins at an Epic that is ready: its PRD
has been checked for completeness and accuracy and it has a WSJF score; nothing before that is
drawn here. It produces no artifact of its own; what it produces is item processes that make real
project progress.

The SDLC process decides which beads, when and how many. The plugin decides what happens to one
bead: the item process is the plugin's orchestrator (`orchestrator/run.py`), which runs the steps
of one flow, starts the agents' headless Claude sessions and writes the bead content those steps
produce. No step of any flow runs inside the SDLC process, and the plugin never imports the SDLC
process's code.

The code is the source: `ops/sdlc-automation/sdlc.py`, `config.py`, `main_loop.py`, `lane.py`,
`lane_spec.py`, `lanes.py`, `scope.py`, `selection.py`, `item_runner.py`, `outcome.py`,
`prwatch.py`, `snapshots.py`, `status_writer.py`, `leftovers.py` and `ports.py`, with their tests
in `ops/sdlc-automation/tests/`. [requirements/pipelines.md](../requirements/pipelines.md) states
who runs the pipelines and which statuses they set. What each flow does inside is drawn in
[elaboration](pipelines-elaboration.md), [build](pipelines-build.md) and
[deploy](pipelines-deploy.md).

## Legend

| Notation | Meaning |
|---|---|
| `A ->> B` (sequence) | A calls or starts B: B does work for A |
| `B -->> A` (sequence) | B returns its result to A |
| `[*]` and labelled transitions (state machine) | Initial or final state; the event or condition that moves the bead |
| lane | One of the SDLC process's lanes (elaboration, build, deploy): a thread running its own asyncio event loop, with a number of slots; 0 slots starts no lane |
| slot | One place in a lane for one running item; its actor is `pipeline-<lane>-<slot>` |
| item process | `python $SKILLSPOKE_ATW_PLUGIN_SOURCE/orchestrator/run.py <flow> --bead <id> --handback <file>`: one bead's flow, in a process group of its own |
| main loop | The asyncio loop on the main thread: startup, signals, the quota pause, the status writer, the log writer, the beads commit and push timers, shutdown |

## 1. The owner runs `sdlc.py`

**Subject:** the one process of the pipelines, its threads and event loops, and its start and end.

```mermaid
flowchart LR
    owner(["owner runs sdlc.py"]) --> main["main thread: main loop"]
    main --> el["thread lane-elaboration: its loop, 2 slots"]
    main --> bl["thread lane-build: its loop, 3 slots"]
    main --> dl["thread lane-deploy: its loop, 2 slots"]
    el --> ie["item processes: prd-to-spec"]
    bl --> ib["item processes: task-to-deploy"]
    dl --> id["item processes: story-deploy"]
```

- Arguments: `--elaboration N` (2), `--build N` (3), `--deploy N` (2) slots, 0 starting no lane;
  `--only <bead>` runs one bead through its lane with one slot and exits when it is done;
  `--exit-when-idle`; `--log-level` (file, default `DEBUG`), `-v`, `-vv`, `-q` (terminal, default
  `INFO`); `--item-idle-timeout` minutes (60); `--safety-interval` seconds (300);
  `--shutdown-grace` seconds (120).
- Every path comes from an environment variable through `config.py`. A missing variable or
  folder ends the process with exit 2 naming it. `$SKILLSPOKE_ATW_PLUGIN_SOURCE` must hold
  `lib/atw/` and `orchestrator/run.py`; its `lib` goes first on `sys.path`, so the SDLC process
  and its item processes run the same plugin source. The current MVP is
  `SKILLSPOKE_CURRENT_MVP`, from the process environment first and the `env` block of
  `.claude/settings.json` second.
- `sdlc.py` takes a non-blocking `flock` on `ops/sdlc-automation/state/sdlc.lock`; a second SDLC
  process exits 3. It is the one lock the SDLC process has, and it does not touch beads.

**Startup**, on the main loop:

1. Install the SIGINT and SIGTERM handlers; a signal during startup ends the run with 130.
2. Set up logging (section 6) and delete run logs older than 60 days.
3. Read the previous run's `state/now.json`; every process group it lists that still runs
   `orchestrator/run.py` gets SIGTERM, and SIGKILL 10 seconds later: the orphans of an SDLC
   process that was killed.
4. Check that beads answers; when it does not, log a WARNING naming
   `com.skillspoke.beads-dolt` and check again 30 seconds later. The owner starts the server.
5. Read the scope (section 2) and log how many Epics are in it. With `--only`, refuse a bead that
   no lane runs, or that may not run now, with exit 2 and the reason.
6. Start every lane with slots above 0 at once. Each lane, on its own loop, adopts its in-flight
   beads (section 4.4) and then fills (section 2).
7. Arm the `bd dolt commit` timer (`--safety-interval`) and the `bd dolt push` timer (one hour);
   each re-arms from its command's done callback, so two never overlap.

**Shutdown:**

- First signal: every lane claims nothing more and arms a grace timer of `--shutdown-grace`.
  Items still running when it fires get SIGTERM to their process group (the item process writes
  an `again` handback for the step it was in), then SIGKILL 10 seconds later. Each item settles
  its bead as usual, so it stays claimable with its progress kept.
- Second signal: the grace is skipped.
- A lane ends when it is stopping and its last slot is free. When every lane has ended, the main
  loop runs `bd dolt commit` and `bd dolt push` once, writes an empty `now.json`, flushes the log
  and exits: 0, 130 after a signal, 1 after a defect in a lane loop or the main loop (which also
  stops every lane).
- With `--exit-when-idle` or `--only`, the run stops the same way once every lane is idle: no
  running item, and the last fill found no candidate.

**Restart** is a new start. Nothing is replayed from a journal: each in-flight bead says, in
beads, which slot held it, and the bead's `run_progress` says which steps are done.

## 2. Choosing a bead: scope, candidates and order

**Subject:** what one lane's fill reads and what it claims.

A lane fills at its start, when one of its items finishes, when another lane's item finishes and
that lane triggers it, when a timer fires, and from the safety net every `--safety-interval`
seconds. A fill asked for while one runs makes exactly one more fill after it. A fill:

1. Reads the scope: the Epics labelled `mvp:<SKILLSPOKE_CURRENT_MVP>` without the label `hold`,
   closed ones included, and the `blocks` edges between unfinished Epics.
2. Runs the lane's candidate queries, all at once:

   | Lane | Candidates | Flow |
   |---|---|---|
   | elaboration | in-scope Epics with status `ready` | `prd-to-spec` |
   | build | `bd ready` of each build type (`task` and the infrastructure types) under each in-scope Epic that is `done` or `closed` | `task-to-deploy` |
   | deploy | open Stories under each such Epic whose Tasks are all `built`, `deployed`, `done` or `closed` | `story-deploy` |

   A Story or Task is in scope when it descends from an in-scope Epic in beads' own `parent`
   hierarchy; a `hold` label on an Epic holds its whole tree.
3. Drops a candidate that carries `hold`, whose Epic is not elaborated, whose `run_waiting` is
   `pull-request`, or whose `run_not_before` is still ahead.
4. Ranks the rest (section 2.1), keeps one per exclusive value (the deploy lane: one Story per
   repository, `repoPath`, counting the repositories its running items hold), and claims the top
   candidates for its free slots, one window of claims at once (`bd update --claim --actor
   pipeline-<lane>-<slot>`). A refused claim gives its slot to the next candidate.
5. Starts each claimed bead's item at once in its slot.

### 2.1 The order among ready work

- Elaboration: the Epic's WSJF, highest first; no WSJF last; then creation time, then id.
- Build: the Epic's score, then the bead's own WSJF, then creation time, then id. An Epic's score
  is the higher of its own WSJF and the highest WSJF of every unfinished Epic that waits on it,
  directly or through other Epics, so the Epic that unblocks the most valuable work goes first.
- Deploy: a Story that blocks a Story of another repository first, then the build order.

## 3. The lanes, their slots and the triggers between them

**Subject:** what is the same in every lane, and what a lane's `LaneSpec` sets.

One `Lane` class runs every lane; a `LaneSpec` sets its name, bead types, candidate query, flow,
success and release statuses, rank, exclusive key, the lanes it triggers and its watchers. No code
branches on a lane's name.

| Lane | Success status | Release status | Triggers when an item finishes | Watcher |
|---|---|---|---|---|
| elaboration | `done` | `ready` | elaboration, build | none |
| build | `built` | `open` | build, deploy | pull-request watcher |
| deploy | `deployed` | `open` | deploy, build | none |

- Everything a lane does runs as callbacks and tasks on its own loop: its fills, claims, items,
  timers and settling. Another thread reaches it only by scheduling a callback on that loop, with
  the lane's own log context. There are no locks, semaphores or pools between lanes; beads'
  atomic claim and the lane's own loop keep each slot to one bead.
- Every timer is a `call_later` on the lane's clock: the safety net, the earliest
  `run_not_before` among the candidates, the quota resume, the shutdown grace, and the
  pull-request watcher.
- The pull-request watcher runs only while a build candidate waits for its pull request: every 5
  minutes it reads every waiting Task's pull-request state in one call, clears `run_waiting` on
  the merged or closed ones and fills.
- The deploy lane does not start when `SKILLSPOKE_AWS_PROFILE` is not set; the run logs an ERROR
  and the other lanes run.

## 4. An Epic, a Story and a Task, across the lanes

```mermaid
stateDiagram-v2
    state "Epic open" as e_open
    state "Epic ready" as e_ready
    state "Epic in_progress" as e_ip
    state "Epic done" as e_done
    state "Epic closed" as e_closed
    state "Task open" as t_open
    state "Task in_progress" as t_ip
    state "Task built" as t_built
    state "Task closed" as t_closed
    state "Story open" as s_open
    state "Story in_progress" as s_ip
    state "Story deployed" as s_dep
    state "Story closed" as s_closed
    [*] --> e_open
    e_open --> e_ready: owner
    e_ready --> e_ip: claim
    e_ip --> e_done: advanced
    e_ip --> e_ready: release
    e_done --> e_ready: owner
    e_done --> e_closed: owner
    [*] --> t_open
    t_open --> t_ip: claim
    t_ip --> t_built: advanced
    t_ip --> t_open: release
    t_built --> t_closed: owner
    [*] --> s_open
    s_open --> s_ip: claim
    s_ip --> s_dep: advanced
    s_ip --> s_open: release
    s_dep --> s_closed: owner
```

`claim` is the lane's atomic claim; `advanced` and `release` are settling (section 5). `owner` is
the owner's own act. A running item's assignee is its slot actor; a released or finished item has
none. The owner holds any bead out of the pipelines with the label `hold`.

### 4.1 An Epic

The owner makes an Epic `ready` (and labels it with the MVP). The elaboration lane claims it and
its item process elaborates it; `advanced` sets it `done`, and only then do its Tasks and Stories
become candidates of the build and deploy lanes. The owner sets a `done` Epic `ready` again to
elaborate it again, and closes it on acceptance.

### 4.2 A Story

A Story becomes a deploy candidate when every Task under it is `built` or finished. The deploy
lane runs one Story per repository at a time; `advanced` sets it `deployed`. Only the owner closes
a Story, on acceptance.

### 4.3 A Task

`bd ready` releases a Task when every Task it is blocked by is `built` (`built` is in beads' `done`
category). The build lane claims it; an attempt that opens the Task's pull request settles as
`again` with reason `pull-request`, and the Task waits for the pull-request watcher, not for a
time. `advanced` sets it `built`. Only the owner closes a Task.

### 4.4 Adoption at start

At its start each lane lists the `in_progress` beads of its types. A bead whose actor is one of
the lane's slots within its slot count is restarted in that slot; another of the lane's beads goes
to a free slot, or, when none is free, is released (status back to the release status, no
assignee). Beads held by other actors are left alone. The bead's `run_progress` makes the item
process start at the first step not done.

## 5. When an item fails or stops

**Subject:** how one item runs and how its bead is settled.

The item's `ItemRunner` task starts the item process with the lane's environment (every `ATW_*`
variable the plugin reads, and `TMPDIR` set to the item's scratch folder), reads its stdout
events (`log`, `step`, `cost`, `rate-limit`) and its stderr as they come, and reads the handback
when it exits. An item silent for `--item-idle-timeout` gets SIGTERM, then SIGKILL 10 seconds later,
and settles as `again` with cause `timeout`; an exit without a valid handback settles as `again`
with cause `no-handback`. A `rate-limit` event pauses every lane until the reset time (15 minutes
when none is given); a later reset time moves the pause.

### 5.1 Retries, holds and waits

Settling is one `bd update` of the bead, only while the slot's actor still holds it:

| Outcome | Status | `run_*` writes |
|---|---|---|
| `advanced` | lane success status | attempts, seconds and cost added; `run_failures=0`; `run_not_before`, `run_waiting`, `run_pr_url` and the failure keys cleared |
| `again` | lane release status | `run_not_before` = now + delay and `run_waiting` = the reason or `backoff`; for a pull request, `run_waiting=pull-request` and `run_pr_url`, no not-before |
| `failed` | lane release status | `run_failures` + 1 (restarted when the attempt completed a step), the failure fingerprint, repeats, first message line and log reference, `run_not_before` = now + backoff |
| `paused` | lane release status | `run_not_before` = the reset time, `run_waiting=quota` |

| Case | Delay |
|---|---|
| `again`, pull request | none: the watcher releases it |
| `again`, transient cause (`api`, `network`, `bd-timeout`, `contention`, `timeout`, `tool-timeout`, `no-handback`) | the handback's `retryAfter`, else 30 s × 2^(n−1), capped at 30 minutes, n counting consecutive transient attempts in this run |
| `again`, shutdown | none |
| `failed` | 5 minutes × 2^(n−1), capped at 6 hours, n = `run_failures` |

No outcome stops a lane or takes a bead out of the pipelines. A bead whose failure repeats with
the same fingerprint is retried at the cap and shows as repeating when `run_failure_repeats` is 3
or more. A Task that must wait for another Task is not an outcome: the plugin adds a `blocks`
dependency, and `bd ready` releases it.

## 6. What the SDLC process reads and writes

- **Beads** is the one record of the work: statuses, assignees, the `run_*` keys
  (`beads-contract`), `run_progress`, and findings as bead comments. The main loop commits the
  beads database every `--safety-interval` and pushes it every hour and at shutdown.
- **Step keys and completion records** (`atw/beads/completion.py`): a `run_progress` step key is
  the path of plan positions from the flow name (for example `task-to-deploy/build:final-suite`).
  What a completed step produced and planned is written to
  `$ATW_WORK_ROOT/<epic>/steps/<bead>/<key digest>.json`, and again when the step is set back and
  runs again. At the start of each attempt the item process rebuilds the plan from the flow's root
  plan and the completion records of the done steps (`orchestrator/core/progress_run.py`); the build,
  whose root plan is empty, adds each next step as it plans it while running. The rebuilt plan is
  written to the attempt's plan file, `plan.json` beside the records, which the runner, the step code
  and the lead agents' sessions (`atw-step-journal`) read and change during the attempt; after each
  step the item process records its done steps in `run_progress` and the records. The plan file's
  shape is `orchestrator/core/plan_contract.py`. Nothing else about an attempt is kept for the next
  one: no step-journal folder, run record (`run.json`), session record or input fingerprint.
- **Release proofs**: a release Task's proof is the file
  `.claude/workflow-runs/package-releases/<task>.json`, beside `$ATW_WORK_ROOT`.
- **`state/now.json`**, written by the status writer on the main loop at most twice a second: the
  run's Execution Start, pid and log file, the pause, and each lane's slots with their running
  items (bead, process group, phase, step, cost) and totals. It is empty (`{}`) when no SDLC
  process runs. The dashboard (`dashboard.py`) shows the run's header and the Now view from it,
  with the beads that wait (the `run_waiting` key set) read from beads.
- **The run log**, `ops/sdlc-automation/logs/<execution start>.log`: every record of the SDLC
  process and of its item processes, in eight fields (`Execution Start | Lane | Item | Time | Level
  | Phase | Step | Message`), written by the log writer on the main loop. The terminal shows the
  same records from its own level. An item's failure on the bead names its place in this log
  (`run_failure_log`).
- **The item process's arguments**: `run.py` reads them from the bead, its Story and Epic, and the
  `ATW_*` environment (`orchestrator/core/item_args.py`); the SDLC process passes only the flow, the
  bead and the handback path.
- **Scratch**: `state/scratch/<bead>/`, the item's handback and temporary files, removed when the
  item settles.
- The matrix and the vault are read and written only by the item processes.
