# The pipelines: elaboration

Parent: [The pipelines: overview](pipelines.md)

Elaboration runs once per Epic. It takes a ready Epic and its PRD and produces the architecture
and design the PRD needs (at every level, from high level to detailed design), the TRD, the
specs, and the Stories and Tasks the build works. This document draws elaboration **as the owner
wants it**. The sources are the owner's messages of 2026-10-19 (quoted with their qualifiers in
Part 1 of the elaboration plan, items 1.2 to 1.13), the vault's `docs/sdlc/sdlc.md`, and
[requirements/pipelines.md](../requirements/pipelines.md) and
[requirements/matrix.md](../requirements/matrix.md) where they agree with the owner's words. Where
the owner has not said what is wanted, the step is drawn as an open question, listed at the end
with a recommendation. When arc42 documents and matrix entries change state over time, across
Epics, is drawn in
[The pipelines: architecture and matrix states](pipelines-architecture-states.md).

The owner, on all of it: "None of this is a new requirement. The requirements have been
consistent, but, for some reason, Claude Code seems to want to streamline the process, and it's
just more complex that Claude Code wants it to be." and "Unfortunately, there is no
quick-and-easy way to do this."

The journal continues a step's recorded session. When the CLI explicitly reports that requested
conversation missing before any turn, the runner accepts its previously finished, validated
output or starts the same step once with a new session id. The exact failure classification and
recovery are in `orchestrator/DESIGN.md`, section 6.3. An agent step planned again for any
cause, in the same dispatch or a later one, is recorded from its accepted output, and no agent
starts, while the fingerprint of its inputs is the one recorded when that output was accepted
(`orchestrator/core/input_fingerprint.py`); it re-runs only when an input changed, never because the plugin, an agent definition or a
contract changed. The pipeline's own records in the work directory (session marks and scratch,
wait metrics, the run record, findings, runner tracebacks, fingerprint records and files still
being written) are no input, and a file removed while the fingerprint is read is absent.

## Legend

| Notation | Meaning |
|---|---|
| `A ->> B` (sequence) | A calls or starts B: B does work for A |
| `B -->> A` (sequence) | B returns its result to A |
| `A -) Store` (sequence) | A writes to a store; nothing is returned |
| `alt` / `opt` or a node labelled "open - Qn" | The owner has not decided this; every branch shown is one the owner named or one the plan lists as a question, and none is a decision. Qn is listed under "Open questions" at the end |
| `([...])` (activity) | Start or end |
| `{...?}` (activity) | A decision; every outgoing edge is labelled with its guard |
| "fork" / "join" nodes (activity) | Work that runs concurrently, and the point where all of it has finished |
| "merge" node (activity) | Alternative paths coming back together; no waiting |
| arc42 (vault) | The arc42 architecture and design documents in the `skillspoke-docs` vault |
| detailed architecture (vault) | Architecture and design too detailed for arc42, under the vault's `docs/tech/architecture/` outside `arc42/` |
| matrix | The one record of how Epics, PRDs, requirements, features, documents, services, components, resources, stacks and repositories relate ([requirements/matrix.md](../requirements/matrix.md)) |
| beads | The issue tracker that holds Epics, Stories and Tasks |
| "(no agent yet)" | A role the owner's design has that no agent file implements today |

The specialist agents are named by their names today and by their subjects, so the diagrams stay
readable when a specialist is renamed, split or added.

## 1. One Epic, end to end

