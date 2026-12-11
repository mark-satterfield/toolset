# The pipelines: overview

How the SDLC pipelines of the `agent-teams-workforce` plugin and the driver in
`ops/sdlc-automation` fit together, drawn as diagrams of what the owner wants. What the pipelines
must do, and why, is in [requirements/pipelines.md](../requirements/pipelines.md) and
[requirements/matrix.md](../requirements/matrix.md). This document is the parent of the focused
diagram documents listed below; each of them links back here.

Every pipeline starts at a ready Epic: its PRD has been checked for completeness and accuracy and
has a WSJF score. The owner: "Your scope does not require you to think about anything prior to an
Epic (PRD) becoming ready."

## How to read these documents

Every diagram shows a pipeline as the owner wants it. The sources, in order: the owner's own words
(quoted with their qualifiers), the blueprint's requirements documents, the vault's
`docs/sdlc/sdlc.md`, and the SkillSpoke repository's root `AGENTS.md` (project settings) and
`.claude/rules/git-conventions.md` (how any pull request is opened and merged). These documents are
the one home of how the pipelines behave; every other file links here instead of restating it. For `keeper.py` and `supervisor.py`, which already exist,
the code in `ops/sdlc-automation` is the source. Where the owner has not said what is wanted, the step is
drawn as an open question and listed at the end of its document with a recommendation. Questions
Q1 to Q16 are the owner's questions from the elaboration plan.

Each document has its own legend. The common notation:

| Notation | Meaning |
|---|---|
| `A ->> B` (sequence) | A calls or starts B |
| `B -->> A` (sequence) | B returns its result to A |
| `A -) Store` (sequence) | A writes to a store; nothing is returned |
| `{...?}` with labelled edges (activity) | A decision and its guards |
| "fork" / "join", "merge" (activity) | Concurrent work and where it ends; alternative paths rejoining |
| `[*]` and labelled transitions (state machine) | Initial state; event [guard] / effect |
| "open - Qn" | Not decided by the owner; every branch shown is an option, not a decision |
| arc42 (vault), detailed architecture (vault), matrix, beads, vault, git / GitHub, AWS dev | The stores, named the same in every document. "Detailed architecture (vault)" is the architecture and design under the vault's `docs/tech/architecture/` outside `arc42/` |

## The documents

| Document | What it draws |
|---|---|
| [pipelines-driver.md](pipelines-driver.md) | `keeper.py`, which the owner runs, the `supervisor.py` it runs, and how beads reach each pipeline |
| [pipelines-elaboration.md](pipelines-elaboration.md) | Elaboration of one Epic: architecture at every level, the TRD, the specs, task decomposition |
| [pipelines-architecture-states.md](pipelines-architecture-states.md) | arc42 `effective` / `in-review`, matrix approved / verified, versions across Epics |
| [pipelines-build.md](pipelines-build.md) | The build of one Task: test first, implement, refactor, integration, quality gates |
| [pipelines-deploy.md](pipelines-deploy.md) | The deploy of one Story, the fix of a failed deploy, the pull request, and verification |

## The pipelines end to end

**Subject:** every SDLC pipeline, from where the owner starts it to deployed, verified work.
**Scope:** one ready Epic, its Stories and its Tasks.
**Purpose:** what the owner starts, the order of the pipelines, what each takes in and produces,
and which document draws it.
**Boundary:** the inside of each pipeline is in its own document.
**Sources:** the owner: "I never run supervisor directly. I only ever run `keeper.py`." and "keeper
is what knows to deploy a story."; the code of `keeper.py` (it launches `supervisor.py` and relaunches it
after a transient failure) and `supervisor.py` (it runs the elaboration, build and deploy lanes).
[requirements/pipelines.md](../requirements/pipelines.md): one
elaboration per Epic, one build per Task, one deploy per Story. The vault's `docs/sdlc/sdlc.md`: one Spec
and one Story per repository. The owner on
verification: "Once all of the tasks for all of the stories for and Epic have been built and tested
(including CI (CDK), which means deployemen must also work), then all of the architecture and
rellationships for the Epic can be set to verified." and "we can process 20 Epics through
elaboration with out building anything."

```mermaid
flowchart TD
    owner(["Owner"]) -->|"runs, the only entry point"| keeper["keeper.py - holds the campaign lease, keeps the supervisor running, relaunches it after a transient failure"]
    keeper -->|"launches as a child process"| sup["supervisor.py - runs the three lanes"]
    sup --> fork0(("fork: three lanes, each with its own concurrency"))
    fork0 -->|"elaboration lane"| ready(["A ready Epic: PRD checked for completeness and accuracy, with a WSJF score"])
    ready --> elab["Elaboration, once per Epic - pipelines-elaboration.md"]
    elab -->|"approved architecture and design, TRD, Specs, Stories and Tasks"| fork1(("fork: each Task"))
    fork0 -->|"build lane"| build
    fork1 --> build["Build, once per Task - pipelines-build.md"]
    build -->|"code and tests on the Story's branch, whole suite passing, the Task set built"| join1(("join: every Task of the Story built"))
    join1 --> deploy["Deploy, once per Story - pipelines-deploy.md"]
    fork0 -->|"deploy lane"| deploy
    deploy -->|"deployed to AWS dev and tested, CI checks and CDK deployment test passing"| ver["What the Story built and tested set verified in the matrix"]
    ver --> merged(["The Story's pull request merged, a separate step after the test; the Story set deployed"])
```

