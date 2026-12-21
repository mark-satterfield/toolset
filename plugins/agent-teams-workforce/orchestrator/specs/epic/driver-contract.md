# Driver contract for the Epic pipeline (elaboration lane)

The rules the plugin and the SDLC process hold alike (a `done` Epic is not elaborated again until
the owner sets its status back to `ready`, a failed item is backed off and started again, a Task is
set `built` only when its tests pass, and no check stops an item or a lane) are the blueprint's
driver design, sections 2, 5 and 5.1
([pipelines-driver.md](../../../blueprint/design/pipelines-driver.md)). This contract states the
exact data the SDLC process (`ops/sdlc-automation` in the control repository, `<sdlc>`) and the
item process `run.py prd-to-spec` exchange.

### Findings

A finding is a comment on the bead it is addressed to, written by the plugin's
`orchestrator/core/findings.py` through `atw.beads.comment`: `finding:<kind> <detail>` (the detail
on one line), then a line each for `stage:`, `from:` (the bead whose run found it, when that is
another bead) and every `evidence:`. A bead holds the same finding once. The kinds are
`finding_contract.FindingKind`: `matrix-problem`,
`architecture-check-carried`, `output-schema-carried`, `trd-carried`, `span-problem`,
`task-decomposition-carried`, `done-rule-carried`, `ownership-race`,
`contract-finding`, `producer-missing`, `completion-cycle`, `prerequisite-unscheduled`,
`regression-carried`, `prerequisite-carried`, `respec-request-converted`,
`producer-epic-unordered`, `deploy-stopped`, `commit-hook-rejected`, `release-held`,
`repository-creation-failed`, `dependency-cycle`, `spend-without-progress` and `tooling-finding` (a repository's hooks, checks or
their configuration need a tier 2 change: the build records it once per Task, and the
Task that found it fails or continues as its step says), `check-rejected` (a failing lint or hooks check
whose correction rounds no longer reduce its findings, listed one by one), `roster-finding` (a selection
that named no specialist after it was asked for at least one: the attempt fails, and the Task is retried
after the failure backoff) and `rounds-without-progress` (a build correction round that left the same failing tests or
findings, or more: the attempt fails, and the Task is retried after the failure backoff). Each finding is also a WARNING line in
the item's log. A handback has no
upstream-defect stage.


**Where each contract is defined.** This file describes behaviour at the boundary and names the
constants of each contract; it never restates a contract's keys, fields or allowed values. The
one place of each:

| Contract | Defined only in |
|---|---|
| Driver surface: the environment variables, the session's denied tools, the termination grace and the rate-limit event | the pipeline-contracts skill, `<plugin>/skills/pipeline-contracts/SKILL.md` (`schemas/driver-surface.schema.json`, generated `scripts/driver_surface_types.py`); the SDLC process reads the variable names through `atw.env`; the plugin imports no module of the control repository |
| The arguments a flow reads and the `run.py` command line | `<orch>/core/item_args.py` (`KEYS`, `item_arguments`, built from the bead and the `ATW_*` environment) and `<orch>/run.py` (`<flow> --bead <id> --handback <path>`) |
| The item events on stdout (`log`, `step`, `cost`, `rate-limit`) and the handback the SDLC process reads | `<plugin>/lib/atw/contracts.py`; the orchestrator's own events map onto them in `<orch>/core/events.py` `ItemEventSink` |
| The orchestrator's handback document, its failure, refusal and artifact report, its class, stage and cause vocabularies, and the `prd-to-spec` phase list | `<orch>/core/handback_contract.py` |
| Build and deploy step kinds and up-front plans | `<plugin>/skills/pipeline-contracts/schemas/pipeline-steps.json`, read through `<orch>/core/pipeline_steps.py` |
| Step keys and completion records | `<plugin>/lib/atw/beads/completion.py` |
| Bead metadata keys, the `run_*` keys included | `<plugin>/skills/beads-contract/schemas/bead-metadata.schema.json`, generated `scripts/bead_metadata.py` |

`<arch>` below is the architecture directory, the one the driver surface's `ARCH_PATH_ENV` names.

## 1. Purpose

`prd-to-spec` is one of the flows `run.py` runs (`FLOWS`). The elaboration lane of the SDLC process
claims an Epic, starts `run.py prd-to-spec --bead <Epic> --handback <path>` as the item process,
reads its item events as they come, reads the handback when it exits, and settles the Epic's bead
from the handback's outcome.