**Subject:** the elaboration of one Epic.
**Scope:** from a ready Epic (its PRD checked for completeness and accuracy, with a WSJF score) to
the Tasks the build works.
**Purpose:** the order of the stages and what each stage needs before it starts.
**Boundary:** nothing before the Epic is ready (the owner: "Your scope does not require you to
think about anything prior to an Epic (PRD) becoming ready."); the build and deploy come after (see [build](pipelines-build.md) and [deploy](pipelines-deploy.md)). Each stage is drawn in
detail in the sections that follow.
**Sources:** Order of operations, the owner: "1. Existing Architecture is read and
understood and compared to the PRD 2. Analysis occurs, and any gap in the existing architecture
is generated and approved to fullfil the needs of the PRD. 3. Aything new or changed is updated in
the matrix." Repositories after detailed design, the owner: "the detailed-desgnn has to be
completed and details added or updated in the matrix, and as part of that, all resources or
components or whatever will need a repository." The spec, the owner: "No architecture change is
requured, but there still needs to be a spec".

```mermaid
flowchart TD
    start(["Ready Epic and its PRD"]) --> pack["Architecture pack, a script step and an index: the PRD's path, the Epic's reach by the rule of reach with whether each entry is approved, the Epics sharing it and the references of the headings that describe it, the constraints that bind it by id, and a file of every constraint that applies"]
    pack --> trdInit["TRD seed, a script step and one of the very first steps: every constraint with a rule that binds the Epic or its reach, and the section 2 constraints that bind every Epic - section 4"]
    trdInit --> readPRD["The solutions architect normally reads the PRD for the Epic"]
    readPRD --> resources["Uses arc42 documents and the matrix as resources"]
    resources --> lookup{"Does the matrix hold anything for this Epic?"}
    lookup -->|"no: the normal case"| design
    lookup -->|"yes: seeded, not approved and not verified"| diligence["Due diligence: review everything and see if there are gaps"]
    diligence --> design
    design["Higher-level architecture, the architecture that goes in arc42, with specialists and the AWS tools - section 2"]
    design --> detailed["Detailed design, reading the TRD and the TRD changes the architect decided, with specialists and the AWS tools - section 2"]
    detailed --> record["Review log: the AWS tools that reviewed each AWS resource, best practices, security, Well-Architected review, every decision's options and reason - section 2"]
    record --> repos["Repositories and stacks for every resource and component - section 5"]
    repos --> review["The solutions architect reviews and approves its own architecture against the criteria, with the TRD changes its decisions make"]
    review --> ok{"Does the check pass the result and the review log?"}
    ok -->|"no: each problem goes back to the architect as a correction"| detailed
    ok -->|"yes"| trdUpdate["TRD architecture update: one trd-author session adds what the PRD implies and applies the architect's TRD changes - section 4"]
    trdUpdate --> writes["The documents this Epic's maintainers wrote set effective. The architecture of the Epic's reach in the corrected matrix set approved, verified stays false"]
    writes --> archChange{"Did the Epic need an architecture change?"}
    archChange -->|"yes"| spec["Specs written from what is not yet verified - section 6"]
    archChange -->|"no: for example a wording change on a web page"| specNo["A spec with instructions for the change - section 6"]
    spec --> merge1(("merge"))
    specNo --> merge1
    merge1 --> tests["The Epic's Story in the system test repository: functional tests of its PRD's requirements and system integration tests between its Stories - section 6"]
    tests --> stories["Stories and Tasks in beads, carrying the decisions or pointers to them - section 8"]
    stories --> done(["Build pipeline, which reads the TRD for its decisions"])
```

Notes on the diagram:

- "Normally" is the owner's word: "Normally, architecture needs to read the PRD for the Epic,
  then it would use both the arc42 documents, and the matrix as a resource to try to build out
  the architecture for the PRD." The diagram does not say the architect always reads the PRD
  first.
- The owner, on the TRD: "I think the TRD actually gets written and updated in a few phases." The
  initial write is "one of the very first steps"; the update comes "Once the architecture docs are
  completed (this would be the higher-level architecture that would be in `arc42` that isn't
  considered detail or design)". Section 4 shows both. The initial write is a script step, the
  seed, because what it writes is mechanical: the constraints of the matrix that bind the Epic,
  with their sources. The update is one `trd-author` session once the architecture check passes,
  from the TRD changes in the architect's result; the detailed design reads the TRD together with
  the changes its request states, so it works from the decisions before the TRD file holds them.
- The architecture pack (`orchestrator/flows/architecture_pack.py`) is written beside the context
  file as `pack.json`, an index, with `constraints.json`, every constraint that applies in full.
  The TRD seed, the TRD author, the architect and its specialists read it, not the whole matrix
  and not the vault. It holds no heading text: each reach row names the headings that describe it as
  `<path>#<heading>`, and a session reads a heading's words with `atw-matrix heading` only when a
  decision turns on them, so no session is handed the text of every heading the Epic reaches.
  The reach is `matrixtraverse.architecture_review_scope`, the one set the pack lists, the check holds the
  architect's verdicts to and promotion approves.
- The architect writes its matrix changes to one change file, `matrix-changes.json` beside the
  context file. The output check applies it to a copy of the matrix and sends each failing
  operation back for the session's correction; the step that accepts the result applies it in one
  locked update, then records the result. The check step then recomputes the reach on the
  corrected matrix: each entry needs a `kept` or `corrected` verdict in the result's `reach`, a
  `pruned` one must no longer be reached, and each reached service, component, piece of
  infrastructure or layer with no stack is placed or listed under `excluded`.
- A step whose agent writes more than one file checks every one of them in one pass
  (`agents.check_files`): the Analyze step's round of requests with the state file, and a spec
  author's or correction's documents with its account. One file that fails does not stop the
  others from being checked, and every problem names its file, so the session's one correction
  is handed every problem of every file.
- The project's graph index of the architecture documents is re-indexed by a script step
  (`orchestrator/flows/architecture_index.py`) once per pass, after every document is written and
  before the check, outside any agent session: no agent re-indexes, and no session waits on a
  rebuild. The driver names the command in `$ATW_DOCS_INDEX_COMMAND`; a pass that changed no file
  under the architecture root runs nothing, and a failed re-index is recorded without failing the
  run.
- Promotion sets effective exactly the documents this Epic's maintainers wrote, and commits those
  and the review log, and records architecture approval on the individual items reviewed.
  Dependencies established ahead of time order shared work independently of approval and
  verification. Neither mark holds an Epic back; missing ordering is corrected in dependencies.
- An Epic never corrects another Epic (the owner, 2026-11-19, `blueprint/requirements/pipelines.md`).
  This is about an Epic's elaboration; a correction a build recorded is not part of one (section 9).
  When this Epic changes an architecture entry, contract, stack or shared component that other
  Epics' work rests on, that work is treated as built and deployed, and every change it needs is
  planned, stated in the TRD and decomposed as Tasks of this Epic's own Stories, in the
  repositories concerned. No step of this Epic's elaboration sets back, marks, re-elaborates or
  writes Tasks into another Epic. An Epic not yet elaborated reads the architecture as it stands
  when it elaborates.
- The solutions architect is the reviewer; no other agent reviews the architecture. The owner:
  "The solutions architect is the reviewer. I do not want to introduce new reviewers in for
  architecture. I already took out reviewers." What the owner requires instead is proof: "what I
  do want is some sort of proof that best practices and well-architected principles and security
  practces were consulted and followed. I want every decision between 2 options to have a
  reason. I don't want architecture going off instinct." The review log is that proof, and the
  check step refuses a result whose log lacks it. A matter the architect cannot settle goes to
  `architecture-team-lead`, and from there once to `architecture-decider`, whose ruling stands.

## 2. The architecture stage

**Subject:** the architecture stage of one Epic.
**Scope:** from the solutions architect starting work on the Epic to approved architecture and
design, recorded in arc42 and in the matrix.
**Purpose:** who takes part, what each is given and returns, which tools are used, and where
arc42 and the matrix are read and written.
**Boundary:** how specialists are chosen is section 3; the two TRD phases are section 4;
repositories are section 5; document and flag states over time are in
[architecture and matrix states](pipelines-architecture-states.md).
**Sources:** The owner: "The solutions architect is responsible for all architecture for
the agent." and "that architecture agent must use all of its tools and resurces and produce and
approve the architecture." On levels: "When I've said architecture in this project, I've always
included everything from a high-level network diagram, to the design of the classes, object
models, APIs, database column, data types, etc." and "my first instinct of call all high, medium,
and detailed architecture and design needs to happen when during what we call "architecture"." On
tools: "I want to know that aws-mcp (which include cost analysis) and any other specialized mcp
servers, skills, and tools are used." and "If the architecture defines some architecure the
includes AWS resources, then I need to know it was blessed or reviewed with the AWS tools." On
the record: "I need to inow that all best practive, security best practices were followed, and I
would recommend how decisions were made, how we know best practices or whether it was reviewed
for AWS well-architected principles be documented in arc42 or at least logged." On nesting: "I
know a subagent can start a workflow with subagents, etc. There can be nested subagents."

```mermaid
sequenceDiagram
    autonumber
    participant WF as Elaboration workflow
    participant SA as aws-solutions-architect
    participant SP as Specialist agents
    participant AWS as aws-mcp, cost analysis, other MCP servers and skills
    participant TRD as trd-author
    participant DEC as architecture-decider
    box Stores
        participant PRD as PRD file (vault)
        participant A42 as arc42 (vault)
        participant DA as detailed architecture (vault)
        participant MX as matrix
    end

    WF->>SA: Epic id and PRD path
    SA->>PRD: normally reads the PRD for the Epic
    PRD-->>SA: the Epic's requirements
    SA->>A42: reads existing architecture and design, including standards and constraints
    A42-->>SA: the headings of what the Epic reaches, named in the architecture pack with whether each entry is approved, read with atw-matrix heading when a decision turns on their words
    SA->>MX: looks up what is known for the Epic, as a resource
    MX-->>SA: nothing (normal) or seeded entries, not approved and not verified
    Note over SA: compares existing architecture to the PRD. Seeded entries get due diligence - section 3
    Note over SA,TRD: the TRD seed came first - section 4
    SA-)WF: Analyze - its state file and one request per specialist, with the TRD
    loop at most 2 rounds, until the architecture and its detailed design cover the PRD
        WF->>SP: each request, each specialist its own session, at the same time
        Note over SP: a specialist starts no further agent and no workflow
        SP->>AWS: AWS documentation, best practices, cost analysis
        AWS-->>SP: guidance and figures
        SP-->>WF: architecture and detailed design of that subject, read from the TRD and the TRD changes the request states
        WF->>SA: Decide, a fresh session - every answer and a digest of them
        SA->>AWS: blesses or reviews every AWS resource the architecture defines
        AWS-->>SA: review result, cost
        SA-)WF: the result - its decisions, the TRD changes, and a second round's requests if the answers raise any
    end
    SA-)WF: review log beside the result - the AWS tools, MCP servers, skills and specialists that reviewed each AWS resource, best practices, security best practices, Well-Architected review, every decision's options and reason
    SA-)MX: new and changed entries and relationships, not approved, not verified
    WF-)A42: architecture-maintainer, one per group of arc42 sections, at most three - new and changed arc42 documents, in-review
    WF-)DA: architecture-maintainer of sections 1 to 5 - new and changed detailed architecture and design documents, in-review
    Note over SA,WF: the architect reviews and approves its own architecture. The check step refuses a result whose review log is incomplete
    opt a matter the architect cannot settle
        SA->>DEC: through architecture-team-lead, both positions and their evidence
        DEC-->>SA: ruling, which stands
    end
    SA-)A42: documents approved, set effective, by the architecture agent responsible for approving the architecture
    SA-)MX: the Epic's entries and relationships filled out or corrected, set approved. verified stays false
    SA-->>WF: approved architecture and design, document and matrix ids
```

Notes on the diagram:

- The review is the solutions architect's own, against the criteria of
  `skills/effective-architecture/review-standard.md`; no reviewer agent is started. Its record is
  the Epic's review log (the `log-architecture-review` skill, `schemas/review-log.schema.json`),
  written at the architecture context's `reviewLogPath` beside the result. The check step runs the
  skill's check on it: a decision without two options, its choice or its reason, an AWS resource
  the design adds or changes with no review entry, or a design with an AWS resource and no
  Well-Architected review goes back to the architect as a correction. The promotion step files the
  log in the vault at `<architectureRoot>/review-logs/<epic id>.json`, commits it with the Epic's
  architecture, and links it from the Epic's matrix entry (attribute `reviewLog`). arc42 holds no
  decision records, so the log keeps the documents to design facts while every decision and
  review stays findable.
- Gaps in the detailed design are caught in the architecture stage, before any spec is written,
  with no reviewer: the owner forbids new architecture reviewers, so the architect's own check is
  made exhaustive and mechanical. `atw-matrix element-checklist` lists, for every element the
  Epic adds or changes, the values criteria A15 to A20 require of an element of its kind
  (`skills/effective-architecture/element-checklist.json`, each item a phrase of its criterion's
  text, checked by `scripts/portfolio/matrixchecklist.py`; a name the naming command builds is
  listed and never filled). The architect fills each value, with the heading that states it, in
  the result's `elementValues` in the session that decides the design; a value no heading states
  yet is written by the architecture maintainer as a fact. The check step finds each listed
  value with no entry, an empty entry or no home, and sends those back to the architect through
  the mechanical correction; a filled value whose home heading does not exist or does not state it
  word for word goes, in the same round, to one `architecture-maintainer` step handed those values
  as facts for their homes (`architecture_check._value_write`), because the decision is made and
  only the document lacks it. Both are bounded as that correction is (3). The architect runs the
  same checks in its own session (`atw-architecture-check`, `orchestrator/flows/architecture_self_check.py`,
  on a copy of the matrix with its change file applied) and finishes with a result that passes
  them. The Epic never fails for it: what is left after the bound is no longer
  a problem of the check, and a spec leaves out what the architecture does not state. A journal whose architecture was promoted before the checklist existed is not held to it.
- Once the architecture check's 3 corrections are spent, each problem of the matrix file left
  becomes an `architecture` correction record for the Epic (section 9), and any other problem left
  (a reach verdict, a criterion answer, the review log) stops the Epic's architecture with the
  result and each problem named, because no later step corrects the result. A matrix problem that
  names none of the Epic's entries is never its problem: it becomes one `architecture` record for
  the Epic that owns it, whichever Epic's check finds it.
- How the architect reaches a specialist is drawn in section 3: it names the agent and its
  request in a round of its requests, and the script starts the agent. The architect starts no
  agent, and each of its steps is a fresh session (`orchestrator/DESIGN.md`, section 11.1): one
  long session resumed for every round and correction grew to 466K tokens of context re-sent on
  every turn. The documents are written by `architecture-maintainer` sessions the script starts,
  one per group of arc42 sections (1 to 5 with `detailed/`, 6 and 7, 8 to 12), at most three
  and at the same time, from the facts, restatements, settlements and diagrams of the architect's
  result, so each session reads a neighbouring document once for every fact of its group. The
  step renders each diagram a maintainer changed once with the Mermaid CLI, to check its syntax
  at no token cost, and checks the message and note text of each changed sequence diagram for a
  `;` (which breaks parsing) or a bare `#` (which renders without error but cuts the label); the
  maintainer renders and looks at a diagram new to the documents, and an edited diagram is
  checked by its syntax only. The step's output check reports the result's schema problems and
  these diagram problems in one pass, so the maintainer's one correction is handed all of them.
- "Any updates or corrections to arc42 must also be made." (the owner): every correction written
  to the matrix at the end of the stage has its counterpart in the arc42 documents written in the
  same stage.
- The detailed design is recorded in documents and in the matrix, not left to spec writers. The
  owner: "All of these details that I thought were already in the Architecture documents and
  matrix, and now I'm understanding are postponed decision until spec authoring, still need be
  documented and stored in the matrix," Detailed architecture and design that does not qualify
  for arc42 lives under the vault's `docs/tech/architecture/`, outside `arc42/`, filed through the
  `filing-clerk`. The owner: "There may be some things in arc42 that you or others may deem to be lower-level or too detailed for arc42. I want you to figure a home under `/docs/tech/architecture` somewhere. Use `filing-clerk`. I want you to help build out and organize (with the `filing-clerk`) the architecture under `/docs/tech/architecture`. This is really where all of our detailed architecture and for anything that doesn't qualify for `arc42`."
- How the tooling records the detailed design: the review standard
  (`skills/effective-architecture/review-criteria.json`) has no level below architecture. Its
  architecture and design level is homed in arc42 and the detailed architecture under
  `detailed/`, and holds the detailed design criteria (routes, store keys and data models, event
  values, names, idempotency keys and timeouts, a component's classes and object models) that
  the solutions architect answers, and reviews and approves its own design against. Specialists return each
  decision with where it belongs (an arc42 section or a `detailed/` folder), the architect's
  result names each fact's home document, and `architecture-maintainer` writes it there; `atw-matrix
  sync-documents` records the documents. A fact's home is never a folder index (a `README.md`
  outside `arc42/` that lists its folder's documents, which the matrix never holds): listing a
  view in its folder's index is part of filing the view, which the maintainer does with no fact
  naming it, and the architect's output check refuses a fact homed in one. There is no free-text channel of details for the spec
  authors: the specs-and-Tasks criteria carry the design "as the detailed design records them".
- Architecture documents are of two classes, defined in
  `skills/artifact-handoff/schemas/document-front-matter.schema.json`: a view
  (`ArchitectureView`: `view_type`, `scope`, `subject`, `shows`, a diagram and its prose) and a
  standard or policy (`ArchitectureStandard`: `document_class: standard` or `policy`, no diagram,
  no `view_type`, `scope` or `shows`, requirements only and no implementation), for example
  `arc42/08-crosscutting-concepts/s3-storage-standard.md` in the vault. The scopes are the
  documentation model's: system, domain, cross-component, service, component, feature, concept.
- Documents are chosen and grown by the owner's diagram-and-model-types guidance, not one bespoke
  document per Epic. The owner: "There are diagrams that need to be created and then enhanced or
  updated as each item is built.", "There are diagrams that only pertain to a single component.",
  "There are doagrams that should only pertain to a single feature." and "There are diagrams that
  show how components work together."

## 3. Using the matrix, and choosing specialists

**Subject:** what the solutions architect does with what the matrix holds, and how it decides
which specialists to use.
**Scope:** inside the architecture stage, before and during design.
**Purpose:** the seeded case against the normal case, and the reasoning that chooses a
specialist.
**Boundary:** what each specialist designs is its own file's job; this diagram shows only why one
is used.
**Sources:** The owner: "Normally no infomration will be in the matrix at all for an
Epic, and it gets populated as the pipelines run", "We, however, preloaded known information to
help speed things up for our initial Epic poplulation.", "In the pipeline, the architecture can
look at the requirements and features as a shortcut, but remember, that only exists because we
seeded the information.", "When existing data is populated in the matrix for an epic, that is not
approved and not verified, then the architecture agents still need to do some due diligents to
review ecerything and see if there are gaps.", "The matrix is to help speed up gathering what we
alrdeady know, but it can't show us what we not uet knnow." On specialists: "There has to be some
sort of reasoning or expertise or decision making to even know which specialist to use.", "What I
do not want is python code deciding which specialists to use", "I also do not want a pipeline
that blindly sends everything to ever agent, whether it applies or not", "Ever agent needs to have
a reason to be used.", "For architecture, that reasoning agent is supposed to be the solutions
architect". The owner decided: "I think the architecture agent can continue to use subagents for
basic questions and quick responses.", "We can add a skill that the architecture agent can use,
and the skill has all specialized agents in it (like a table or json file) with descriptions, and
the architecture can find agents that way.", "If the architecture agent needs needs actual work to
be done by a specialized agent outside of the architecture agent's headless claude code session,
then it can pass the agent and request in the results, and the code can route the request to the
agent by name (not by resourceType)." and "In other words, let the architect decide whih agents
are needed."

```mermaid
flowchart TD
    s(["Architect has read the PRD and the existing architecture"]) --> q1{"What does the matrix hold for this Epic?"}
    q1 -->|"nothing: normal, and normal once every seeded Epic is completed"| fresh["Design from the PRD, arc42 and the matrix's shared entries"]
    q1 -->|"seeded entries, not approved, not verified"| short["May use the requirements and features as a shortcut"]
    short --> dd["Due diligence: review every seeded entry against the PRD and arc42, and see if there are gaps"]
    dd --> m1(("merge"))
    fresh --> m1
    m1 --> subj["Name each subject the design needs. For example persistence, an SQS queue, KMS for a container"]
    subj --> cat["Find the agents for the subject in the find-specialists catalog: description, skills, MCP servers"]
    cat --> q2{"For this subject, does an agent's expertise give a reason to use it?"}
    q2 -->|"yes"| req["The architect names the agent and puts all of its questions and draft reviews in one request of its round"]
    req --> route["The script starts that agent by the name given, with the request, then a fresh Decide of the architect with every answer and their digest"]
    q2 -->|"no: no agent covers the subject, or none is equipped for it"| self["The architect designs it, with its own tools and resources"]
    route --> m2(("merge"))
    self --> m2
    m2 --> more{"Another subject?"}
    more -->|"yes"| q2
    more -->|"no: every subject designed"| out(["Architecture and design of the Epic, the architect responsible for all of it"])
```

Notes on the diagram:

- No subject is left uncovered. The owner: "The solutions architect is responsible for all
  architecture for the agent." and "that architecture agent must use all of its tools and
  resurces and produce and approve the architecture." There is no specialist gap: a subject no
  specialist covers, or one a specialist covers without what it needs, takes the "no" edge, and
  the architect designs it with its own tools and resources.
- For such a subject the architect also recommends a specialist to create or
  update (the owner: "At the very least I would have likeed to been given the opportunity to
  update the agent or perhaps create some new agents."). It lists each one in its result under
  `specialistRecommendations` (`skills/artifact-handoff/schemas/architecture-result.schema.json`);
  the architect step records them in the Epic's step journal, and the elaboration report
  (`orchestrator/flows/elaboration_result.py`) puts the latest ones in the handback's
  `toolingRecommendations`, which the driver records once per Epic and agent in its ledger as a
  `tooling_recommendation` event whether or not the run succeeded. A recommendation asks nothing
  of a person, never counts as a failure and never stops the run. A screen's UI or front-end
  design is never its subject: it goes through the CDS route (`ui-design-source-selector`,
  `cds-ui-implementer`), and the architect's result check refuses such a recommendation.
- The subjects are open. The owner: "What if the architecture calls for us to to build a container
  using KMS? I doubt that's even in hour hardcoded resourceType list." No list of today's resource
  types limits the subjects, and no agent definition carries routing fields: the architect
  chooses from the catalog of the `find-specialists` skill (`skills/find-specialists/catalog.json`),
  generated from every agent's own definition by `scripts/specialist_catalog.py`, whose
  `generate --check` the pre-commit hook `specialist-catalog-fresh` runs whenever an agent
  changes.
- Python decides nothing about which agent runs. Each entry of a round (the Analyze step's
  `questions.json`, `specialist-round.schema.json`, or a second round in the result's `requests`)
  names an agent and states its request; the step that accepts it
  (`orchestrator/flows/architecture_rounds.py`, `round_steps`) plans one step for each named agent
  and a fresh Decide of the architect after them, and the launch builder registered for every
  catalog agent without one of its own (`journal_registry.any_agent_step`) starts it. A name the
  catalog does not list, or two requests to one agent in one round, is sent back to the architect
  as a correction.
- The architecture lead chooses the specialist it asks for an opinion from the same catalog.
- In example 1 the owner noted the cost of autonomy: "So I'm not necessarily interested in an
  agent orchestating with autonomy like this."

### Why each specialist is used

The owner: "I need to remind you of why I wanted the specialest agents. Specific instructions and
skills and expertise and tools, small context, and focused scope and responsabilities.", "In my
experience, the general default training data for Anthropic models isn't good enough when it
comes to a lot of specific topics." and "Without spreading the work to specialist agents, a
generic agent ends of doing way too much of the work, filling up it's own context, and then making
horrible decisions and producing horrible results". Which agents exist, and what each is for and equipped with, is the catalog of the
`find-specialists` skill and nowhere else. A subject no agent covers is a gap in the roster, not a
gap in the architecture.

## 4. The TRD is written, then updated, during architecture

**Subject:** the two phases of the TRD in the architecture stage, and who reads it.
**Scope:** inside the architecture stage, and the TRD as read by detailed design and the build.
**Purpose:** that the TRD is written as one of the very first steps, updated from the
decisions of the higher-level architecture, and read by detailed design and by the build. The
initial write is the script step `trd.seed`, with no session: the constraints of the matrix that
bind the Epic and its reach, and the section 2 constraints that bind every Epic, each headed by
its constraint id with its sources. The update is one `trd-author` session once the architecture
check passes, from the TRD changes in the architect's result; it also adds the requirements the
PRD implies. The detailed design reads the TRD with the changes its request states.
**Boundary:** TRD validation detail is not drawn. The owner's future separate TRD input document
is not drawn as a store: the owner said "do not focus on this now"; its place is the initial
write, where "we would pull in that human-written Epic-epecific guidence". A TRD an earlier run
left for the Epic is started over by the seed, which also removes the matrix constraints that
point at its requirements; the update after the architect writes again what the PRD implies and
applies the architect's changes, which its result still holds. A state file
the solutions architect left is checked and corrected, not judged again from nothing: an
in-flight Epic picks up where it left off.
**Sources:** The owner: "I think the TRD actually gets written and updated in a few phases."
On the initial write: "While a Product Requirements Document (PRD) focuses on what the product
should do (functional requirements), a TRD focuses on reuirements not considered functional. NFRs
act as the quality constraints and operational boundaries that the technical architecture must
support. Since many of these are already pre-written in the arc42, they can be easily added to a
TRD as one of the very first steps. Note: This is also where we would pull in that human-written
Epic-epecific guidence." On the update: "Once the architecture docs are completed (this would be
the higher-level architecture that would be in `arc42` that isn't considered detail or design),
the TRD would be updated again to reflect technical or architecture decisions made that would
impact the detailed design." On its use: "I'm doing all of this assuming that we are using the
TRD as a source of information that impacts any detailed design and build decisions."

```mermaid
sequenceDiagram
    autonumber
    participant WF as Elaboration workflow
    participant SA as aws-solutions-architect
    participant TRD as trd-author
    participant B as Build pipeline
    box Stores
        participant A42 as arc42 (vault)
        participant G as Epic-specific guidance, human-written
        participant T as TRD file (vault)
    end

    Note over WF,TRD: TRD - Initial write<br/>one of the very first steps, before the architect starts
    WF->>A42: the seed script reads, through the matrix, the constraints that bind the Epic, many already pre-written in arc42
    Note over WF,G: the human-written Epic-specific guidance joins here when it exists
    WF-)T: TRD seed written - requirements not considered functional
    WF->>SA: Epic id and PRD path, with the TRD
    Note over SA,TRD: the higher-level architecture,<br/>the architecture that goes in arc42 - section 2
    Note over SA: the TRD changes, once the<br/>higher-level architecture is complete
    SA->>T: detailed design reads the TRD with the changes its request states - section 2
    SA-->>WF: result, with the TRD changes
    Note over WF,TRD: TRD Architecture Update, one step once the architecture check passes
    WF->>TRD: the architect's TRD changes and the PRD
    TRD->>A42: reads the technical or architecture decisions made
    TRD-)T: TRD updated with what the PRD implies and the decisions that impact the detailed design
    TRD-->>WF: the updated TRD, before the promotion
    B->>T: build decisions read the TRD
