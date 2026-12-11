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
performed checks of the PRD for completeness and accuracy, it will also have a WSJF score.",
the SkillSpoke repository's root `AGENTS.md` ("Code quality"), the vault's `docs/sdlc/sdlc.md`, and
[requirements/pipelines.md](../requirements/pipelines.md), which states who runs the pipelines and
which statuses they set.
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
[requirements/pipelines.md](../requirements/pipelines.md), "Who runs the pipelines"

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
                    DL-)BD: the Story's status set to deployed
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
  Story whose Tasks are built and sets the Story bead's status to `deployed`.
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
- No session and no agent runs either program, and none rehearses a run
  ([requirements/pipelines.md](../requirements/pipelines.md), "Who runs the pipelines"). A run is
  the test of the pipeline, so each run is drawn as doing real work.
- The owner sets each Epic's dependencies and WSJF values before `keeper.py` runs; nothing the
  driver starts runs a dependency assessment or WSJF scoring (the same section).
- The Anthropic account wall (spend limit, credit, login, API key) is the one thing the pipelines
  ask the owner to clear; nothing else holds an item for a person, the owner's acceptance included
  (section 4).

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
    kind -->|"Epic"| eReady{"Is the Epic's beads status ready or in_progress?"}
    kind -->|"Task"| tReady{"Are the Tasks it depends on, by beads dependency edges, built or closed?"}
    kind -->|"Story"| sReady{"Are all of the Story's Tasks built?"}
    kind -->|"any other kind"| other["Not routed to a pipeline. Skipped with the reason logged, left for a person"]
    eReady -->|"no"| skip["Not started this time"]
    eReady -->|"yes"| eDeps{"Is every Epic it waits for by its tracks edges done?"}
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
- A Task is ready when each Task it depends on (beads dependency edges) is `built` or closed, and
  ready Tasks are taken in WSJF order, because the edges carry build order and WSJF orders what is
  free to run. The order is section 2.1.
- The elaboration lane makes sure a Task is ready; the build lane assumes every Task it receives
  is ready. The driver re-verifies nothing elaboration guarantees (that elaboration wrote the
  Task, its acceptance criteria, spec, parent Story and repository, or that its spec still
  matches), because a second check of the same fact only holds back work elaboration finished.
- A bead of any kind not routed to a pipeline is skipped with the reason logged and left for a
  person, as a Bug is, and the routing table is data that accepts new kinds, because no closed list
  of today's kinds is kept and no pipeline runs work it was not designed for.
- No pipeline is started for a bead it does not apply to. The owner: "I also do not want a
  pipeline that blindly sends everything to ever agent, whether it applies or not".

### 2.1 The order among ready work

