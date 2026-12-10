# The pipelines: driver

Parent: [The pipelines: overview](pipelines.md)

The driver is what runs every pipeline. The owner starts it, and only the owner: the owner runs
`keeper.py` in the control repository's `ops/sdlc-automation`, and `keeper.py` runs
`supervisor.py`. The owner never runs `supervisor.py` directly. The driver takes in the beads that
are ready for work and starts, for each, the pipeline that works it: elaboration once per ready
Epic, build once per Task, deploy once per Story. Its work begins at an Epic that is ready: its PRD
has been checked for completeness and accuracy and it has a WSJF score; nothing before that is
drawn here. It produces no artifact of its own; what it produces is pipeline runs that make real
project progress, each done by agents in headless Claude sessions that do the work and get out.
This document draws the driver **as the owner wants it**. For `keeper.py` and `supervisor.py` the
code is the source: `ops/sdlc-automation/keeper.py`, `supervisor.py`, `lane.py`, `selection.py`,
`storyscope.py`, `storydeploy.py`, `dispatch.py`, `control.py` and `campaign.py`. The other
sources are the owner's messages of 2026-10-19 (quoted with their qualifiers in Part 1 of the
elaboration plan), the owner's statements "keeper is what knows to deploy a story.", "I never run
supervisor directly. I only ever run `keeper.py`." and "Your scope does not require you to think
about anything prior to an Epic (PRD) becoming ready. Once it is ready, it will have already
performed checks of the PRD for completeness and accuracy, it will also have a WSJF score.", the
SkillSpoke repository's root `AGENTS.md` ("Pipeline runs belong to the owner", "Standing facts",
"Code quality"), the vault's `docs/sdlc/sdlc.md`, and
[requirements/pipelines.md](../requirements/pipelines.md) where it agrees with the owner's words.
What each pipeline does inside is drawn in [elaboration](pipelines-elaboration.md),
[build](pipelines-build.md) and [deploy](pipelines-deploy.md); the arc42 and matrix states in
[architecture and matrix states](pipelines-architecture-states.md).

## Legend

| Notation | Meaning |
|---|---|
| `A ->> B` (sequence) | A calls or starts B: B does work for A |
| `B -->> A` (sequence) | B returns its result to A |
| `A -) Store` (sequence) | A writes to a store; nothing is returned |
| `opt` (sequence) | Steps that run only when the labelled condition holds |
| `alt` (sequence) | Exactly one of the labelled branches runs |
| `par` (sequence) | The labelled branches run at the same time |
| `([...])` (activity) | Start or end |
| `{...?}` (activity) | A decision; every outgoing edge is labelled with its guard |
| "fork" / "join" nodes (activity) | Work that runs concurrently, and the point where all of it has finished |
| "merge" node (activity) | Alternative paths coming back together; no waiting |
| `[*]` and labelled transitions (state machine) | Initial or final state; the event or condition that moves the bead |
| lane | One of the three threads of `supervisor.py` - elaboration, build, deploy - each with its own concurrency setting; 0 turns the lane off |
| headless session | A headless Claude session that does one piece of work and gets out |
| arc42 (vault), matrix, beads, vault, git / GitHub, AWS dev | The stores, named the same in every document |

## 1. The owner runs keeper, and keeper runs supervisor