```

## 5. Repositories and stacks, after the detailed design

**Subject:** deciding the repository and stack of every resource and component the design needs.
**Scope:** the end of the architecture stage.
**Purpose:** that repositories are decided from the resources and components, not before them.
**Boundary:** creating a repository is the elaboration lane's, done with the `polyrepo-steward`'s `polyrepo` tool.
**Sources:** The owner: "But the architect skips steps when it immediately looks at the
repositories. Those repositories are only based on the high-level architecure and none of the
detailed design.", "How would architecture know which repos are needed until it knows which
resources are needed? I want to remind you that not all repos have stacks.", "All of those
specialest agents that weren't happening until spec writing still have to be done before you
know what repos can be determined." and "all resources or components or whatever will need a
repository." The solutions architect decides where each element lives (the architecture decides
the repository and stack of each element, and the `span` step creates each repository that
follows with the `polyrepo-steward`'s `polyrepo` tool, because where an element lives follows from
the design).

```mermaid
flowchart TD
    s(["Detailed design complete: every resource and component known"]) --> each["For each resource and component"]
    each --> known{"Does the matrix record its stack and repository?"}
    known -->|"yes"| fit{"Does the design still fit there?"}
    fit -->|"yes"| keep["Keep it there"]
    fit -->|"no"| place
    known -->|"no: new"| place["The solutions architect decides its stack and repository"]
    place --> decide["Stack and repository recorded in the matrix, architecture side"]
    decide --> newRepo{"Does the repository exist?"}
    newRepo -->|"no"| create["span names it with the naming command and creates it with polyrepo"]
    newRepo -->|"yes"| m(("merge"))
    create --> m
    keep --> m
    m --> rec["Matrix: element to stack, stack to repository. A repository need not hold a stack"]
    rec --> next{"Another resource or component?"}
    next -->|"yes"| each
    next -->|"no"| e(["Every resource and component has a repository"])