## 2. Selection facts the SDLC process decides before it starts an item

- Candidate (`<sdlc>/lanes.py` `elaboration_candidates`): bead type `epic`, beads status `ready`,
  in scope (`<sdlc>/scope.py`: labelled `mvp:<SKILLSPOKE_CURRENT_MVP>`, no `hold`), with no `hold`
  label, no `run_waiting` of `pull-request` and no `run_not_before` still ahead
  (`<sdlc>/selection.py`). Ranked by `elaboration_rank` (blueprint
  [pipelines-driver.md](../../../blueprint/design/pipelines-driver.md) section 2.1).
- The Epic's PRD is its `prd_path` key; `item_args.item_arguments` refuses an Epic that records
  none (§3).
- The Epic's beads status is the one record of its elaboration; the statuses are defined in the
  blueprint's [requirements/pipelines.md](../../../blueprint/requirements/pipelines.md), "Statuses,
  and the owner's acceptance". The orchestrator writes no status: the SDLC process's claim sets
  `in_progress`, and its settling of the item's `advanced` outcome sets `done`. The owner sets
  `ready`, with `bd update <id> --status ready`.

## 3. What the item process reads

`run.py prd-to-spec --bead <Epic> --handback <path>` builds its arguments with
`<orch>/core/item_args.py` `item_arguments`; no arguments file exists. Where each value comes from:

| Key (`KEYS`) | Source |
|---|---|
| `KEY_PRD` | the Epic's `prd_path` key, a path in the vault (`ATW_DOCS_ROOT`), and the Epic title |
| `KEY_EPIC` | the Epic bead |
| `KEY_BEADS_REPO_PATH` | `ATW_CONTROL_REPO` |
| `KEY_ARCH_PATH` | `ATW_ARCH_PATH`, when set |
| `KEY_DESIGN_SYSTEM` | `ATW_DESIGN_PACKAGES_DIR` and the `CUSTOMIZABLE_DESIGN_SYSTEM_MOCKS_DIR` and `_SHELLS_DIR` variables, when set |
| `KEY_TRD_PATH` | `<prd folder>/../trds/<prd stem>-trd.md`, only when the PRD sits in a folder named `prds` |
| `KEY_EXECUTION_ID` | `ATW_EXECUTION_START`; the current time when run by hand |

The item process is started by `<sdlc>/item_runner.py` from `$SKILLSPOKE_ATW_PLUGIN_SOURCE/orchestrator/run.py`
with the lane's environment (every `ATW_*` variable the plugin reads, and `TMPDIR` set to the item's
scratch folder `<sdlc>/state/scratch/<bead>/`). The item is stopped when it writes no event for the
SDLC process's `--item-idle-timeout`.

## 4. What the SDLC process reads back

- **Item events** on stdout, one JSON object per line (`lib/atw/contracts.py`): a `step` event names
  the phase and step `now.json` shows, a `cost` event adds to the attempt's cost, a `rate-limit`
  event pauses every lane until its reset time, and a `log` line goes to the run log
  (`<sdlc>/logs/<execution start>.log`).
- **The handback** at the `--handback` path, the slim one of `lib/atw/contracts.py`, which
  `<sdlc>/outcome.py` `from_handback` turns into an `Outcome` (`advanced`, `again`, `failed` or
  `paused`, with its cause, reason, stage, message, pull-request URL, reset time and retry delay).
  An exit with no valid handback settles as `again` with cause `no-handback`.
- **Settling** is one `bd update` of the bead while the slot's actor holds it: the status, the
  `run_*` keys and the failure fingerprint (`<sdlc>/outcome.py` `settle_change`; the table is
  pipelines-driver.md section 5.1). Findings are bead comments the item process wrote itself.

## 5. Cost

Each agent session the item process starts is measured from its transcript, and the item process
emits one `cost` event for it. The SDLC process sums them for the attempt and adds the sum to the
bead's `run_cost_usd` when it settles the bead.

## 6. How an elaboration run differs from a build or deploy run

It does not: all three lanes start `run.py` with their flow (`prd-to-spec`, `task-to-deploy`,
`story-deploy`), read the same item events and settle from the same handback. Only the lane's
candidate query, its success status (`done`, `built`, `deployed`) and its exclusive key differ.

