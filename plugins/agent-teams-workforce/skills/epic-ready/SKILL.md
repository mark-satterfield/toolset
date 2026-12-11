---
name: epic-ready
description: Readiness gate for one EPIC — decides whether it is dispatchable to elaboration. An Epic is ready when its PRD resolves and its beads status is ready or in_progress, and nothing else. It never demands acceptance criteria and never demands a repository scope, because an Epic carries neither. Triggers on /epic-ready or "is this epic ready to elaborate", "can this PRD be dispatched".
---

# Epic Ready — Dispatchability Gate

Decide whether ONE Epic can be dispatched to elaboration. That is the whole job.

**An Epic is not a Task, and this judgment demands nothing a Task carries.** An Epic is a
container paired with a PRD. It carries no acceptance
criteria, it carries no repository — a PRD may span several, and which repositories it
lands in is ruled by `repo-scoping` during the run this gate is deciding whether to start.
A gate that demands either of those off an Epic rules not-ready forever, on every Epic,
and nothing a person can write on the bead would ever clear it.

So this skill demands exactly two things, and adds nothing to them.

## The two conditions

1. **The PRD resolves.** The matrix holds the pairing of an Epic and its PRD, in one
   place: the `epic` entry's `prd.path`. `atw-matrix epic <id>` returns it as `prd`. The
   PRD resolves when that command returns a `prd` path. An Epic the matrix holds no entry
   for, or an entry with no `prd`, is unresolved and reports `Ready: FALSE`. No label on
   the bead, no line in a PRD file and no resemblance of titles pairs an Epic with a PRD.

2. **The Epic's beads status is `ready` or `in_progress`.** The Epic statuses and what each
   means are defined once, in the blueprint's `requirements/pipelines.md`, "Statuses, and the
   owner's acceptance". Ruling on each:
   - **`open`** → not released to the pipeline. Not ready.
   - **`ready`** → Ready.
   - **`in_progress`** → a run started and did not finish. **Ready**: an Epic stays a candidate
     across failed runs, and nothing here consults how many there have been.
   - **`done`** → its Stories and Tasks are the workable items now. Not ready. Only the owner
     sets a done Epic back to `ready`.
   - **`closed`** → the owner has accepted it. Not ready.

Nothing else is consulted. Not child counts, not whether Stories or Tasks already exist,
not the Epic's age, not its history.

This gate answers a person's question. What decides whether an Epic IS elaborated is the
pipeline's driver and `prd-to-spec`'s own start. The driver selects an Epic only when the status
rule above holds, the Epic is scored, its PRD resolves and every Epic it depends on is `done`. The
start of a dispatch (`elaboration.start`) refuses an Epic that is `done` (`epic-done`), and one
that is not an Epic or whose status is neither `ready` nor `in_progress` (`not-an-open-epic`).

## Result

Every invocation, for every outcome, rules on the five fields below and nothing else. When the
caller supplies a response schema, the schema carries them. When it does not, respond with
**exactly** this block: no preamble, no summary, no commentary before or after it.

```
Ready: [TRUE / FALSE]
Epic: [id or title]
PRD: [path / "unresolved"]
Status: [<the Epic's beads status>]
Reason: [one line — why, whichever way it went]
```

- `Ready: TRUE` only when both conditions hold. Otherwise `FALSE`, and `Reason` names the
  one that failed (the PRD first, if both did).
- No such Epic in the tracker, or the bead is not an Epic → `Ready: FALSE`, `Reason` says
  which. A Task or a Story sent here is a caller defect: say so and rule nothing.
- A `bd` call that errors, or an `atw-matrix` call that fails for any reason other than
  holding no entry for the Epic → `Ready: FALSE` with the error in `Reason`.

## This gate writes nothing

No status, no metadata, no comments, no labels, and nothing in the matrix. It reads and it rules.
The Epic's status is set by `prd-to-spec` (`in_progress` at its start, `done` when its Tasks are
written) and by the owner (`ready` when a new PRD is finished, or to elaborate a done Epic again,
which resumes from its persisted artifacts rather than starting over); setting it from a readiness
check would let a gate claim progress no run made.

## Recipes

**The Epic's type and status:**
```
atw-bd show <id> --json --readonly \
  | jq -r 'if type=="array" then .[0] else (.issue // .) end
           | "type=\(.issue_type//"")\nstatus=\(.status//"")"'
```

**The Epic's PRD** — the path, relative to the vault root, or empty:
```
"${CLAUDE_PLUGIN_ROOT}/bin/atw-matrix" epic <id> | jq -r '.prd // ""'
```

A path → that is the PRD. Empty, or the command exits with `the matrix holds no entry
epic:<id>` → unresolved. A read needs no role.