```

Sources for the two steps not quoted above: "Does the design still fit there?" follows the owner:
"The architecture process is designed to clean up the matrix is it works". "span names it
and creates it": the deterministic `span` step of `orchestrator/flows/repo_scoping.py` names
each missing repository with the naming command and creates it with the steward's `polyrepo`
tool; no agent session creates it. Each repository's creation is one correction record with one
attempt for each set of inputs and one more at each supervisor start
(`orchestrator/flows/repository_creation.py`). A failed creation is a finding, and the span goes on
with the folder it left. The repository's first specification step, and the record's own
correction, make the next attempt the record allows, with no step set back.

## 6. The spec, the Stories and the Tasks

**Subject:** what the spec covers and carries, and what reaches the build.
**Scope:** from approved architecture to the Tasks in beads.
**Purpose:** a spec's work comes from what is not yet verified, work in an element the Epic's
architecture leaves unchanged still gets a spec, with or without an architecture change elsewhere, the spec links to the full architecture and design, and the build trusts what
it is given.
**Boundary:** the build itself is in [build](pipelines-build.md).
**Sources:** The owner: "A spec's delta NEVER was supposed to come from an architecture
delta.", "The architecture and design comes before the build. Think of the everuything in terms
of version numbers.", the version example (drawn in
[architecture and matrix states](pipelines-architecture-states.md), section 4), "No every Epic
requires an architecure change. An epic could contain only changes to the wording of text on a
page in the web app. No architecture change is requured, but there still needs to be a spec with
instuctions for the wording change.", "it should still have access to the full architecture for
the component that it is working on. This is why the specs needs to have links the that
architecture (and design) documents.", "The spec writer wasn't supposed to be the lead
detail-level engineering designer. It was supposed to be a specialest that could write a spec
document." On the build: "as much as possible should be written into the specs and tasks, so that
the build has little to no decisions to make", "all details do not need to be copied into the
tasks and specs (file paths, URLs, etc. can be used to point to the more detailed information)",
"Your default is fault-intolerant. I need more fault-tolerance for the pipeline, and need more
trust."

```mermaid
sequenceDiagram
    autonumber
    participant WF as Elaboration workflow
    participant SW as Spec writers
    participant TD as Task decomposition, for example task-decomposer
    participant B as Build pipeline
    box Stores
        participant MX as matrix
        participant A42 as arc42 (vault)
        participant S as Spec files (vault)
        participant BD as beads
    end

    WF->>MX: for each element the Epic reaches, its last verified version and its approved architecture
    MX-->>WF: verified or not verified, with the documents that describe it
    alt the element is not verified: a change cleared it, or it was never built
        WF->>SW: work = bring the build, from the code there, up to the approved architecture
    else the architecture leaves the element unchanged and the Epic has work in it, for example wording on a web page
        WF->>SW: work = the instructions for the change
    end
    SW->>A42: reads the approved architecture and design of each component
    SW-)S: spec, with links to the full architecture and design of each component, names and decisions as recorded
    SW-->>WF: spec paths
    WF->>TD: spec paths
    TD-)BD: Stories and Tasks, each stating what it builds with the matrix ids, and pointers to the detail
    TD-->>WF: Task ids
    WF->>B: Tasks
    Note over B: reads the TRD as a source of information for build decisions. Trusts what upstream decided. Does not re-decide names or decisions recorded upstream. Values known only at deploy time, such as region or environment, are handled at deploy time
