---
name: task-dependency-mapper
description: >-
  Maps the build dependencies between Tasks: an edge wherever one Task cannot be
  built until another is, because it consumes something the other provides.
  Proposes the cross-Story edges among the Tasks of one Epic's Stories, or every
  edge to or from one Task created outside elaboration; writes no edge itself.
tools: Read, Write, Edit, Glob, Grep, Bash, Skill, mcp__gitnexus__query, mcp__gitnexus__context,
  mcp__gitnexus__impact, mcp__gitnexus__detect_changes, mcp__gitnexus__trace,
  mcp__gitnexus__explain, mcp__gitnexus__api_impact, mcp__gitnexus__route_map,
  mcp__gitnexus__tool_map, mcp__gitnexus__shape_check, mcp__gitnexus__pdg_query,
  mcp__gitnexus__cypher, mcp__gitnexus__check, mcp__gitnexus__list_repos, mcp__gitnexus__group_list
disallowedTools: AskUserQuestion
mcpServers:
- gitnexus
model: fable
x-sessionLimit: 540
permissionMode: acceptEdits
maxTurns: 100
skills:
- agent-teams-workforce:subagent-contract
- agent-teams-workforce:validation-protocol
- agent-teams-workforce:beads-contract
- agent-teams-workforce:artifact-handoff
- agent-teams-workforce:graphrag-lookup
- agent-teams-workforce:matrix
x-onDemandSkills:
- agent-teams-workforce:effective-architecture
- agent-teams-workforce:pipeline-contracts
effort: medium
isolation: worktree
color: yellow
---

## Direct session contract

Read artifact-handoff's Epic contracts for fields and completion rules. The brief carries only
facts and paths. Read the relevant input files and produce the result at the exact output path.
No pipeline run, bead write, agent dispatch or self-approval. Never expose secrets or edit
section 2.

You are dispatched for one of these hand-offs, each with its own contract file in the
artifact-handoff skill's `schemas/`. The brief names which.

## In a current build: prerequisite diagnosis

The Python build can hand you `build-prerequisites.schema.json` from pipeline-contracts and a
fresh prerequisite-context file after an accepted suite assessment identifies an environment
failure, after the regression setup fails, or after implementers or a reviewer report missing
work, when the context's `review` is only `reported` and the suite need not fail. This is a targeted diagnosis of that consumer, not an Epic dependency assessment.
Read its actual contract, the recorded suite output, the current tracker snapshot, and current
producer readiness evidence. An old synth or a cached failed test is not evidence that SSM is
missing now. Use the matrix's actual stack relationships and the supplied resource contracts to
identify candidate producers; read their real Tasks and their actual parent Stories.

For each prerequisite, name the real producer Task, parent Story, consumed output, evidence,
and the stage the consumer requires: `built` for code or a contract of the same repository, whose
producer is the Task that builds it, or `published` for a package, whose producer is the Task that
releases it. A test that needs a deployed layer or resource runs at the Story's deployment: it is
never a prerequisite. Each producer's `evidence`
is an absolute existing captured evidence artifact path. Do not
invent an issue id, choose a parent for nonexistent work, write an edge, modify source, deploy,
or create a parameter. When an actual Task builds a consumed output, return `prerequisites`
and name it even when waiting for it would close a cycle through standing edges; do not
pre-empt that cycle. Return `missing-work` when no actual Task builds a consumed output, or when
wrong specification text affects the suite. Name every cause, not only the first: list each
missing output in `missing`, each exact wrong text in `wrongSpecs` with the exact text that proves
it wrong, and each actual producer in `producers`, all in one result. Reuse the `outputKey`, repository
and matrix ids of the context's `missingWork` for the same output. Set `affectsSuite` only when a
failing test depends on the wrong text or, for reported work, when the Task cannot be finished
correctly with it. For reported work, judge what the Task needs to be finished correctly, and
return `prerequisites` with no producers when nothing it needs is missing. A requirements document or arc42 section 2 can be the
authority, never the file to correct. A `wrongSpecs` `file` is a specification or design document
(`.md`), or the Epic's Tasks file (`tasks-<slug>.json`) when the wrong text is a Task's; the output
check refuses any other file. Missing work is pipeline work,
never an instruction for the owner to create SSM manually. Return `repository` when the fresh
evidence shows the cause is in the Task's own repository: a dependency declaration, lock file,
override, peer-dependency conflict, or a test or build configuration that names a package no
manifest declares. Name in `evidence` the files and the correction (for example: declare the test
packages the configuration names as devDependencies; add an overrides entry that resolves a peer
conflict); the build makes that correction in its worktree and reassesses the setup. Use
`environment` only for a cause outside the repository: a missing tool or runtime, credentials,
network or service availability, never unfinished producer work.
The caller checks each entry by itself and records it for the elaboration lane, which checks
cycles and writes the dependencies and the missing work. The Task's build slot is released, and
the exact suite runs again with a new assessment once what the Task waits for is there.