## 7. Session-runner rules every Epic flow cites

**Section 2 guard (hard limit, CONTEXT 6).** Every agent session of an elaboration run runs inside
one guard, which the session runner applies (`<orch>/core/constraints.py` `Section2Guard`,
`<orch>/DESIGN.md` section 7.3). No flow keeps a copy of its own. The guard is shared by every
orchestrator process and keeps its state under `$ATW_STATE_DIR/section2-guard/`, one folder per
architecture root.

1. Before a session, when no session of any run is live: `archstate.snapshot_constraints(<arch>,
   keep=True)`: the digest of `<arch>/arc42/02-architecture-constraints/`, its git status, whether
   it exists, and a kept copy, with the vault's `HEAD` commit. A session that starts while another
   is live shares that snapshot.
2. After a session ends, whatever its outcome: snapshot again and compare.
3. A difference that is the owner's committed work (clean git status, new commits that touch
   section 2, none with a `Pipeline-Run:` trailer) is accepted: the snapshot is taken again.
4. Any other difference in digest, existence or git status: the changed folder is copied aside,
   `archstate.restore_constraints(<arch>, kept)` restores section 2, the run's live sessions are
   stopped, and the step fails at stage `constraints-written`, cause `OTHER_CAUSE`.
5. A snapshot or restore that itself fails fails the step at stage `constraints-written`, cause
   `OTHER_CAUSE`; a guard lock that is not acquired in time fails it with `CONTENTION_CAUSE`.

It stops wrong output nothing later catches: every agent with Write or Edit (the polyrepo-steward,
the solutions architect and the agents it starts, `architecture-maintainer`, `trd-author`, the
spec authors, `task-decomposer`, `task-dependency-mapper`) can write anywhere, and no later step
re-reads section 2.

**Step record.** What a done step produced is its completion record, and the bead's `run_progress`
marks it done; an attempt begins at the first step not done
([pipelines-driver.md](../../../blueprint/design/pipelines-driver.md) section 6). Nothing else
records what a step produced or decides whether it runs again: there is no file beside an output,
no input hash and no freshness check.

## 8. Requirements that apply

- **7.18 Entry point.** The owner starts the pipeline only with `sdlc.py`; its elaboration lane is
  the only door into `prd-to-spec`. No plugin command starts it.
- **7.6 and 7.17 at the boundary.** The lane's "Elaboration done" read (the Epic's status `done`)
  means Stories, Tasks, Task edges and Task WSJF scores all exist; the Epic's own WSJF is not
  rewritten by elaboration.
- **7.12 Dashboard truth.** "Running" only from the SDLC process's `ItemRunner` holding the item
  process (`state/now.json`). A phase or step name shown comes only from a `step` event the item
  process wrote (no inferred phases), and no counter is shown that the records cannot compute.
- **7.4 Structured causes.** The item process sets the cause (a `*_CAUSE` constant of
  `handback_contract.py`) from the session's structured result (exit status, stream events),
  exception types and script JSON fields, and the SDLC process reads it from the handback; no cause
  is classified by matching error text.
- **7.9 Who gets asked what.** No elaboration step asks a person for anything. The
  `architecture-decider` rules on every matter itself. The solutions architect's specialist
  recommendations are `recommendation:` comments on the Epic, written once by the architect step;
  they are never a human action and never count as a failure. Every failure carries its cause and
  its classification, and no failure stops a lane.
- **7.9 at the build boundary.** The elaboration lane makes sure a Task is ready; the build lane
  assumes every Task it receives is ready. Neither the build lane's candidate query nor
  `task-to-deploy` re-checks what elaboration guarantees (that elaboration wrote the Task, that it
  has acceptance criteria, a spec, a parent Story and a repository, or that its spec still
  matches): a Task is a build candidate when `bd ready` lists it under an in-scope Epic that is
  `done` or `closed`. The build verifies its own work (tests, lint, quality gates, deploy
  verification) and its run-time environment.
- **7.2** Only the owner runs the pipeline ([requirements/pipelines.md](../../../blueprint/requirements/pipelines.md), "Who runs the pipelines").
- **7.8** Selection filters stay in the SDLC process (`scope.py`, `lanes.py`, `selection.py`, section 2),
  and only there, so `prd-to-spec` does not repeat them.

## 9. Open items

See QUESTIONS.md