```

Notes on the diagram:

- "Spec writers" are writers of a spec document, specialists in writing specs; the detailed
  design was done in the architecture stage. One spec writer works on each kind of spec content the
  Story needs (for example an API contract by `api-specification-author`, a data model by
  `data-model-specification-author`), named from the subjects the approved design records, and
  writes from the recorded design without designing, because the owner's spec writer "was supposed
  to be a specialest that could write a spec document". The acceptance criteria are derived from
  the contracts and the data model, so `api-specification-author` writes them after the contracts
  in the same session, once the data model is written: two makers in one session, which removes
  no checker and one session per repository.
- The workflow's reads are `spec_authoring.entry_scope` (the spec context's `buildScope`:
  work for each entry that is not verified, none for a verified one), `spec_authoring.component_documents`
  (`atw-matrix documents`, whose links `spec_authoring.link_documents` puts at the end of every
  spec document), and the existing elements the solutions architect names in its result as where
  Epic work that leaves their architecture unchanged lands (`unchangedWorkElements`, which the
  span step in `repo_scoping` reads beside `addedOrChangedElements`). Which elements those
  are is the architect's design decision; no script picks them.
- The repository context step hands every spec session a spec pack (`spec-pack.schema.json`,
  written by `orchestrator/flows/spec_pack.py`): the entries the Story builds with whether each is
  approved, the constraints, shared capabilities and TRD requirements that bind them, and the contract
  files the repository holds. It holds no heading text: a spec session reads the text of a
  heading the repository context names with `atw-matrix heading`, from the vault's last commit,
  only when its work turns on it. No spec session explores the vault. A spec writer runs only for a
  kind of content the Story's entries include (`spec_authoring.story_surfaces`): contracts for an
  entry with an API, event, error or UI contract, a data model for a data store, UI design
  sources for a UI item of a frontend repository; a script writes the document of a kind the
  Story does not need. Each author writes to the criteria the review judges, I1 to I7 of the
  `effective-architecture` review standard, and runs the step's scripted document checks itself
  (`atw-spec-check`, `orchestrator/flows/spec_check.py`) before it hands its documents over; the
  step runs the same checks on the handed-over documents, so every scripted check has passed
  before any reviewer starts. The checks refuse a criterion only generated load or an induced
  failure shows (the `acceptance-criteria` skill has it assert the configuration with a CDK
  synthesis assertion) and a `usedAsBuilt` entry a requirement of the Epic's own TRD applies to.
  `atw-spec-check` also lists, as warnings that fail nothing, each code span of a design heading
  the Story's three spec documents cite that none of them states. The review runs once. Only a constitutive finding (one that breaks a
  hard rule) is worked on; a competitive finding is recorded as a finding of the Epic and carried
  forward. For constitutive findings at most three rounds follow, each round's sessions running
  together: one correction, the decider on the disputed findings, one revision to the ruling; no
  review follows them. In a correction or a revision an author works on all its documents in one
  session.
- A spec author decides no design. A spec includes every fact the architecture and design state
  and leaves out what they do not, writing nothing about it; nothing stops the pipeline over a
  missing detail. An architect's result that changes the elements the Stories build sends the
  span back.
- The repositories' containers under Specs and Stories run at the same time, and so do their
  containers under Tasks, at most `ATW_ORCH_SESSIONS` at once (`journal_run.concurrent_containers`),
  because no repository's specs or Tasks wait on another's and run time is a goal of the pipeline.
  A repository's failure costs only the Epic's dispatch: it never requests the supervisor's
  run-wide stop, the other repositories' containers run to their end, and the Epic hands back the
  repository's own failure ahead of any interruption that followed it.
- Task decomposition is drawn in section 8.
- Every Epic gets one Story in the system test repository (the repository of type `tests`,
  `skillspoke-tests` in this project), written by the System tests step between Specs and Stories
  and Tasks (`orchestrator/flows/system_tests.py`), because the Testing Standard places the
  functional and system integration tests there, maintained by build Tasks and run after the
  Stories they depend on deploy. Its items are one functional test item per requirement of the
  PRD (`FT-<requirement key>`), whose text the Story's contracts document copies so the build
  never reads the PRD, and one system integration test item per dependency one Story's repository
  context records on another Story of the Epic (`SIT-<n>`), naming both Stories' contracts
  documents. The step writes the Story's spec documents itself (no spec author and no review:
  the items restate what the PRD and the reviewed specs already state), with a span and an
  elements file of its own (artifacts `tests span` and `tests elements`, which
  `elaboration_files.span_files` hands the Story's later steps instead of the Epic's span), and
  plans the Story bead write, which plans the Story's Tasks container under Tasks. Each Task of
  the Story names under `runsAfterStories` the Stories, by elaboration key, its tests need deployed;
  its build writes the tests and checks that they load and are collected, and never runs them.
  No Story is planned when the PRD states no requirement and no Story depends on another, nor when
  no system test repository is present, which is a `span-problem` finding of the Epic.
  `orchestrator/add_system_tests_step.py` adds the step to the journal of an Epic written before it
  that has not finished its Tasks.
- An elaboration writes one Spec and one Story per repository. Work a correction adds later goes in
  the Epic's open Story for the repository, or in a Spec and a Story of its own (section 9).
- One Spec and one Story per repository, and Tasks under each Story, are stated by
  [requirements/pipelines.md](../requirements/pipelines.md) and the vault's `docs/sdlc/sdlc.md`.
  The matrix records no Story and no Task (the owner: "The matrix does not include stories and
  tasks (it isn't a build tracker)"; [requirements/matrix.md](../requirements/matrix.md) R40).
- "Not perfect", the owner: "This is not an easy or perfect processess to keep track of, and even
  the verification flag concept isn't perfct, but it help us to know whether what is currently
  buit matches the architecture and design."

## 7. Many Epics elaborated before anything is built

**Subject:** several Epics passing through elaboration while nothing is built.
**Scope:** across Epics, over time.
**Purpose:** that approved does not mean built, and that each later Epic starts from what earlier
Epics approved.
**Boundary:** the build of any of them is not drawn.
**Sources:** The owner: "at any point in time, and Epic progress through the pipeline and
change the architecture. In fact we can process 20 Epics through elaboration with out building
anything. Verification is the only way to prove tht the architecture is likely to work." and
"each learnine piece of information is to help the next step in the pipelines."

```mermaid
sequenceDiagram
    autonumber
    participant E1 as Elaboration of Epic 1
    participant E2 as Elaboration of Epic 2
    participant E20 as Elaboration of Epic 20
    box Stores
        participant A42 as arc42 (vault)
        participant MX as matrix
    end

    E1->>A42: reads effective documents
    E1->>MX: reads what is known
    E1-)A42: changed documents, in-review, then effective
    E1-)MX: Epic 1's entries approved, not verified
    E2->>A42: reads, including what Epic 1 made effective
    E2->>MX: reads, including Epic 1's approved, unverified entries
    E2-)A42: changes a document Epic 1 also changed, effective to in-review to effective
    E2-)MX: Epic 2's entries approved, not verified. A shared entry Epic 2 changed is approved again with Epic 2
    Note over E2,E20: Epics 3 to 19 the same
    E20->>MX: reads twenty Epics' approved entries, none verified
    E20-)MX: Epic 20's entries approved, not verified
    Note over A42,MX: nothing built yet, so nothing verified. Specs written now cover everything since the last verified version