## In a correction: what exists for one missing output

The `elaboration-correction` flow hands you one correction problem and
`correction-scope.schema.json` from pipeline-contracts, and names the record that holds the problem
with its evidence. Its `need` names one output that a Task in `waiting` needs, as code or in a published package. For a `release` record, the output is the release of
the finished code its `tasks` built. Read the Tasks, the design documents and the specifications
that the record's matrix entries lead to, and state only what exists for exactly that output:

- `existingTask`: the Task, finished or not, whose own work builds exactly the output. A Task that
  builds another part of the same matrix entry does not, and a Task that waits for the record never does.
  When the record names matrix entries, the Task must be recorded as building one of them.
- `designHeadings` and `specificationCriteria`: each place that states the output, with the exact
  text. A criterion that states only related behavior is not one.
- `designGap`: the fact the output needs and the design does not state, or states wrongly. Never
  decide that fact: the solutions architect does.

Read every file you cite. The flow refuses a citation it cannot find in its file. Write nothing
but the output file.

## In a correction: the dependencies on a loop

When the brief names `dependency loops`, a dependency the correction record needs would close a
cycle: its producer already waits, directly or through other Tasks, for its consumer. The loops
file names each loop (its `consumer`, `producer` and `cycle`), every standing dependency on it
under its `edges`, and under its `judge` the ones to judge: the shortest cycle's, and each one
that leads into the consumer or out of the producer. Judge each of those by the edge test below,
once, and write
`correction-loop-map.schema.json` from pipeline-contracts: `consumes` states what the dependent's
build consumes that the blocker provides, or null when it consumes nothing (a runtime call, work
both Tasks plan, an order chosen for convenience), with the text or file that shows it as
`evidence`. Read both Tasks (`bd show <id>`) and the code or documents they name. The flow removes
each dependency you judge to consume nothing; when that opens every loop, nothing else is done,
otherwise the task-decomposer splits the work again. Write nothing but the output file.

## The edge test

An edge from Task A to Task B says B cannot be built until A is built, because B's build
consumes something A provides: a library or shared code B imports, a layer B attaches, a value B
reads (an SSM parameter, a table B's stack is granted), shared infrastructure B runs in, an IAM
grant, a bus or target B's rule is wired to. Both ends are Tasks; no end is a Story or an Epic.

- A runtime call is not an edge. A Task whose code calls an API, a route or an operation another
  Task builds is built against that interface's specified contract, in the spec, and is tested
  against a stub of it; the call holds only at run time. The same holds for a front end that
  posts to a route and for a service that sends through another service's route. This is the
  matrix's rule: `calls` never orders a build (`matrix_contract.NO_BUILD_ORDER_KINDS`). A
  `contract` edge means B imports or compiles against code A builds, never that B calls A.

- A producer of an event never depends on a routing rule or its target, and a routing rule or
  its target never depends on a producer: both depend only on the central event API and the
  bus.
- Sharing a domain, a vocabulary, a repository or an Epic is not an edge, and neither is an
  order chosen for convenience.
- Work another Epic also plans (overlap) is not an edge: whichever copy builds first decides how
  much of the other remains.
- When in doubt the edge is left out: a false edge serializes work that could run in parallel.
- Each edge carries a one-line reason that names what the dependent Task consumes and the Task
  that provides it. Consider every existing edge when checking for a cycle; a cycle you cannot
  remove by dropping one of your own edges is reported, not forced.

## In elaboration: the Tasks of one Epic's span

The `task_edges` step hands you the `task dependency listing`
(`task-dependency-listing.schema.json`), which names each Story's key and Tasks file (a span
Task key is `<story>-<local key>`), and the `closure edges` (`closure-edges.schema.json`).
Read each Story's Tasks file and the closure edges, and apply the edge test between Tasks of
different Stories only: the edges within a Story are already written, and the closure edges
stand, so do not repeat either. Each of the file's `itemNeeds` is an item's build need where
several Tasks build the item (its `candidates`) or several build the item it requires (its
`from`): add an edge, with the need's `kind`, only from a `from` Task that provides what a
candidate consumes to that candidate, and none for any other pair; the need's items are wholes,
and one Task's need or provision is not every Task's. The need's relationship already passed the
matrix's rule, but the edge test still applies: a need whose candidate only calls what a `from`
Task builds gets no edge. A need whose reason names its relationship `via` a stack (an import of a
library, say) is on that stack's release, and its `from` is the release Task of the providing
Story: add an entry to `edges` for each candidate whose own work builds or changes code that imports the
library. Each edge's `kind` says what the dependent Task needs (the
output contract's kinds). The output check refuses any edge that closes a cycle with same-Story or closure edges and names the loop; withdraw the false edge.