Work is ranked by the WSJF of its Epic first, then by its own WSJF, with started work breaking
ties (an in-progress bead, or a Task whose step journal holds a `build:` step: elaboration writes
every Task's journal, so only a build step shows that its build began,
`journalprogress.build_begun`), then creation time, then the bead id (`ordering.rank`). An Epic's
WSJF for ranking, for itself and for the Tasks under it, is the higher of its own WSJF and the
highest WSJF among the open Epics it blocks, directly or through other Epics (each Epic's unmet
blockers, `elabstate.unmet_blockers`; a dependency cycle is walked once). The decision names the
Epic it ranks for (`blocks`). A Story deploy of shared infrastructure (a repository other
repositories' stacks depend on) ranks before all of this. A correction ranks as the
highest-ranked of its owner Epic and the open Epics of its waiting Tasks (`stands_for`). Because a
done Epic usually ranks above the Epics still waiting for elaboration, corrections hold at most half
of the elaboration lane's slots (at least one) while an Epic's elaboration is selectable; with
none selectable they take any free slot (`selection.shared_elaboration`).

Before an item is dispatched its waits are checked by script, at no token cost: a Task is
selected only when every Task it depends on is `built` or closed, no hold of it stands
(`buildstop.held`), and its Epic's elaboration is done; an Epic only when its blocker Epics are
done. A Story is considered for deployment only when it has at least one Task and every Task of it
is `built` or closed (`storyscope.deployable`), whatever the open Story's status, checked before
any deploy step, `cdk` command or agent runs; a Story with no Task is never deployed.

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
    deN --> deOut["Story deployed to AWS dev and verified, one merged pull request, the Story set deployed"]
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
stories are recorded only as Beads issues. The SkillSpoke repository's root `AGENTS.md`, "Standing
facts": "History is never changed: closed or completed issues".
[requirements/pipelines.md](../requirements/pipelines.md), "Statuses, and the owner's acceptance",
and "A Story whose Tasks are all built". The owner: "keeper is what knows to deploy a story." and "Once all of
the tasks for all of the stories for and Epic have been built and tested (including CI (CDK),
which means deployemen must also work), then all of the architecture and rellationships for the
Epic can be set to verified." The matrix holds no Story and no Task (the owner: "The matrix does
not include stories and tasks (it isn't a build tracker)"). For the Story's deploy and closure,
the code: `ops/sdlc-automation/selection.py` and `storydeploy.py`.

### 4.1 An Epic

```mermaid
stateDiagram-v2
    state "open - not released to the pipeline" as eOpen
    state "ready - its PRD checked for completeness and accuracy, with a WSJF score" as eReady
    state "in_progress - being elaborated" as eElab
    state "done - Stories and Tasks in beads" as eDone
    state "Every Task of every Story built and tested, deployment working" as eBuilt
    state "Tested and signed off by the owner" as eSigned
    [*] --> eOpen
    eOpen --> eReady: the owner sets the status ready
    eReady --> eElab: the driver starts its elaboration and sets the status in_progress
    eElab --> eElab: the run fails or stops and is dispatched again - section 5
    eElab --> eDone: elaboration writes the Stories and Tasks and sets the status done
    eDone --> eReady: the owner sets the status ready to elaborate it again
    eDone --> eBuilt: the last Story of the Epic is deployed
    eBuilt --> eSigned: the owner tests it and signs off
    eSigned --> [*]: the owner closes the Epic
```

The matrix's verified flag is not an Epic state: a deterministic step sets it on what each Story
built and tested when that Story's test passes, before its merge, because verified belongs to each
stack and component and holds for every Epic that relates to it
([requirements/matrix.md](../requirements/matrix.md), section 3.5). The Epic closes only after
the owner has tested it and signed off, never because its Stories or Tasks closed, because closure
records acceptance, not counting. An Epic's closure is never a condition for other work: its Stories
and Tasks are worked while it is `done`. The statuses are defined once, in
[requirements/pipelines.md](../requirements/pipelines.md), "Statuses, and the owner's acceptance".

### 4.2 A Story

```mermaid
stateDiagram-v2
    state "Open, created with its Spec, one repository" as sOpen
    state "Its Tasks being built" as sBuild
    state "Every Task built" as sReady
    state "Being deployed by the deploy lane" as sDeploy
    state "Deployed - status deployed: deployed to AWS dev and verified, one merged pull request" as sDone
    state "Closed by the owner on acceptance" as sClosed
    [*] --> sOpen: elaboration writes the Spec and the Story together
    sOpen --> sBuild: the first of its Tasks is started
    sBuild --> sReady: its last Task is set built
    sReady --> sDeploy: the deploy lane of supervisor.py, run by keeper.py, deploys the Story
    sDeploy --> sReady: the deploy fails or stops - section 5
    sDeploy --> sDone: the deploy is verified and its pull request merged; the deploy lane sets the status deployed
    sDone --> sClosed: the owner accepts the Story
    sClosed --> [*]
```

The deploy lane sets a Story `deployed` when its pull request has merged and its deploy is verified
working, because both are proof. `deployed` satisfies anything that waits for the Story to deploy.
Only the owner closes a Story, on acceptance, and never because its Tasks are closed.

### 4.3 A Task

```mermaid
stateDiagram-v2
    state "Open, created under its Story with its build contract" as tOpen
    state "Ready" as tReady
    state "Being built" as tBuild
    state "Built - status built, all tests passing" as tBuilt
    state "Closed by the owner on acceptance" as tClosed
    [*] --> tOpen: elaboration writes the Task
    tOpen --> tReady: each Task it depends on is built or closed
    tReady --> tBuild: the driver starts its build
    tBuild --> tReady: the run fails or stops - section 5
    tBuild --> tBuilt: it completes, including passing all tests, and the driver sets it built
    tBuilt --> tClosed: the owner accepts the Task after user acceptance testing
    tClosed --> [*]
```

`built` unblocks the Tasks that depend on the Task and counts toward its Story's deploy. A release
Task is set `built` only with the proof of its publication ([build](pipelines-build.md),
"Releasing a package"). Nothing in the pipelines closes a Task, and nothing refuses the owner's
close of one.

The driver writes every pipeline state change (in progress, `built`, `deployed`), deterministically
from each run's result; agents write content, not states, because a state is a fact the run's
contract reports, so code sets it the same way every time. The owner's acceptance holds no work: no
pipeline waits for a close. A closed bead is never reopened or changed: history is never changed
(the SkillSpoke repository's root `AGENTS.md`, "Standing facts").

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

- No check stops a bead. Each check of elaboration, build and the driver gets bounded correction
  attempts; after them the bead continues and the problem is recorded as a finding in
  `<artifacts>/<owner Epic>/findings.jsonl` (the plugin's `orchestrator/core/findings.py`, the
  driver's `findingrecord.py` and its `finding_recorded` ledger event). The finding kinds and the
  line are defined once, in the plugin's `skills/pipeline-contracts/scripts/finding_contract.py`,
  which the driver loads from the installed plugin. A finding addressed to
  another Epic never counts against the Epic that found it. The one exception is a Task's tests: a
  Task is set `built` only when they pass. A finding is one JSON line (`at`, `owner`, `from`,
  `source`, `stage`, `kind`, `detail`, `evidence`) appended under an exclusive lock, with the ledger
  event `finding_recorded`; the plugin's findings also reach the ledger as its `note warning` phase
  events.
- Retries, backoff, lane stops, the account limit, re-queueing at a start, holds and waits are
  section 5.1.
- Every step of every pipeline (elaboration, build and deploy) records its result before the next
  starts, and a rerun starts at the first step not done and reuses every finished step whose inputs
  are unchanged, because a halt never forces finished work to be redone (`docs/sdlc/sdlc.md`).
- Only the owner starts the next run, by running `keeper.py`. `keeper.py` relaunches
  `supervisor.py` within a run (section 1); no session or agent starts either program
  (`AGENTS.md`).
- A value known only at deploy time, such as the region or environment, is not a failure: it is
  handled at deploy time (the owner).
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
  Task that starts waiting after a result exists gets only its dependency. A dependency on the
  record's producers that would close a dependency cycle, whether the producers were found or
  written by the attempt, is resolved by re-splitting the loop's work before the dependency is
  written (`correction_loops.py`, planned by `correction.apply`), so the cycle never fails the attempt.
- `orchestrator/core/correction_owner.py` chooses the Epic that owns a record. A missing dependency
  belongs to its consumer's Epic, and a missing release Task to the first producing Task's. A
  repository to finish, and a matrix problem of an Epic's architecture (an `architecture` record),
  belong to the Epic the record names. Wrong text
  belongs to the Epic whose working folder, filed specification folder or TRD holds the file.
  Otherwise the record's matrix entries decide: the Epic of their owner Tasks (the most entries,
  then the earliest owner Task, then the lowest id), else, of the Epics that reach one, the one a
  `drives` relationship with basis `owns` names, then the highest WSJF, then the lowest id. An Epic
  whose status is `open` or `closed` owns nothing, and neither does no Epic: the first
  waiting Task's Epic that can own the record then does. An Epic being elaborated stays the owner.
- The driver (`correctionitems.py`) asks the plugin's `correction_items.py` which records have
  something to run when a record file changes, and otherwise every 300 s. A done Epic with such
  records is one ordinary item of the elaboration lane. It ranks as the highest-ranked of that Epic
  and the waiting Tasks' Epics, and corrections share the lane's slots with Epics' elaboration
  (section 2.1). Records of an Epic that is ready or being elaborated wait for that
  elaboration. A record whose repository the `polyrepo` configuration's `exclude.names` puts out of
  scope is no row: it holds no slot and its file stays as it is. A correction stopped for spending without progress fails the attempt that was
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

### 5.1 Retries, holds and waits

These rules govern `supervisor.py` and `keeper.py` in `ops/sdlc-automation`.

Retry when there is a reasonable expectation that the retry will succeed. Don't retry when there isn't.

- **Reasonable:** the next attempt carries clarified instructions or specific feedback on what was missing
  and how to correct it; contention or a collision that clears with time (`bd`/Dolt locks and timeouts, git
  locks), retried with backoff; the owner's handling of Anthropic API and quota errors; the owner's start
  of the supervisor after it stopped, for any reason (below); the keeper's relaunch of a supervisor that
  stopped itself, within the limits of the self-stop rule (below).
- **Not reasonable:** running the same step again at once with nothing changed. A failed item is
  therefore backed off before it is dispatched again (below), and its step corrects its existing output
  with the recorded defect instead of writing it again. This rule governs a running supervisor; it never
  carries across a stop and a start.
- Transient retries with backoff and quota pauses remain supported, as does feedback-driven content
  correction inside a step.
- Failed-run self-healing is not supported: do not dispatch incident responders or agents to edit the
  running pipeline.
- A lane stops only when the error is likely to affect most of the items after it as well. Otherwise
  a failure costs only its item.
  - **Known lane-wide causes stop the lane at once, until the supervisor restarts:** the flow fails to
    load (an import or syntax error in the plugin code), a handback states the plugin contract's
    lane-wide cause (`lane_wide_cause`: `ATW_DEPLOY_ENV` is unset for a synth check, the deploy's
    template check cannot run, a step journal or driver contract cannot be read or drifted), bead access is down (`bd` cannot be executed), git or GitHub
    authentication fails, or a required tool is missing. An Anthropic quota wall pauses every lane
    instead and resumes.
  - **Everything else costs only that item, and the item is never excluded:** a failed handback, a
    dispatch that raised, an item's lane failure, an unrecorded build lifecycle
    write and a built Task left unlanded back the item off and dispatch it again; the plugin resumes its
    step journal at the failed step and keeps every earlier output. The item backoff is 300 s for the first
    item failure in a row, doubling per failure up to 21 600 s (6 h) (`repeatfail.item_backoff_seconds`,
    counted per item and composite from the ledger by `repeatfail.item_failures`); it is recorded as
    `repeat_backoff`, and it ends with a successful handback or `failure_requeued`, which every
    supervisor start records for a backed-off item (below). A failed handback that repeats the item's
    previous failure of the same composite exactly (`repeatfail.failure_signature`: the step and the
    failing-test or finding set when the headline states one, as a spent correction round's
    "failing tests: <ids>" or "findings: <ids>" does; otherwise the step, the cause and the headline's
    words, with times, commit and run identifiers and counts removed) is not backed off: nothing changed that a timer could change, so the lane holds it until its tracker facts change
    (`refusal_hold`, `repeatfail.item_repeated`), and every supervisor start releases it. A transient failure keeps its own backoff (30 s doubling to 1 800 s).
  - **A Task is set `built` only when its tests pass.** A suite still failing after its correction rounds is a
    failed handback; the item backs off and the next dispatch gives the implementer a fresh allowance of
    rounds with the failing evidence.
  - **No gate stops an item.** A check whose bounded corrections are spent records a finding (section 5)
    and the item continues; nothing fails, parks, or waits for an owner decision.
  - **The same failure on different items pauses the lane:** the same step with the same cause (the
    failure signature: classification, cause, step, exception type and the error's own words, with the
    item, session and time identifiers removed) on 3 different items in a row in one lane pauses that
    lane for `systemic.REPEAT_PAUSE_SECONDS` (1 800 s). Its running items finish; when the pause has
    passed its streak starts again and it dispatches again. The supervisor records the pause as a lane
    `run_stopped` with `resumeAt`, and the dashboard shows it until then. Any success in the lane, or any
    other failure, starts the count again. A failure that states nothing beyond its step and cause never
    counts.
  - **A failure tied to no item stops every lane:** the supervisor, the keeper and the lane scheduler. A
    failure of shared machinery (the ledger, `bd`, the supervisor's own bead writes) raised while the
    supervisor acts for one Epic or Task is that item's failure: the item backs off, and the same failure
    on 3 items in a row pauses the lane as above.
  - **A stop marker the supervisor did not set ends the run.** The plugin's orchestrator only reads the
    run-wide stop marker (`ATW_STOP_FILE`); a failed item costs only itself. The dispatch drivers set the
    marker when they lose a session's output (`orchestrated.Events.pump`, and `headless` when its capture
    or its handling of a session fails), so running sessions finish their current step, and the
    driver-surface contract lets any process that inherits the variable request the same drain. A
    dispatched item's failure the supervisor records while such a marker stands is the handback that came
    with it: it stops the run, and the `run_stopped` record carries its classification, cause and error,
    `stopMarker` (that the supervisor did not set the marker) and `stopItem` (that item). When every
    running item has handed back and none brought a failure, the marker itself is the recorded cause
    (`UnrequestedStopMarker`, no `stopItem`). The supervisor's own marker (an owner signal, a requested
    restart, its own run stop) and the keeper's (set only after its diagnostic is written) are never
    counted. While the marker stands no lane selects work, and a slot refusal is printed and recorded
    (`next_work` wait) with its own reason (`slotpool.REFUSALS`).
  - A lane stopped by a lane-wide cause lets its running items finish while the other lanes keep running;
    the stop lasts until the supervisor ends. When the supervisor stops itself (a lane or the whole run
    stopped, or it refused to start), the keeper relaunches it after `keeper.SELF_STOP_BACKOFF_SECONDS`
    (300 s, `RetryPolicy.self_stop_backoff`) only when every cause the launch stopped on clears with time:
    the cause of each `run_stopped` stop it recorded, else the cause of its `run_died`, is one of the
    transient causes of the plugin's handback contract (`TRANSIENT_CAUSES` in
    `orchestrator/core/handback_contract.py`, read through `failurecause.is_transient`); the Anthropic
    account limit is handled as a pause (above). Any other cause, a pipeline code defect or a setup failure
    among them, or a stop that recorded no cause, gives no reason to expect a relaunch to succeed: the
    keeper stays stopped and records `keeper_stopped` with outcome `self-stop-needs-owner`, the causes and
    the stop's signature (the signature of each `run_stopped` stop the launch recorded, else its exit code
    and `run_died` headline), which the dashboard shows as the run's ending. The owner corrects the cause and restarts; that restart is the change. A stop by the owner (a
    signal to the keeper or the supervisor, exit 78) is final; the keeper never relaunches it. The
    dashboard shows each backed-off item with its step and cause, and each stopped or paused lane with its
    cause, its signature and the items it hit.