```

Step 8 ("approved again with Epic 2") follows [requirements/matrix.md](../requirements/matrix.md)
R57: a later Epic's change clears the approved mark until that Epic's architecture is approved.

## 8. Task decomposition

**Subject:** turning each Spec into its Story and the Story into Tasks.
**Scope:** from written Specs to Stories and Tasks in beads, ready for the build.
**Purpose:** one Story for each Spec, each scoped to one repository, and Tasks detailed enough that the build
decides nothing that was decided upstream.
**Boundary:** the build of a Task is in [build](pipelines-build.md); the order the driver works
Tasks in is in [driver](pipelines-driver.md).
**Sources:** the vault's `docs/sdlc/sdlc.md`: "A Spec and its Story are created together - one
Story bead per Spec, scoped to exactly one repository. A PRD whose work spans several repositories
yields one Spec/Story pair per repository, all beneath the single Epic." and "User stories in the
SkillSpoke SDLC are recorded ONLY as Beads issues, produced at task decomposition".
[requirements/pipelines.md](../requirements/pipelines.md): "the Tasks under each Story, scored and
ordered". [requirements/matrix.md](../requirements/matrix.md) R41: "A Task states in full what it
builds, using the matrix's ids for the stack, the components and the shared capabilities".
"the task should be detailed so that the build doesn't need to guess or interpret or decide
on how to do anything that was already concluded upstream in the elaboration (and architecture)
pipeline. And when I say task, I also mean spec.", "all details do not need to be copied into the
tasks and specs (file paths, URLs, etc. can be used to point to the more detailed information)",
"I don't want to encourage an agent to start naming things, when the names should have already
been provided in the task (or spec).", "The matrix does not include stories and tasks (it isn't
a build tracker)".
The architecture, spec and Tasks writers do not enforce coding.

```mermaid
flowchart TD
    s(["Specs written, one per repository"]) --> each["For each Spec"]
    each --> story["Spec and its Story created together - one Story bead, one repository, under the Epic"]
    story --> dec["Task decomposition, for example task-decomposer, splits the Story into Tasks"]
    dec --> size["Each Task is one coherent change in one repository that one build run can make and test"]
    size --> content["Each Task states what it builds with the matrix ids for the stack, components and shared capabilities, the names and decisions recorded upstream or pointers to them, and links to its Spec and to the full architecture and design of its component. It may restate any fact the architecture, design or Spec states, implementation standards included, citing the Spec section; it states no implementation choice they do not state and no description of the code a repository holds today"]
    content --> order["Build dependencies between Tasks found from the matrix: a Task depends on another that builds an entry it uses, such as a stack, a library or an SSM parameter. Recorded as dependency edges in beads"]
    order --> score["Tasks scored and ordered"]
    score --> write["Story and Tasks written to beads. The matrix records neither"]
    write --> more{"Another Spec?"}
    more -->|"yes"| each
    more -->|"no: every Spec has its Story and Tasks"| done(["Tasks ready for the build"])