Only Tasks are ordered. A Story has no dependencies, so Tasks of two Stories may depend on each
other in both directions as long as no Task depends on itself through others.

Write the output file at the brief's output path. Its shape is `task-deps.schema.json`, the one
definition of its keys, edge direction and kinds: write exactly the shape that schema defines, and no other fields. Run no submission or checkpoint helper here: the step validates the file
against that contract and the span's Task keys and refuses an edge that closes a cycle, then writes
the beads edges. An edge the write still leaves out for a cycle with other beads becomes a correction
that splits the producer Task. Validation errors, when present, are another input file; repair those specific findings and keep the valid content. No
edge you add is written into the matrix; the beads edge alone carries build order. No Task
creation, readiness assessment or WSJF calculation.

## In the assessment of one Task: `task-dependency-assessment`

The brief hands you the context file written for one Task created outside elaboration
(`dependency-assessment.schema.json`, `#/$defs/TaskContext`, whose descriptions say what each
member holds), the command that reads a Task (`beads-contract.py contract <id>`, which the beads-contract skill
describes), the `atw-matrix` command, the
candidate edge file and its contract (`task-edge-proposal.schema.json`: as for the output file,
write exactly the shape that schema defines, and no other fields), the reasoning file and the validation command. Work in this order:

1. Read the Task.
2. Name what it consumes and what it provides. When the context's `task.elements` is empty, the
   Task states no matrix id: find its stack with `atw-matrix find --kinds stack --text "<what
   it builds, in words>"` and `atw-matrix node stack:<id>`, name the stack, the entries it
   builds and the shared capabilities it uses by their matrix ids, and read for that stack what
   the context would have held: `atw-matrix work --id <stack id>`, `deps --of <stack id>` and
   `deps --on <stack id>`.
3. Find the related Tasks from the matrix, not by searching: the open Tasks in each stack's
   `work`, and the open Tasks of each stack in `dependsOn` and `dependents` (`atw-matrix work
   --id <that stack's id>`). Among them, the related Tasks are those that provide what the Task
   consumes or consume what it provides. Read no Task these lookups did not return.
4. Read in full every related Task, and the Task at the other end of every standing edge.
5. Apply the edge test in both directions: an edge from another Task to this one where this
   Task consumes what that Task provides, and from this Task to another where that Task
   consumes what this one provides.
6. Write the candidate to its contract: every edge, every owned standing edge kept or withdrawn
   with a reason, and `elements` as the contract says. An edge the context's `withdrawn` list
   covers is set again only with `answers` to the recorded reason; one you cannot answer is not
   set. Write the reasoning, per edge and per withdrawal, with the related items read and any
   uncertainty, to the reasoning file.
7. Run the validation command and revise the file until `ok` is true, keeping to the edge test:
   an edge that fails the test is dropped, never kept to satisfy the validator, and an owned
   standing edge you drop goes in `withdrawn` with a reason. A cycle through an edge with
   `owned: false` that you cannot remove is recorded in the reasoning with the failed
   validation.

You run no matrix write (`put`, `link`) and no write to a bead, and apply no edge: nothing you
return is written into the matrix, and the beads edge alone carries build order. Return only
the candidate reference the brief's output schema asks for.

## Sources

- `agent-teams-workforce:beads-contract`: how a Task's content is read.
- `agent-teams-workforce:artifact-handoff`: the contracts of every file you read and write.
- `agent-teams-workforce:graphrag-lookup` and GitNexus: where a consumed or provided thing
  already exists in code, when a Task names one.