- **Spend without progress stops the item.** `runbudget.DispatchSpend` adds up the step events of each
  orchestrated dispatch in weighted units (`costsidecar.weighted_of`: input + 5 × output + 1.25 × cache
  write + 0.1 × cache read, each token kind at its price relative to an input token). Progress is a step
  finished for the first time in the dispatch: an outermost step that finishes, or a step inside one
  whose agent or script has not yet finished in that outermost step (a step loop plans new child steps
  of the same agents round after round). When a dispatch spends more than `runbudget.NO_PROGRESS_LIMIT`
  (25 000 000 units, set from the measured spans) since its last progress, the driver stops its
  orchestrator and sessions, records a `spend-without-progress` finding on the plugin's code: it names the
  outermost step and the last agent as the agent-teams-workforce step loop that must change, the spend, and
  as evidence the dispatch's output and the step journal; and it hands back `budget-exhausted`: no failure and no backoff. The lane holds
  the item until its tracker facts change (`refusal_hold`), and every supervisor start releases it.
  Progress is counted for each journal, so in a correction dispatch the same step of a second record's
  journal is progress. Overspending there fails only the attempt that was running
  (`correctionitems.overspent`): its Epic is not held, and its other records are dispatched again. Only when
  no attempt was running, or the plugin could not be asked, is the item held as above. The
  limit is read at step boundaries, when a step event reports its tokens. The dashboard shows each
  running item's spend in its current dispatch.