```

Decisions in this diagram, each for one reason:

- No separate review of a Spec: the spec writer writes from approved, reviewed architecture, and
  later steps trust earlier ones (the owner: "I need more fault-tolerance for the pipeline, and
  need more trust.").
- A Task is one coherent change in one repository that one build run can make and test, because a
  larger Task fills an implementer's context, which the owner names as the cause of poor results.
- Build dependencies come from the matrix's links, so no scan is needed (plan item 1.13), and are
  recorded as beads dependency edges, because beads carries build order and the matrix holds no
  Task.
- Task context includes dependency links from the entries being built and their containing
  stacks. The decomposer discovers real external producer Tasks in those upstream stacks as
  well as same-stack overlapping work, records justified prerequisites in `blockedByExternal`,
  and leaves resource creation to the producer's normal build and deployment. A `built` or closed
  producer Task alone does not establish that a required resource is deployed.
- Elaboration defines the tests the project's Testing Standard places in it ("When each kind is
  written and when it runs"): a Task's acceptance criteria define its unit tests, and a Story's
  specification defines its repository's deployment validation tests. The build writes both
  ([build](pipelines-build.md)); the deploy runs the deployment validation tests
  ([deploy](pipelines-deploy.md), section 3).
- One Epic builds a matrix entry and every other Epic uses it (the owner: "If one Epic builds
  something that another Epic needs, then the second epic should just use the first Epic's
  work."). The span step marks each item whose entry a Task of another Epic already builds (any
  status) with that Epic's Tasks (`builtBy`, `scripts/portfolio/buildowner.py`); the owner is the
  Task whose build started, else the earliest written. This Epic never builds such an item again:
  its spec states only this Epic's addition (`buildScope` `addition`), one Task builds that
  addition and records the entry under `adds_to_entries`, unless every spec document lists it under
  `usedAsBuilt` (the Epic adds nothing to it; then no Task cites it), and every Task that cites or
  requires it is blocked by the owner's Tasks. A Task records what it builds under
  `builds_entries`. Two Epics elaborated at once cannot both claim an entry: each Task bead is
  written under the ownership lock after a fresh ownership check, and a change of owner runs the
  span step again alone (`OwnershipChangedError`): it keeps the repository containers it planned
  for the repositories the span still places, drops those it no longer places with their steps
  and records, keys every Story `S<n>` by its repository's place in the span, and sets back only
  the kept containers whose placed items or Story key changed, whose steps then correct their
  files in place. `backfill_built_entries.py` gives Tasks
  written before this rule their `builds_entries` and reports the entries two Epics already
  build, for the owner's cleanup.
- The first Story that touches a repository whose legacy code is not remediated gets one
  remediation Task there, and every other Task of that Story in the repository depends on it,
  because the repositories hold legacy code the effective architecture has not been checked
  against. Its build keeps, fixes or deletes the existing code against the effective architecture
  and the specs, writes the unit tests of the behaviour they specify and brings the whole
  repository's unit coverage to the Testing Standard's threshold. The record is the Task bead
  itself: the bead whose `remediates_repository` names the repository. The task context step
  (`task_decomposition.remediation`) reads beads once: no such bead means the Story needs the
  Task (`remediation.needed`), and the decomposer marks one Task `remediatesRepository`; such
  beads whose build is not complete are `remediation.pending`, and every Task of a later Story
  in the repository is blocked by them. The plan (`hierarchy.settle_remediation`) keeps one marked
  Task first in build order with no dependency of its own and makes every other Task depend on it,
  takes the mark off any other Task, and a plan that needs the Task and has none is a gap the
  decomposer's correction fills. The system test repository's Story gets none.

## 9. Corrections: missing work and wrong text

**Subject:** what the elaboration lane does with one correction record.
**Scope:** from a record a build, a Story deploy (`orchestrator/flows/deploy_corrections.py`: a
repository that must deploy and has no `deploy` task, a Story whose Tasks' work is missing, a fix whose
resolution is `design` or `outside`, a resource name or removal policy stack recovery refuses, a
producer that cannot deploy, a parameter the matrix's publisher does not publish, or a ledger that owes
no deployed run; [deploy](pipelines-deploy.md) sections 1 to 4), the repository span or an
architecture check (a matrix problem, section 2) made to its recorded result.
**Purpose:** missing work is added, or wrong text corrected, in place, while the owning Epic stays done.
**Boundary:** what the build records and how its Task waits are in [build](pipelines-build.md);
attempts, relevant inputs and the owner Epic are in [driver](pipelines-driver.md) section 5; the
record's fields are in `correction-request.schema.json`.
**Sources:** [requirements/pipelines.md](../requirements/pipelines.md), "Three lanes, and the
correction of what a build finds missing or wrong".

```mermaid
flowchart TD
    rec(["A record has something to run, and its owner Epic is done"]) --> kind{"What is needed?"}
    kind -->|"a repository to finish"| create["Attempt the repository's creation"] --> done(["Record done"])
    kind -->|"a matrix problem of an Epic's architecture"| fixlink["correction_architecture: aws-solutions-architect writes one matrix change file; the output check refuses it until atw-matrix check no longer reports the problem"] --> done
    kind -->|"only a dependency"| cyc{"Would the dependency close a cycle?"}
    cyc -->|"no"| apply["correction.apply: write, read back, finish the record"]
    cyc -->|"yes"| loopmap["correction_loops: task-dependency-mapper judges the dependencies that close the loop; one that consumes nothing is removed"]
    loopmap -->|"that opens every loop"| apply
    loopmap -->|"it does not"| resplit["correction_loops: task-decomposer moves work between the Tasks of the loop; a script checks every loop opens and no dependency closes a cycle"]
    resplit --> apply
    kind -->|"anything else"| resolve["correction.resolve: a script looks for Tasks that provide the output; when none does, task-dependency-mapper finds what exists and a script checks each citation"]
    resolve -->|"Tasks already provide it"| cyc
    resolve -->|"the text is no longer wrong"| apply
    resolve -->|"no specification states it, or design text is wrong"| design["correction.design: design facts, then their exact text"]
    resolve -->|"specification text is missing or wrong"| spec["correction.specification: the exact specification text"]
    resolve -->|"a specification states it"| tasks["correction.tasks: only the new Tasks"]
    design --> spec
    spec -->|"work is missing"| tasks
    spec -->|"only text was wrong, or the design needs no work"| apply
    tasks --> apply
    apply --> done