Notes on the diagram:

- `keeper.py`, `supervisor.py`, its lanes and the order Epics and Tasks are taken in are drawn in
  [pipelines-driver.md](pipelines-driver.md).
- A Bug is not pipeline work; a person triages it into an Epic, a Task or a closure
  ([requirements/pipelines.md](../requirements/pipelines.md), "Bugs").
- The pipelines set a Task `built` and a Story `deployed`; only the owner closes a Task or a Story,
  on acceptance, and no pipeline waits for that close
  ([requirements/pipelines.md](../requirements/pipelines.md), "Statuses, and the owner's
  acceptance").
- Verified is set per Story when its test passes, on what it built and tested; it waits for no
  other Story and for no merge, because verified belongs to each stack and component, not to an
  Epic ([requirements/matrix.md](../requirements/matrix.md), section 3.5).
- An agent whose definition grants `Agent` or `Workflow` may start subagents and workflows when
  its work needs them, choosing the plugin's own agents from the `find-specialists` catalog
  ([requirements/pipelines.md](../requirements/pipelines.md), "Agents may start agents";
  `skills/subagent-contract/SKILL.md`, "Starting subagents and workflows"). No agent elaboration
  starts grants either: the scripts start every agent elaboration needs, so its session carries
  no agent listing, only its own agent's MCP servers, and only the skills its definition names
  (`orchestrator/DESIGN.md`, section 5.2).
- Each agent output has one home for its shape: the schema the orchestrator or the workflow
  checks it against. The agent definition, and the skill that states the output, point at that
  schema (file and `$defs` entry) with the rule to write exactly that shape and no other fields,
  and say only what goes in each field. `skills/artifact-handoff/agent-outputs.json` pairs each
  file output with its agents, its schema and the code that makes the pairing, and
  `scripts/check-agent-output-formats.mjs` checks every pairing, the structured-output schemas
  the workflows dispatch included, and that every session an orchestrator flow validates is
  paired, in the pre-commit hook, so a mismatch fails the commit. A text names an output field
  only in backticks, so a field named in plain words, or an invented one, fails the check too. A request's answer, which any
  catalog agent may write, carries its schema and the rule in the session's brief. An answer
  written to an earlier contract by a session of an earlier definition sends its writer's step to
  run again when the architect's Decide step reads it
  ([requirements/pipelines.md](../requirements/pipelines.md), "Choosing specialists takes reasoning, and every agent has a reason to be used", the paragraph on contracts).
- Each rule a deterministic checker enforces beyond an output's shape has one instruction home
  too, the agent definition, skill or schema that tells the producing agent the rule.
  `skills/artifact-handoff/checker-rules.json` registers every checker (the functions an
  orchestrator flow hands an AgentLaunch as `validate`, the script steps that send an output back
  for correction, and the script modes a workflow runs on an agent's output) with each rule it
  enforces, the text of the code that enforces it and the text of the home that states it, and
  each reader of saved state with the schema of its writer. `scripts/check-contract-conformance.mjs`
  checks, in the pre-commit hook, that the code holds each rule, the home states it, every
  producing agent reaches the home, every message a checker writes is a registered rule, every
  checker in the code is registered, and every reader reads only what its writer's schema
  defines, so a checker that refuses what its producer was never told fails the commit, at every
  stage, run or not.

## Where the stores are read and written

**Subject:** which pipeline reads and writes which store.
**Scope:** all pipelines.
**Purpose:** a map from each store to the pipelines that touch it.
**Boundary:** the detail of each read and write is in the pipeline's own document.
**Sources:** the owner: "arc42 is both input and out. The matrix is both input and output.", "The
matrix does not include stories and tasks (it isn't a build tracker), and it doesn't care about what
has actually been deployed.", "Regarding the matrix: It's entire purpose is to mintain a mapping (a
matrix) between things to every step of every pipeline doesn't need to research and scan or
rediscover what pertains the task that step is performing." The vault's `docs/sdlc/sdlc.md`: PRD,
TRD and Spec files live in the vault; the owner: detailed architecture lives under the vault's
`docs/tech/architecture/` outside `arc42/`; Stories live only in beads. `git-conventions.md`: tier 1 work
in a worktree, one pull request through `skillspoke-pr`, merged automatically.

```mermaid
flowchart LR
    subgraph P["Pipelines"]
        EL["Elaboration"]
        BU["Build"]
        DE["Deploy and verification"]
    end
    subgraph S["Stores"]
        V[("vault: PRD, TRD, Spec files")]
        A42[("arc42 (vault)")]
        DA[("detailed architecture (vault)")]
        MX[("matrix")]
        BD[("beads")]
        G[("git / GitHub")]
        AWS[("AWS dev")]
    end
    EL -->|"reads PRD, writes TRD and Specs"| V
    EL -->|"reads and writes documents, in-review then effective"| A42
    EL -->|"reads and writes detailed architecture and design"| DA
    EL -->|"reads, adds, corrects, sets approved"| MX
    EL -->|"writes Stories and Tasks"| BD
    BU -->|"reads the Task"| BD
    BU -->|"reads the Spec"| V
    BU -->|"reads the full architecture and design of the component"| A42
    BU -->|"reads the detailed design of the component"| DA
    BU -->|"reads the ids the Task states"| MX
    BU -->|"commits on the Story's branch in its worktree"| G
    DE -->|"deploys and tests"| AWS
    DE -->|"pushes, one pull request, auto-merge"| G
    DE -->|"sets verified on what the Story built once its test passes"| MX
    DE -->|"Story state"| BD
```

A deterministic step sets verified on what a Story built and tested when the Story's test passes,
before and apart from its merge ([pipelines-architecture-states.md](pipelines-architecture-states.md),
section 3).

### Every vault write is committed and pushed by the step that wrote it

Every file in the `skillspoke-docs` vault that a pipeline step writes is committed and pushed by
that step, before the step is done, 100% of the time. The step names exactly the paths it wrote to
`scripts/portfolio/vaultgit.py` `commit_paths`, which stages only those paths (one that exists or
that git tracks; a deleted one is committed as deleted), commits them on the vault's `main` with
the `Pipeline-Run:` trailer, and pushes; a rejected push is rebased onto `origin/main`
(`--autostash`) and pushed again, and a git command another process blocks with the index lock
waits for the lock file to go, checking every 2 seconds within a total budget of
`ATW_GIT_LOCK_WAIT` seconds (default 120), and runs again (`archgit.run_git`). A lock no live git
process can hold is removed once and the command runs again: the one a command of this process
left when it outlived its timeout and was killed, and one older than the longest a git command may
run. A git command may run `ATW_GIT_TIMEOUT` seconds (default 120), a commit, with its hooks,
`ATW_GIT_COMMIT_TIMEOUT` (default 600). Another session's uncommitted edits elsewhere in the vault stay out
of the commit. A commit or push that still fails fails the step; when the correction lane's commit
fails on the index lock or on a git command that did not answer, the failure's cause is
`contention`, which clears with time and costs the correction record no attempt
(`correction_apply._commit`). The writers:

| Step | What it writes | Where the commit is made |
|---|---|---|
| Elaboration: each `architecture-maintainer` step | the arc42 and detailed documents its result and request name, set `in-review` | the step that accepts its result (`architecture.maintainer`, after `_sync`) |
| Elaboration: promotion | the documents set `effective`, and the review log | `architecture_promotion.promote` |
| Driver: filing after the Epic's status is `done` | the TRD and the Spec documents | `lane._file_artifacts`, through `artifactio.commit_in_vault` |
| Deploy: built-version comparison | the in-review views under `built/<element>/` | `built_version._accept_comparison` |
| Deploy: built-version correction | the effective documents the maintainer corrected | `built_version._accept_correction` |
| Deploy: built-version approval | the documents `arch-approve` set effective | `built_version._approve` |
| Deploy: built-version removal | the matched built views it deletes | `archstate.remove_built` (`depscore.py arch-built-remove`) |

The `filing-clerk` agent commits and pushes what it files itself.

## Repository Beads integration

`polyrepo beads-setup` creates databases with `bd bootstrap`, which does not install Git hooks. Immediately before its existing `bd doctor --fix --yes` call, `_beads_converge` sets `doctor.suppress.git-hooks`, `doctor.suppress.pending-migrations` and `doctor.suppress.hooks-path` to `true` with `bd config set` and requires each command to succeed. Doctor filters the three hook warnings before automatic repairs. Other doctor repairs, quality hooks, GitNexus hooks and `refs/dolt/data` synchronization keep their existing paths. Fleet database setup never uses `bd init`; upstream supports `--skip-hooks` for that command.

A repository whose `core.hooksPath` is relative (for example `.beads/hooks`, which is ignored and so absent from a linked worktree) would run no commit hook in a Story worktree. `gitutils.py provision` therefore gives every worktree it creates or reuses the primary tree's hook folder: when the two resolve differently it sets `extensions.worktreeConfig` on the repository and the absolute primary hook folder as the worktree's own `core.hooksPath`, so every build commit runs the repository's own hooks.

Before automatic doctor repairs, nonfixing `bd doctor --json` must return a valid, nonempty checks list. Exit 1 with unrelated findings still permits their repairs. Any remaining non-ok Git Hooks, Pending Migrations or Hooks Path check stops repair, including unsuppressible broken-marker errors. In Beads v1.3.4 Pending Migrations covers only Git hook migration.