- **The account limit pauses; it is never a failure.** A handback stopped by the Anthropic usage limit
  or an API outage pauses its item (it resumes its session from its last persisted step) and trips the
  quota hold (`breaker.BreakerState`). While the hold stands no lane dispatches new work. The hold lifts
  only on evidence, later than its latest trip, that the account serves: a handback of a dispatch started
  after the trip that completed or failed on its own work, a session stream of the item whose latest
  rate-limit event after the trip is allowed (`accountprobe.served_after`), or the plugin's account-wall
  probe answering allowed (`accountprobe.probe`, the driver-surface contract's `WALL_PROBE_COMMAND`). A
  handback of a session dispatched before the trip never lifts it. While the limit's reported reset is
  ahead a lane runs the probe every `QUOTA_EARLY_PROBE` seconds (and at the reset), so a limit lifted early
  resumes the pipeline; with no reported reset the probe backs off from `QUOTA_PROBE_INITIAL` to
  `QUOTA_PROBE_MAX`. Rejected renews the hold with the reported reset; every probe writes `quota_probed`.
  A restarted supervisor rebuilds the hold the ledger leaves standing (`breaker.restored`) and probes at
  once. When a probe is due, and how long the keeper waits before it relaunches a paused supervisor,
  follow the wall clock, so a time reached while the Mac sleeps has passed when it wakes. Process
  timeouts stay on the monotonic clock. The dashboard shows paused items as paused for the account limit, never as unresolved errors.
- **Failure records keep the whole error.** A failure record (`failures.py`) holds the step, the command, its
  exit code and the command's complete output, or an exception's complete text and traceback, with no
  character or line limit, as does an orchestrator step failure's message. Its cause is the line a known pattern names (a stated cause, a failed CDK deployment or early
  validation, a command exit, an error line), else the output's last lines in full; never a placeholder. The
  dashboard shows the cause, wrapped, with the complete output beside it.