```

- **The flow:** `elaboration-correction` (`orchestrator/flows/elaboration_correction.py`) runs an
  Epic's records one after another, and one record's failure is its own. It never reads or writes
  the Epic's state or journal. Each record has its own journal and work folder,
  `.claude/workflow-runs/correction-journals/<record id>/`. Nothing is written outside that folder
  before `correction.apply`, except the creation of a repository and the matrix entries it needs.
- **An architecture record** (`correction_architecture.py`, kind `architecture`, keyed by the
  owning Epic and the problem's sentence, which names the link and its heading): an Epic's
  architecture check records each problem `atw-matrix check` reports that names no entry of that
  Epic for the Epic that owns it, and each problem of its own matrix left once its corrections are
  spent for itself, so a problem every Epic's check finds is one record. `aws-solutions-architect`
  repoints or removes the link in one matrix change file; the output check applies it to a copy of
  the matrix and refuses it while `atw-matrix check` still reports the problem, and the accepted
  file is applied in one locked update. Its relevant inputs are the problem and each named entry's
  attributes and relationships.
- **Design:** `aws-solutions-architect` decides the facts and `architecture-maintainer` writes
  their text. **Specification:** `api-specification-author` writes the contracts and criteria, and
  `data-model-specification-author` the data model. **Tasks:** `task-decomposer` returns only new
  Tasks, so every saved Task, edge and score stays as it is. For finished code that only needs
  publishing, it returns one release Task.
- **A dependency that would close a cycle** (`correction_loops.py`): the producer already waits,
  directly or through other Tasks, for the consumer, so each needs something the other provides and
  the Tasks' split of work is wrong. Resolve finds each such loop before anything is written and
  saves it with every standing dependency on a chain from the producer to the consumer, the open
  Tasks of the loop and of their Stories, and the texts of those Tasks. `task-dependency-mapper`
  judges, by its edge test, the dependencies of the shortest chain and every one into the consumer
  or out of the producer; one whose Task consumes nothing from the other (work both plan, a runtime
  call, an order of convenience) is removed, and when that opens every loop no other session runs.
  Otherwise `task-decomposer` splits the work again: it moves the consumer's work that needs the
  output to a Task built after the producer, or the provided piece to a Task built before the
  consumer, as exact edits of the Tasks' descriptions and acceptance criteria, with the
  dependencies the move makes unneeded or needs. A script checks that every loop opens, that only
  those Tasks change, that no Task whose build started takes work unless it waits for the record,
  and that no dependency it writes closes a cycle. Apply writes the edits with the record's other
  texts, then removes and adds the dependencies in one write that refuses a cycle; a consumer whose
  work that needed the output moved to the producer or to a Task that waits for it is served without
  a dependency, and the work moved is the result's `moved`, which the consumer's build reads
  (pipelines-build). A re-split is applied only in the attempt that decided it. An attempt that only
  serves later consumers plans the same loop steps and an apply of their re-split when one of their
  dependencies would close a cycle.
- **Work the design does not need** (`correction_replaced.py`): the architect names each exact
  specification text that asks for the output, and the heading that decides otherwise. The
  specification step proves each one, and nothing is authored for the output. `correction.apply` writes
  the design, then records each text as a `wrong-spec` record for the same Tasks, then finishes its own.
  Each waiting Task's gate also waits for those records. They are corrected like any other wrong text.
- **Review:** each text is reviewed once, by `architecture-conformance-reviewer` for design and
  `spec-reviewer` for a specification, and corrected at most once (`correction_review.py`).
- **A published output of a repository that publishes nothing yet** (`correction_resolve.required_stage`):
  the Taskfile of the repository's integration branch declares no `publish` task, so no release Task can
  be planned. The work is planned as built work: the added Tasks make the repository declare the package
  the design names, and the consumers wait for them. The release follows through a `release` record,
  which the consumer's build records when it finds the package unpublished, once the repository's Taskfile
  declares `publish`. Whether it does is part of the record's relevant inputs, so the record is attempted
  again within a run once the task appears.
- **The Story** (`correction_story.py`): the owner Epic's open Story for the repository takes the
  work when nothing of it has been deployed, its files are found, it builds every entry the work
  needs and it has an open Task. Otherwise the work gets a Story of its own
  (`correction_new_story.py`), and a repository it needs is created first. Its title is the
  repository's name, the owner Epic's title and the record's output key (else its id), so it stays
  as short as an elaboration Story's title; the record's statement goes in no title but opens the
  Story's description, in full. An output key is at most 80 characters, and the Story document's
  and the Tasks files' schemas hold every title to the 500 characters `bd create` accepts.
- **Text:** an edit replaces text found exactly once in its original, in every live copy of it or
  in none. A requirements document and arc42 section 2 are never a place that can change.
- **Apply** (`correction_apply.py`) writes the text, the matrix, the new Story and Tasks, the
  dependencies of the waiting Tasks, and the scores last. Each stage first finds what it already
  wrote, so a stopped apply repeats nothing. It reads everything back before the record is done.
  A dependency that would still close a cycle fails the write and the attempt, and the next
  attempt finds the loop again. No closed bead, accepted review or finished step is changed.
- **A failed attempt** is a `correction-failed` finding. The next record runs, and only the Tasks
  that need the failed one wait.
