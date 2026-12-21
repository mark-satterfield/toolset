# Routing a bead to elaboration

Code: the SDLC process in the control repository's `ops/sdlc-automation` (`<sdlc>`):
`<sdlc>/lanes.py` (`elaboration_candidates`, `elaboration_rank`), `<sdlc>/scope.py` and
`<sdlc>/selection.py`. The policy is `<plugin>/workflows/ROUTING.md`; the behaviour is the
blueprint's [pipelines-driver.md](../../../blueprint/design/pipelines-driver.md), section 2.

**Entry.** The only entry into the Epic pipeline is the elaboration lane of the SDLC process, which
the owner starts with `sdlc.py` (CONTEXT 7.18). No plugin command or workflow starts `prd-to-spec`.

## 1. Purpose

Decide, deterministically, which beads the elaboration lane works. The lane routes by bead type
through its candidate query: its candidates are the in-scope Epics with status `ready`, and each is
worked by `prd-to-spec`. A Story, a Task, an infrastructure bead, a Bug and every other type is
never an elaboration candidate: Tasks and infrastructure beads are the build lane's candidates,
Stories the deploy lane's, and a Bug is no lane's. No agent and no judgment are involved.

## 2. Produces and decides

- The lane's candidates for one fill, ranked (`elaboration_rank`: the Epic's WSJF, highest first;
  no WSJF last; then creation time, then id).
- Nothing is written by the routing itself; the lane then claims the top candidates for its free
  slots.

## 3. Inputs

- The scope (`<sdlc>/scope.py` `read_scope`): the Epics labelled `mvp:<SKILLSPOKE_CURRENT_MVP>`
  without the label `hold`.
- The beads of type `epic` with status `ready` among them.

## 4. Outputs

- The candidate list, in memory. No files, no bead writes, no vault writes, no commits.

## 5. Steps

1. `deterministic`: the lane's fill runs `elaboration_candidates` and drops a candidate that carries
   `hold`, whose `run_waiting` is `pull-request` or whose `run_not_before` is still ahead
   (`<sdlc>/selection.py`).
2. `deterministic`: the rest are ranked by `elaboration_rank` and claimed for free slots.

There are no agent steps.

## 6. Checks

- A Bug is in no lane's candidate query: without that a Bug would be worked by `prd-to-spec` or a
  build and produce beads or code from a report; nothing later stops a started run.
- Only beads of type `epic` are elaboration candidates: a Task labelled `story` is never elaborated
  and its Tasks are never written again under a phantom Epic.

## 7. Failure causes

- Beads cannot be read: the fill fails and the lane fills again at its next trigger.
- No other failure point: the selection is a pure function over the beads read.

## 8. Where a run begins

The candidates are computed from beads at each fill and nothing of them is saved.

## 9. Requirements that apply

- 7.18 Entry point: the only entry is the elaboration lane of the SDLC process, which the owner
  starts with `sdlc.py`.
- 7.16 Hierarchy: a Bug is never routed to a composite (Claude Code never creates or works bug
  beads; bugs are for humans and a later triage process).
- 7.11 Deterministic over agentic: routing is code, no agent.
- 7.8 Owner selection filters: the scope, the `hold` label and the Epic's beads status are applied
  in `<sdlc>/scope.py`, `<sdlc>/lanes.py` and `<sdlc>/selection.py`, and only there.
- 7.9 Who gets asked what: a bead no lane takes is not put to the owner.

## 10. Open items

See QUESTIONS.md