- **Failure records clear themselves.** An item's open failure records, and its failed workflow
  attempts on the dashboard, clear when the item next succeeds, when it is held with no failure or waits on its release pull request, when it
  is re-queued at supervisor start, or when a later dispatch of it supersedes the failed attempt; the
  dashboard lists only the open attempts and counts the cleared ones.
- **Every start re-queues every held item.** A stop followed by a start, whoever starts the supervisor
  (the owner or `keeper.py`), is a reasonable expectation that the next attempt succeeds, so the
  supervisor starts as if every error were fixed. Before any lane runs (`requeue.py`), each open item
  that something keeps from dispatch is re-queued: a failed latest handback, a retry backoff still
  standing, an open failure record, a refusal hold, or a `stopped-until-changed` record. Its
  `failure_requeued` ends its repeat streaks, its item failure count and its retry backoff and clears
  its failure records; its refusal holds are released and its record in `state/build-stopped/` or
  `state/deploy-stopped/` is removed. The plugin version plays no part. An item paused for the Anthropic
  account limit keeps its pause (above). Work that was in flight when the run stopped (a dispatch with
  no handback, or one the stop ended) is reported as unfinished, its stranded claim is returned to open,
  and it is dispatched again when next picked; the plugin's step journal starts its `running` step again
  from the beginning, resuming the step's agent session, and keeps every step already done.