**Subject:** the two programs of the driver, what each is for, and what each starts.
**Scope:** from the owner running `keeper.py` to the pipelines its `supervisor.py` starts and the
end of the run.
**Purpose:** who starts the driver, what `keeper.py` does to keep `supervisor.py` running, and
which pipeline each lane of `supervisor.py` starts.
**Boundary:** how a bead is chosen is section 2; the inside of each pipeline is in its own
document.
**Sources:** the code: `ops/sdlc-automation/keeper.py` (`main` takes the campaign lease and
refuses to start while another holder is live; `Keeper.run` launches `supervisor.py` as a child
process with the owner's arguments, relaunches it after a backoff on a transient failure, at once
when it asks to be restarted, and after a recorded pause when it is waiting; stops on completion,
an intentional stop or a terminal failure; `handle_signal` forwards the owner's stop signal;
`_sweep` sweeps the headless sessions a dead supervisor left running; `_preflight_passed` runs
the plugin's preflight before each launch), `savedstate.py` (runs the preflight), `supervisor.py` (startup
sweeps leaked sessions and returns stranded claims to open; `run` starts the control watcher and
one thread per lane; `--only` works one bead), `selection.py` (`select_elaboration`,
`select_build`, `select_deploy`), `lane.py`, `dispatch.py` and `storydeploy.py` (a Story's deploy),
`control.py` (the owner's requests to hold or release a lane, restart the supervisor or stop an
execution) and `campaign.py` (the lease). The owner: "I never run supervisor directly. I only ever
run `keeper.py`.", "keeper is what knows to deploy a story.", "I do prefer to spin up agents in
headless claude sessions to do work, and then get out." and "There can be nested subagents."
`AGENTS.md`, "Pipeline runs belong to the owner": "A pipeline run is long and expensive, so a
successful run must make real project progress."

```mermaid
sequenceDiagram
    autonumber
    actor O as owner
    participant K as keeper.py
    participant S as supervisor.py
    participant EL as Elaboration lane
    participant BL as Build lane
    participant DL as Deploy lane
    participant HS as Headless sessions
    box Stores
        participant BD as beads
        participant LS as campaign lease - state/leases
    end

    O->>K: runs keeper.py with the supervisor's arguments
    K->>LS: takes the campaign lease
    alt another holder of the lease is live
        K-->>O: refuses to start - names the holder and how it was launched
    else the lease is taken
        loop until completion, an intentional stop or a terminal failure
            K->>K: runs the plugin's preflight over the saved run files - step journals, change logs, run records
            opt a saved run file has a defect
                K-->>O: keeper_stopped, outcome preflight-failed - each file and defect; no supervisor launched
            end
            K->>S: launches supervisor.py as a child process, with the owner's arguments
            S->>HS: sweeps the headless sessions a previous run left running
            S-)BD: returns stranded claims to open - unfinished work resumes at its last recorded step
            alt --only names one bead
                S->>BD: the lane that works the bead
                Note over S: that lane works only the bead, then the supervisor exits
            else every lane whose concurrency is above 0
                par elaboration lane - up to --elaboration-concurrency Epics
                    S->>EL: starts the lane thread
                    EL->>BD: select_elaboration - ready Epics, WSJF order, behind the Epics they rest on and the running Epics they share unapproved entries with
                    EL->>HS: one dispatch per Epic, for its elaboration composite
                    HS-->>EL: Stories and Tasks written to beads, or the cause it stopped
                and build lane - up to --build-concurrency Tasks
                    S->>BL: starts the lane thread
                    BL->>BD: select_build - unblocked scored Tasks, one Task per Story worktree
                    BL->>HS: one dispatch per Task, for its build composite
                    HS-->>BL: Task built and tested, or the cause it stopped
                and deploy lane - up to --deploy-concurrency Stories
                    S->>DL: starts the lane thread
                    DL->>BD: select_deploy - Stories whose Tasks are built, one per repository
                    DL->>HS: the Story's deploy through storydeploy, its agent steps in headless sessions
                    HS-->>DL: deployed, verified and merged, or the cause it stopped
                    DL-)BD: the Story closed
                and control watcher
                    O-)S: a control request - hold or release a lane, restart, stop an execution
                    S-->>O: the result of the request
                end
            end
            S-->>K: exits - completed, stopped, restart requested, waiting, or failed
            K->>HS: sweeps the headless sessions the supervisor left running
            alt a transient failure
                Note over K: waits a backoff, then relaunches
            else the supervisor asked to be restarted
                Note over K: relaunches at once
            else the supervisor is waiting on a recorded pause
                Note over K: waits out the pause, then relaunches
            else completed, intentional stop, terminal failure, or an --only run
                K-->>O: what the run did, and why it stopped
            end
        end
    end
    opt the owner stops keeper.py
        O->>K: stop signal
        K->>S: forwards the stop signal, and launches no further supervisor
    end
```

Notes on the diagram:

- The owner runs only `keeper.py`. `keeper.py` runs `supervisor.py`; nothing else starts it.
- `keeper.py` is what deploys a Story: it runs `supervisor.py`, whose deploy lane deploys each
  Story whose Tasks are built and closes the Story bead.
- Each lane has its own concurrency setting, and 0 turns that lane off, so the owner can run one
  lane, two or all three.
- The campaign lease keeps two drivers from dispatching the same beads and sweeping each other's
  sessions.
- A relaunched supervisor resumes unfinished work at its last recorded step, so a relaunch redoes
  no finished work.
- Before every launch `keeper.py` runs the plugin's preflight (`savedstate.check` runs the
  installed plugin's `orchestrator/preflight.py`): a saved file an older plugin wrote that the current code
  refuses would stop the run that reads it, so while one fails the keeper launches nothing and
  records `keeper_stopped` with outcome `preflight-failed`, every file and defect, and a failure
  record the dashboard shows.
- No session and no agent runs either program, and none rehearses a run (`AGENTS.md`). A run is
  the test of the pipeline, so each run is drawn as doing real work.

## 2. Choosing a bead and routing it to its pipeline

**Subject:** how the driver picks the next bead and decides which pipeline works it.
**Scope:** one pick of one bead.
**Purpose:** which kinds of bead are pipeline work, what each needs before it is started, and the
order among the ready ones.
**Boundary:** an Epic arrives ready: its PRD has already been checked for completeness and
accuracy, and it has a WSJF score. Nothing before an Epic is ready is drawn in these documents.
**Sources:** the owner: "Your scope does not require you to think about anything prior to an Epic
(PRD) becoming ready. Once it is ready, it will have already performed checks of the PRD for
completeness and accuracy, it will also have a WSJF score."
[requirements/pipelines.md](../requirements/pipelines.md): "A Task with its build contract, on its
Story's branch", "A Story whose Tasks are all built", and "Bugs": "A Bug bead is a report that
something is wrong. It is not pipeline work" and "A person triages a Bug into an Epic, a Task, or
a closure." The owner: "keeper is what knows to deploy a story." and "Ever agent needs to have a
reason to be used." `docs/sdlc/sdlc.md`: "User stories in the SkillSpoke SDLC are recorded ONLY as
Beads issues". For the lanes that take each kind, the code: `ops/sdlc-automation/selection.py`
and `storyscope.py`.

```mermaid
flowchart TD
    s(["A free place to start work"]) --> read["Read beads: open beads not yet worked"]
    read --> kind{"What kind of bead?"}
    kind -->|"Bug"| bug["Not pipeline work. Left for a person to triage into an Epic, a Task or a closure"]
    kind -->|"Epic"| eReady{"Is the Epic ready: its PRD checked for completeness and accuracy, with a WSJF score?"}
    kind -->|"Task"| tReady{"Are the Tasks it depends on, by beads dependency edges, closed?"}
    kind -->|"Story"| sReady{"Are all of the Story's Tasks built?"}
    kind -->|"any other kind"| other["Not routed to a pipeline. Skipped with the reason logged, left for a person"]
    eReady -->|"no"| skip["Not started this time"]
    eReady -->|"yes"| eDeps{"Are the Epics it waits for by its tracks edges elaborated?"}
    eDeps -->|"no"| skip
    eDeps -->|"yes"| eOrder["Taken in WSJF order among the eligible Epics"]
    eOrder --> eRun(["Elaboration of the Epic - pipelines-elaboration.md"])
    tReady -->|"no"| skip
    tReady -->|"yes"| tOrder["Taken in WSJF order among the ready Tasks"]
    tOrder --> tRun(["Build of the Task - pipelines-build.md"])
    sReady -->|"no: a Task is not built"| skip
    sReady -->|"yes"| sRun(["The deploy lane of supervisor.py, run by keeper.py, deploys the Story - pipelines-deploy.md"])
    bug --> m(("merge"))
    other --> m
    skip --> m
    m --> e(["Next pick"])
```

Notes on the diagram:

- A Bug is never started by the driver. The Epic or Task a person triages it into is then
  pipeline work like any other ([requirements/pipelines.md](../requirements/pipelines.md)).
- A Story is never elaborated or built by itself: it is created with its Spec in elaboration and
  deployed once its Tasks are built (`docs/sdlc/sdlc.md`,
  [requirements/pipelines.md](../requirements/pipelines.md)).
- An Epic's readiness and its WSJF score are given, not decided here: a ready Epic's PRD has
  already been checked for completeness and accuracy, and it has its WSJF score (the owner).
- The Epic-to-Epic `tracks` edges `epicorder.py` sets decide which ready Epics may be elaborated:
  an Epic waits for the Epic that goes first, by the judgment the matrix records, on each shared
  item they both need whose architecture is not approved, so that an Epic waits for the Epic that
  builds and owns what it uses and no two Epics work at once on the same ordered shared item. Ready Epics are taken in their WSJF order behind those
  dependencies, because it puts the most value per effort first.
- A Task is ready when the Tasks it depends on (beads dependency edges) are closed, and ready Tasks
  are taken in WSJF order, because the edges carry build order and WSJF orders what is free to run.
- The elaboration lane makes sure a Task is ready; the build lane assumes every Task it receives
  is ready. The driver re-verifies nothing elaboration guarantees (that elaboration wrote the
  Task, its acceptance criteria, spec, parent Story and repository, or that its spec still
  matches), because a second check of the same fact only holds back work elaboration finished.
- A bead of any kind not routed to a pipeline is skipped with the reason logged and left for a
  person, as a Bug is, and the routing table is data that accepts new kinds, because no closed list
  of today's kinds is kept and no pipeline runs work it was not designed for.
- No pipeline is started for a bead it does not apply to. The owner: "I also do not want a
  pipeline that blindly sends everything to ever agent, whether it applies or not".

## 3. The pipelines the driver runs, and how many at once

**Subject:** the three pipelines as places the driver starts work, and the concurrency of each.
**Scope:** one run of the driver.
**Purpose:** what each pipeline runs once per, which lane starts it, and how many run at once.
**Boundary:** the inside of each pipeline is in its own document.
**Sources:** [requirements/pipelines.md](../requirements/pipelines.md), "What the pipelines are".
The owner: "keeper is what knows to deploy a story.", "we can process 20 Epics through elaboration
with out building anything." and "I need a working pipeline ... and dosn't take 2 hours to run
through a single Epic". `docs/sdlc/sdlc.md`: one Spec and one Story per repository, all beneath
the single Epic. The code: `ops/sdlc-automation/supervisor.py` (one lane per pipeline, each with
`--elaboration-concurrency`, `--build-concurrency` or `--deploy-concurrency`, 0 turning it off),
`lane.py` and `storyscope.py` (Stories of one repository build at the same time; one Task at a time uses a Story's worktree).

```mermaid
flowchart TD
    s(["The owner runs keeper.py, which runs supervisor.py"]) --> fork1(("fork"))
    fork1 --> el["Elaboration - once per ready Epic. Started by the elaboration lane of supervisor.py"]
    fork1 --> bu["Build - once per Task, on its Story's branch. Started by the build lane of supervisor.py"]
    fork1 --> de["Deploy - once per Story whose Tasks are all built. Started by the deploy lane of supervisor.py"]
    el --> elN["Epics at once: up to --elaboration-concurrency, set by the owner, 0 turns the lane off"]
    bu --> buN["Tasks at once: up to --build-concurrency, Tasks chosen by their own dependencies, one Task at a time per Story worktree"]
    de --> deN["Stories at once: up to --deploy-concurrency, one deploy of a repository at a time"]
    elN --> elOut["Stories and Tasks in beads. Needs no build: 20 Epics can be elaborated with nothing built"]
    buN --> buOut["Task built and tested on its Story's branch"]
    deN --> deOut["Story deployed to AWS dev and verified, one merged pull request, the Story closed"]
    elOut --> join1(("join: the run ends"))
    buOut --> join1
    deOut --> join1
    join1 --> e(["What the run did, reported to the owner"])
```

Notes on the diagram:

- Elaboration does not wait for the build. The owner: "we can process 20 Epics through
  elaboration with out building anything."
- The owner's time goal covers one Epic: a working pipeline that "dosn't take 2 hours to run
  through a single Epic".
- Runs on different repositories go in parallel, runs on the same repository (and the same Story
  branch) run one at a time, and the number in flight is a setting the owner can change, not a
  constant, because parallel work on different files is safe and fast and one writer per branch
  avoids conflicts.

## 4. An Epic, a Story and a Task, across the pipelines

**Subject:** the states of each kind of bead as the pipelines work it.
**Scope:** for an Epic, from its being ready to its closure; for a Story and a Task, from the
bead's creation to its closure.
**Purpose:** which pipeline moves each bead, and which states the sources name.
**Boundary:** the matrix's approved and verified flags and the arc42 `effective` and `in-review`
states are drawn in [architecture and matrix states](pipelines-architecture-states.md); they are
states of matrix content and documents, not of beads.
**Sources:** the owner: "Once it is ready, it will have already performed checks of the PRD for
completeness and accuracy, it will also have a WSJF score." `docs/sdlc/sdlc.md`: "A Spec and its
Story are created together - one Story bead per Spec, scoped to exactly one repository", and user
stories are recorded only as Beads issues. `AGENTS.md`, "Standing facts": "A Task closes when it
completes, including passing all tests. A Story or Epic is never closed because its Tasks are
closed, and an open Epic is never a condition for other work." and "History is never changed:
closed or completed issues". [requirements/pipelines.md](../requirements/pipelines.md): "A Story
whose Tasks are all built". The owner: "keeper is what knows to deploy a story." and "Once all of
the tasks for all of the stories for and Epic have been built and tested (including CI (CDK),
which means deployemen must also work), then all of the architecture and rellationships for the
Epic can be set to verified." The matrix holds no Story and no Task (the owner: "The matrix does
not include stories and tasks (it isn't a build tracker)"). For the Story's deploy and closure,
the code: `ops/sdlc-automation/selection.py` and `storydeploy.py`.

### 4.1 An Epic

```mermaid
stateDiagram-v2
    state "Ready - its PRD checked for completeness and accuracy, with a WSJF score" as eReady
    state "Being elaborated" as eElab
    state "Elaborated - Stories and Tasks in beads" as eDone
    state "Every Task of every Story built and tested, deployment working" as eBuilt
    state "Tested and signed off by a person" as eSigned
    [*] --> eReady: the Epic is ready
    eReady --> eElab: the driver starts its elaboration
    eElab --> eDone: elaboration writes the Stories and Tasks
    eElab --> eReady: the run fails or stops - section 5
    eDone --> eBuilt: the last Story of the Epic closes
    eBuilt --> eSigned: a person tests it and signs off
    eSigned --> [*]: the driver closes the Epic
```

The matrix's verified flag is not an Epic state: a deterministic step sets it on what each Story
built and tested when that Story's test passes, before its merge, because verified belongs to each
stack and component and holds for every Epic that relates to it
([requirements/matrix.md](../requirements/matrix.md), section 3.5). The Epic closes only after
a person has tested it and signed off, never because its Stories closed, because closure records
proof, not counting. An open Epic is never a condition for other work: its Stories and Tasks are
worked while it is open (`AGENTS.md`).

### 4.2 A Story

```mermaid
stateDiagram-v2
    state "Open, created with its Spec, one repository" as sOpen
    state "Its Tasks being built" as sBuild
    state "Every Task built" as sReady
    state "Being deployed by the deploy lane" as sDeploy
    state "Deployed to AWS dev and verified, one merged pull request" as sDone
    [*] --> sOpen: elaboration writes the Spec and the Story together
    sOpen --> sBuild: the first of its Tasks is started
    sBuild --> sReady: its last Task closes
    sReady --> sDeploy: the deploy lane of supervisor.py, run by keeper.py, deploys the Story
    sDeploy --> sReady: the deploy fails or stops - section 5
    sDeploy --> sDone: the deploy is verified
    sDone --> [*]: the deploy lane closes the Story
```

A Story closes when its pull request has merged and its deploy is verified working, and never
because its Tasks are closed (`AGENTS.md`), because closure records proof, not counting.

### 4.3 A Task

```mermaid
stateDiagram-v2
    state "Open, created under its Story with its build contract" as tOpen
    state "Ready" as tReady
    state "Being built" as tBuild
    state "Closed - built and all tests passing" as tClosed
    [*] --> tOpen: elaboration writes the Task
    tOpen --> tReady: the Tasks it depends on are closed
    tReady --> tBuild: the driver starts its build
    tBuild --> tReady: the run fails or stops - section 5
    tBuild --> tClosed: it completes, including passing all tests, and the driver closes it
    tClosed --> [*]
```

The driver writes every bead state change, deterministically from each run's result; agents write
content, not states, because a state is a fact the run's contract reports, so code sets it the same
way every time. A closed bead is never reopened or changed: history is never changed
(`AGENTS.md`).

## 5. When a pipeline run fails or stops

**Subject:** what happens to a bead's work when its run fails or is stopped.
**Scope:** one run of one pipeline for one bead.
**Purpose:** that work already done is kept and reused, that a failed run is visible to the owner,
and that the next real run makes progress.
**Boundary:** how a failed deploy is fixed inside the deploy pipeline is in
[deploy](pipelines-deploy.md); a defect a build finds is fixed in that run
([requirements/pipelines.md](../requirements/pipelines.md): "A build that finds a defect fixes it
in that run."); how `keeper.py` relaunches `supervisor.py` is section 1.
**Sources:** the code: `ops/sdlc-automation/failures.py`, `requeue.py`, `itemtiming.py`.
`docs/sdlc/sdlc.md`, "Documents Are Written to Disk as They're Produced": documents
are "written to disk by the agent that produces them", and "A rerun of an Epic reuses every phase
whose recorded inputs are unchanged instead of restarting from step 1." `AGENTS.md`: "A pipeline
run is long and expensive, so a successful run must make real project progress.", and of the
tooling: "The owner verifies it by running the pipeline: it works or it does not, and when it does
not, adapt and correct." The owner: "I only ever run `keeper.py`.", "Your default is
fault-intolerant. I need more fault-tolerance for the pipeline, and need more trust." and "I can't
afford to constantly refact the pipelines evey 2 weeks." Values known only at deploy time: "We
don't want to stop because of that. We need to make sure some of that is accommodated and handled
at run time (deploy time)."

```mermaid
flowchart TD
    s(["A pipeline run for one bead"]) --> work["Each step records its result before the next starts"]
    work --> res{"How did the run end?"}
    res -->|"completed"| done(["The bead moves on - section 4"])
    res -->|"failed"| kindF{"Is the cause transient: a rate limit, the network, a timed-out session?"}
    res -->|"stopped: by the owner, or the machine stopped"| kept
    kindF -->|"yes"| retry["Retried with exponential backoff and jitter, up to a bounded number of attempts"]
    kindF -->|"no: a failure of the work itself"| release["Backed off: 300 s, doubling, at most 6 h, with its cause recorded and reported to the owner"]
    retry --> again{"Did a retry complete?"}
    again -->|"yes"| done
    again -->|"no: attempts spent"| release
    release --> others["Other beads keep running; the bead is dispatched again after its backoff, resuming at the failed step"]
    others --> s
    others --> kept["The steps already done stay recorded"]
    kept --> fixT{"Is the cause in the pipeline tooling?"}
    fixT -->|"yes"| adapt["The tooling is adapted and corrected"]
    fixT -->|"no"| m(("merge"))
    adapt --> m
    m --> owner["The owner runs keeper.py again"]
    owner --> resume["The rerun starts at the first step not done and reuses every finished step whose inputs are unchanged"]
    resume --> s
```

Notes on the diagram:

- Transient failures (rate limits, network, a timed-out session) retry with exponential backoff
  and jitter up to a bounded number of attempts; a failure of the work itself is never excluded
  for the rest of the supervisor's run: the bead is backed off (300 s, doubling, at most 21 600 s,
  cleared by an `ok` handback or `failure_requeued`) and dispatched again, and the run resumes at
  the failed step keeping every earlier output. Other beads keep running, because one failing bead
  must not stop the rest. A repeat lane stop (the same failure signature on three items in a row)
  pauses that lane for 1 800 s, then it dispatches again. A known lane-wide cause stops its lane at
  the first item it hits, until the supervisor restarts (`systemic.lane_wide_cause`): the flow fails
  to load, a handback states the contract's lane-wide cause (`LANE_WIDE_CAUSE`: plugin code that
  fails to load, `regression.py` crashing or reporting nothing, `ATW_DEPLOY_ENV` unset for a synth
  check, the deploy's template check unable to run, a step journal or driver contract that cannot be
  read or drifted), `bd` cannot be executed, git or GitHub authentication fails, or a required tool
  is missing.
- No check stops a bead. Each check of elaboration, build and the driver gets bounded correction
  attempts; after them the bead continues and the problem is recorded as a finding in
  `<artifacts>/<owner Epic>/findings.jsonl` (the plugin's `orchestrator/core/findings.py`, the
  driver's `findingrecord.py` and its `finding_recorded` ledger event). The finding kinds and the
  line are defined once, in the plugin's `skills/pipeline-contracts/scripts/finding_contract.py`,
  which the driver loads from the installed plugin. A finding addressed to
  another Epic never counts against the Epic that found it. The one exception is a Task's tests: a
  Task closes only when they pass.
- A `done` Epic is never dispatched for elaboration and nothing sets it back; no Story is
  specified again and no journal is set back by the pipeline. Only the owner's
  `elabmark.py --start-at` sets a journal back.
- Every step of every pipeline (elaboration, build and deploy) records its result before the next
  starts, and a rerun starts at the first step not done and reuses every finished step whose inputs
  are unchanged, because a halt never forces finished work to be redone (`docs/sdlc/sdlc.md`).
- Only the owner starts the next run, by running `keeper.py`. `keeper.py` relaunches
  `supervisor.py` within a run (section 1); no session or agent starts either program
  (`AGENTS.md`).
- A value known only at deploy time, such as the region or environment, is not a failure: it is
  handled at deploy time (the owner).
- The account usage limit is not a failure of any bead. A handback stopped by it pauses the bead,
  and the driver holds every lane: it dispatches no new work while the hold stands. Only evidence
  that the account serves again lifts the hold: a handback of a dispatch started after the hold,
  a session's rate-limit event after the hold reporting the account allowed, or the plugin's
  account-wall probe (`WALL_PROBE_COMMAND` of the driver-surface contract) answering allowed. While
  the limit's reported reset is ahead the driver runs the probe at a fixed interval, so a limit
  lifted early resumes the pipeline; a restart keeps the hold.
- A failure record clears itself: an item's open failure records and its failed workflow attempts
  clear when the item next succeeds, when it is held with no failure, when it is re-queued, or when
  a later dispatch of it supersedes the failed attempt. The dashboard lists only the open attempts and counts the cleared ones.
- An item whose latest handback failed (classified item or pipeline-code defect) under an older
  plugin version is re-queued once when the supervisor starts (`requeue.py`, event
  `failure_requeued`): its repeat streak, retry backoff, failure records and refusal hold end, so
  the new version gets one dispatch of it. It is re-queued at most once per plugin version.
- Duration is measured, not reconstructed: the done `elaboration_state` event carries
  `activeSeconds`, `wallSeconds`, `dispatches`, `restarts` and `phaseSeconds` for the item's current
  cycle (`itemtiming.py`: its events since its last done, mark or re-queue; each dispatch, a resumed
  one included, counts from its start to its handback). The dashboard shows the median active
  elaboration time over the measured Epics.
- A problem only the elaboration lane corrects (a missing dependency, missing work, wrong
  text, a missing release Task or an unfinished repository) is one correction record,
  `.claude/workflow-runs/corrections/<id>.json` (`correction-request.schema.json`). Only
  `orchestrator/core/corrections.py` writes it: every change is made under one lock and
  replaces the file in one move, and every read checks the schema and that the record's parts agree.
  Finding a problem again adds its Task and evidence to the same record.
- A record gets one attempt for each set of relevant inputs: its need, its waiting Tasks' content
  (not their priority, scores, notes or claim) and blockers, the Tasks it names, the specification,
  authority and design files, and each matrix entry's owner Task, repository and approved mark. No
  other bead, evidence or later waiting Task is one. Every attempt stays in the record, so a restart
  forgets none. An interrupted attempt is the same attempt when it goes on. A failed record runs
  again only on inputs no attempt worked from or left behind, or once after a supervisor start. A
  Task that starts waiting after a result exists gets only its dependency.
- `orchestrator/core/correction_owner.py` chooses the Epic that owns a record. A missing dependency
  belongs to its consumer's Epic, and a missing release Task to the first producing Task's. A
  repository to finish, and a matrix problem of an Epic's architecture (an `architecture` record),
  belong to the Epic the record names. Wrong text
  belongs to the Epic whose working folder, filed specification folder or TRD holds the file.
  Otherwise the record's matrix entries decide: the Epic of their owner Tasks (the most entries,
  then the earliest owner Task, then the lowest id), else, of the Epics that reach one, the one a
  `drives` relationship with basis `owns` names, then the highest WSJF, then the lowest id. An Epic
  that is closed or not yet ready to elaborate owns nothing, and neither does no Epic: the first
  waiting Task's Epic that can own the record then does. An Epic being elaborated stays the owner.
- The driver (`correctionitems.py`) asks the plugin's `correction_items.py` which records have
  something to run when a record file changes, and otherwise every 300 s. A done Epic with such
  records is one ordinary item of the elaboration lane. It ranks as the highest-ranked of that Epic
  and the waiting Tasks' Epics. Records of an Epic that is ready or being elaborated wait for that
  elaboration. A correction stopped for spending without progress fails the attempt that was
  running and holds nothing else. Every supervisor start releases each failed record once.
- A record whose every waiting Task is gone from the tracker (not found in the whole listing the
  driver read, closed beads included; a failed `bd` read gives no listing and judges nothing), and
  that no Epic can own, is defunct: `correction_items.py select` removes its file under the
  records' lock, unless an attempt is unfinished. It is neither a row nor a problem, so nothing
  waits for it and no error is reported for it.
- The dashboard calls each one a specification correction (`correctionview.py`). It lists every
  record with its kind, output, Tasks and state, and shows a running one at its own journal's step.
- `atw-preflight` fails on a correction record that cannot be read and checks each correction's
  journal against the correction steps, so the keeper launches nothing until they pass.

## 6. Where beads and the matrix are read

**Subject:** which store the driver and the pipelines it starts read and write.
**Scope:** one run of the driver.
**Purpose:** that the driver works from beads, that the pipelines read the matrix at their steps,
and that no Story or Task is written to the matrix.
**Boundary:** each pipeline's reads and writes are drawn in its own document.
**Sources:** `docs/sdlc/sdlc.md`: Stories and Tasks live only in beads, and "Documents are handed
between agents as paths recorded on the owning Beads issue (Epic or Story), never as content."
The owner: "The matrix does not include stories and tasks (it isn't a build tracker), and it
doesn't care about what has actually been deployed.", "Regarding the matrix: It's entire purpose is
to mintain a mapping (a matrix) between things to every step of every pipeline doesn't need to
research and scan or rediscover what pertains the task that step is performing.", "arc42 is both
input and out. The matrix is both input and output." and "Once all of the tasks for all of the
stories for and Epic have been built and tested ... then all of the architecture and
rellationships for the Epic can be set to verified." For the reads and writes of `keeper.py` and
`supervisor.py`, the code: `ops/sdlc-automation/keeper.py`, `supervisor.py`, `selection.py` (ready
Epics, their WSJF scores and the Epics each waits for, read from beads) and `storydeploy.py` (the
Story closed).

```mermaid
sequenceDiagram
    autonumber
    participant K as keeper.py
    participant S as supervisor.py - its three lanes
    participant EL as Elaboration
    participant BU as Build
    participant DE as Deploy
    participant V as Verified step, deterministic
    box Stores
        participant BD as beads
        participant MX as matrix
        participant A42 as arc42 (vault)
    end

    K->>S: runs supervisor.py
    S->>BD: ready Epics, their WSJF scores and the Epics each waits for
    S->>EL: an Epic, with the paths on its bead
    EL->>MX: what is known for the Epic, at every step
    EL->>A42: effective documents
    EL-)MX: the Epic's entries and relationships, then approved
    EL-)BD: Stories and Tasks, with the paths of their documents
    S->>BD: ready Tasks
    S->>BU: a Task
    BU->>BD: the Task and its build contract
    BU->>MX: the ids the Task states
    BU-->>S: the Task built and all tests passing
    S-)BD: the Task closed
    S->>BD: Stories whose Tasks are all built
    S->>DE: a Story
    DE->>BD: the Story and its Tasks
    DE->>MX: the stacks and resources its Tasks state
    DE-->>S: deploy verified working, CI checks passing
    V-)MX: what the Story built and tested set verified
    DE-->>S: pull request merged, a separate step after the test
    S-)BD: the Story closed
    Note over BD,MX: no Story, no Task and nothing about what is deployed is written to the matrix
```

Notes on the diagram:

- The driver chooses work from beads. The matrix is read by the pipelines' steps, because its
  purpose is that each step does not "research and scan or rediscover what pertains the task that
  step is performing" (the owner).
- The elaboration lane reads, from beads, the ready Epics, their WSJF scores and the Epics each
  waits for by its `tracks` edges (section 2). Those dependencies order shared work; neither
  approval nor verified marks affect eligibility.
- `keeper.py` reads and writes no bead itself: it runs `supervisor.py`, whose lanes do.
- The driver writes each bead state from the run's result, and the pipelines write content, because
  code sets a state the same way every time (section 4).
- A deterministic step at Story completion records verified on its completed architecture
  items and features whose full realization is complete. Unfinished contributing Stories
  leave an item unverified; reused verified architecture retains its mark.