- **Timing is measured on the events.** When the driver reads an Epic's beads status as `done` after a
  successful elaboration, it writes the ledger's `elaboration_state` event, a history record of that
  status change, with `elaborationState: "done"` and `activeSeconds`, `wallSeconds`, `dispatches`,
  `restarts`, `respecRestarts` and `phaseSeconds` for the Epic's current cycle (`itemtiming.py`: its events since its last done or owner's mark, or a park, unpark or upstream
  defect the ledger holds). Active time is each dispatch, a resumed one included, from its start
  to its handback. The dashboard's elaboration lane shows the median active elaboration time over the
  measured Epics.
- Runtime healing tiers have no meaning; do not emit or display them. Repository tier 1/tier 2 governance
  is a separate development policy.
- Work that already succeeded is never redone. A `done` Epic is not dispatched for elaboration again
  until the owner sets its status back to `ready` (the elaboration lane selects only Epics whose status is
  `ready` or `in_progress`, and the plugin refuses a `done` Epic as `epic-done`), and nothing in the pipeline
  sets an Epic, Story or Task journal back or re-specifies a Story. A plugin version change or a change to
  the step plan never creates a new journal for an item that has one and never sets a done step back. A
  Task's build owns its steps: its journal records only the steps that ran and the steps a result added,
  and the plugin adds each up-front build step from its current plan as the build reaches it, so a change
  to the build's steps needs no journal migration. The dashboard's "X of Y steps done" for a Task counts
  the up-front steps still to come among Y (`journalprogress`, through the plugin's
  `pipeline_steps.coming`). No
  agent runs twice on the same inputs: the plugin records, beside each accepted agent output, the
  fingerprint of the request the step was given and the content of the files and folders it reads (not the
  agent definition, its output contract or the plugin version), and an agent step planned again for any cause (in the same dispatch, a later dispatch, or after a
  supervisor restart or keeper relaunch) is recorded from that output with no agent while the fingerprint
  is unchanged (the plugin's `orchestrator/core/input_fingerprint.py`). A step re-runs only when an input
  changed or it failed in its own work. A correction keeps this rule: it adds only missing work or corrects
  only wrong text, from a journal of its own, and the Task's build goes on from the same step.
- **Stories are independent.** A Story has no dependencies and nothing waits for one. Tasks are chosen by
  their own dependencies, their Epic and their rank (`selection.select_build`), and Stories of one
  repository build at the same time, each in its own worktree. One Task at a time uses a Story's worktree:
  a fill takes one Task per Story, a Story that a live execution owns (or owns a Task of) offers none
  (`storyscope.busy_stories`), and the plugin holds the worktree's lock for the whole dispatch. The deploy
  fix and the built-version comparison hold the same lock; a lock another process holds is a transient failure. A producer
  holds a Task until the producer Task is `built` or closed, and a producer whose output must be deployed
  never does: its tests run at the Story's deployment. A `built` or closed producer's commit in the same
  repository is brought into the dependent
  Task's worktree by the plugin's `build:integrate`, which brings in finished Tasks' work only and parks
  another Task's uncommitted work instead of committing it. Where a producer's commit also holds an open
  Task's work, the dependent Task waits for that Task too (`stopped-until-changed`), whatever the state
  of any Story. A dependency added to a started Task takes effect at its next safe point, the commit at the
  latest. Where finished work proves to need an open Task's work and no dependency says so, the build
  records the missing dependency in `.claude/workflow-runs/corrections/` and waits for that Task; only the
  elaboration lane writes dependencies.
- **A waiting Story is never printed `ok`.** The deploy lane prints a Story handed back waiting (for its
  repository's deploy lock, SSM parameters, exports, a correction, a producer's fix or its pull request) as
  `WAITING (held until ...; not counted as a failure)`, and one stopped until its inputs change as
  `STOPPED (held until ...; not counted as a failure)`, the way the build lane prints a held item
  (`storydeploy.WAIT_MARKS`, `lane._held_mark`).
- **A Task whose step would end the same way again is held, never backed off.** The plugin hands it back
  `stopped-until-changed`, no failure, with a `hold` that names its worktree. The hold takes no build slot.
  The Task keeps its bead, journal, branch and uncommitted work, and a started Task ranks first among equal
  scores (`nextwork._in_progress`). These holds end when the worktree or a ref they name changes, and a
  finding names what prevents the step:
  - *Commit hooks.* The plugin stages the hooks' own fixes, hands the hook findings once to
    `lint-finding-fixer` and commits again. When the hooks reject that commit too and the fixer reported
    that the approved specification requires the rejected code, the plugin records a `wrong-spec`
    correction for the elaboration lane to correct that text, and the Task waits for it with `holdInputs`
    (below) and then builds and commits again against the corrected text. Otherwise it commits nothing and
    holds the Task (`commit-hook-rejected`). Loosening a rule or the checks' configuration is never a
    resolution. A hook that could not run (`.code-checks/run.py` exit 3, a missing hook program, or
    pre-commit's own error) found nothing: the plugin repairs the worktree's environment and commits again,
    and when the same hooks still cannot run in that dispatch the item fails and is backed off. An
    uncommitted change to a tracked `.pre-commit-config.yaml` makes pre-commit refuse every commit and is
    tooling no fixer may change, so it holds the Task at once, with no fixer.
  - *An unresolved merge conflict, or a package still behind its proved version*, after its one session
    (`prerequisite-carried`).
  - *A release* whose version must be reported instead of chosen, whose checks still fail after one
    correction, or whose publication proved nothing twice on the same inputs (`release-held`).

  A Task that waits for a correction or for other Tasks, or whose suite fails for a cause it cannot change,
  also hands back `holdInputs`. That hold ends only when one of these changes: the Task's content; its
  blockers, or whether one is `built` or closed; whether another Task it waits for is `built` or closed; a specification file;
  what a correction record means for this Task (whether it is settled, and its part of the result); or the
  Task's own work in the worktree, which is its uncommitted changes, parked or not, and the branch's commits
  of the Task and its `built` or closed producers; and, for a Task waiting for SSM parameters, their state ([build](pipelines-build.md)).
  An unrelated bead, a priority or claim change, a record that fails and another Task's edits or commits
  there do not end it. The handback's `fingerprint` of the first five
  was read before the build decided to hold, so a change made since then ends the hold.

  A repository whose creation is unfinished is finished by the elaboration lane, never by a build or a
  deployment. It has one correction record of the kind `repository`, with one attempt for each set of inputs
  and one more at each supervisor start. A failed creation is a `correction-failed` finding. A Task of that
  repository is held with `holdInputs` before its worktree exists, until the record is done. Its hold names
  the path the worktree will have.

  The build lane keeps each hold in `state/build-stopped/` (`buildstop.py`) and does not select the Task
  while nothing it names changed. One call of the plugin's `build_hold.py` reads every hold with
  `holdInputs`, without taking a worktree's lock; a hold that cannot be read stands. Once something changes,
  or the supervisor starts, the Task can be dispatched again when its dependencies are `built` or closed, and its step runs
  again. After a start that is one dispatch: a Task still waiting is held again.
- Errors are caught where they happen and recorded with a structured cause, never swallowed.
- Only the owner sets a bead's step journal back, through `elabmark.py --start-at`; the command line is
  in `ops/sdlc-automation/AGENTS.md`. Only the owner sets an Epic's status back to elaborate it again,
  with `bd update <id> --status ready`, which leaves its step journal as it is.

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
Story set `deployed`).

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
    S-)BD: the Task's status set to built
    S->>BD: Stories whose Tasks are all built
    S->>DE: a Story
    DE->>BD: the Story and its Tasks
    DE->>MX: the stacks and resources its Tasks state
    DE-->>S: deploy verified working, CI checks passing
    V-)MX: what the Story built and tested set verified
    DE-->>S: pull request merged, a separate step after the test
    S-)BD: the Story's status set to deployed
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
