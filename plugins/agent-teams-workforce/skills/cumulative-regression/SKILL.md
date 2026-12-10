---
name: cumulative-regression
description: Belongs to release, not build; the build pipeline does not use it. Preserve current requirements across PRDs and map affected components to applicable tests and fresh execution evidence through the workflow's cumulative regression artifacts.
user-invocable: false
---

# Cumulative regression assurance

This skill belongs to release regression testing, not to the build: the build pipeline does not
use it.

A passing command proves only what actually ran. It does not establish that the suite covers all current requirements of the changed component. New feature tests supplement the existing valid behavior; they do not replace it.

## Establish the affected requirements

**The scope rule.** This is the one statement of how far discovery reaches; the assessor writes to it and the reviewer checks against it.

1. Read the caller's actual Task, spec, PRD, architecture/contracts, repository instructions and existing tests, plus the prior regression ledger in the assigned repository (`.agent-workforce/regression.json`, with its requirements, mappings and proven tests in one part per component under `.agent-workforce/regression/`). Take the prior ledger as complete for what it records. The ledger keeps only the layers each requirement needs; the previous requirement record the workflow hands you states each other layer as not required. Keep that disposition unless this change or a current source makes the layer needed.
2. Beyond the ledger, follow the components the change edits, and the producers and consumers connected to them by a contract the change alters, to their current requirements in other PRDs and repositories. Use the supplied documentation locator and supported vault access where applicable.
3. Search past the prior ledger for what it already records only where the Task changes a universal or shared component: a shared library, layer, chassis or service other repositories or components consume.
4. Retain every unrelated prior requirement and mapping as not impacted, so no unnecessary fleet-wide rerun follows.

Discovery stops at demonstrated component and dependency impact. A search past this boundary is not required, its absence is no gap, and no speculative fleet-wide infrastructure is built. Regression impact links are evidence relationships, never permission to create or change Epic blocker edges. Epic Beads dependencies govern architecture development order; they do not define build, deploy or runtime order.

**What the Task answers for.** Each requirement carries its origin, and the gate derives the effective one: a requirement the Task's contract cites (one of its requirement ids, or its own spec named with an acceptance criterion or Definition of Done id the Task's bead lists as its own) is task whatever the plan says, and a missing origin is derived the same way. The Tasks of a Story share one spec, so naming the spec alone, or citing a criterion another Task owns, makes no requirement this Task's; a spec name written directly after another PRD's or Epic's slug is that PRD's spec. The Task answers in full for its own requirements (origin task), and the gate runs and checks the coverage of each one the contract cites even when the plan marks it not impacted. An existing requirement binds the Task only as far as the pipeline itself proved it: the regression ledger (`.agent-workforce/regression.json`, written only by a verification that passed) records the tests a completed build saw pass for it, in its `proven` list and in its mappings and execution. Each such proven test must still pass after the change, and a proven test renamed or replaced keeps its `replacements` entry, whose new tests are then proven in its place. Every other existing requirement (legacy behaviour the pipeline never built, or another Epic's unbuilt work) does not bind the Task: a mapped test of it that does not pass, and a required layer of it with no test to map, are recorded as `unmet` for that requirement, for the Epic that owns it, and a failing test no requirement maps is recorded as `unmappedFailing`; none is this Task's failure. Only a requirement that binds the Task (its own, or one holding a proven test) owes a mapping for every required layer. A verification that passes adds every mapped test that passed in it to the ledger's `proven` list, so what a Task builds binds every later Task. Never keep an unmet existing requirement as this Task's obligation because no source supersedes it, and never ask an implementer to build another Epic's requirement.

Record changed components with their actual files, and the sources searched with what they showed. A source reference identifies a real document and requirement or section, not a paraphrase. Do not assume that the newest PRD contains all obligations, that no ledger means greenfield, or that existing tests exhaust the requirements. Missing or inaccessible sources are explicit gaps.

Carry forward every still-valid prior requirement. Supersession requires an explicit accepted requirement or owner decision reference that authorizes the replaced behavior, with the old requirement ID and reason. Neither a new test, changed implementation, assessor preference nor failing old test authorizes supersession. Preserve unaffected tests and assertions. Renames, relocation or consolidation retain equivalent behavioral coverage and an explicit old-to-new test mapping; removal, weakening or newly skipping a test requires source-backed supersession or a demonstrated equivalent replacement.

## One shared artifact contract

The regression artifact has one contract: artifact-handoff's `schemas/regression-plan.schema.json`, whose descriptions define every member, what each layer and run format can express, and which members change after the scope is approved. Write the one candidate artifact the workflow assigns to it and return its reference under the artifact-handoff contract. The workflow checks the artifact against that file and with `scripts/portfolio/regression.py check`, returns the errors for one correction, fingerprints the bytes of every source file before reuse and binds approval to the bytes of the sources outside the repository. A change to one of those approved sources requires reassessment; an in-repository source (the code, tests and tooling the Story builds) is read as built by the final mapping and its review instead, and one the Task deleted stays listed in the final mapping, since the approved scope may not change; a stable path or remembered review is not freshness evidence.

Preserve all still-valid prior requirements and mappings; mark which this change impacts with concrete reasons. Unaffected retained requirements do not trigger an unnecessary fleet-wide execution sweep. A real behavioral change cannot be waved through by marking every requirement unaffected. Assess unit, contract, integration and nonfunctional applicability explicitly: mark required layers and cite source-backed reasons for exclusions. Cross-service API/event/data interactions normally require contract and integration evidence; repository-local unit coverage alone does not establish these interactions. Do not invent a layer obligation with no applicable behavior.

Every required layer is planned to a run the gate can execute, whatever the layer. A requirement that the repository's lint, format or type checks pass is a nonfunctional requirement proved by a run of the repository's own check command whose exit status is its result; a test layer is proved by a run that writes a JUnit report naming the tests. What a run needs before it can run (installed dependencies, a built package, a token its install needs) is declared on the run as its setup, from the repository's own instructions (its `AGENTS.md`, `Taskfile.yml`, CI workflow), and the gate executes it before the run. A capability is a gap only when the repository supports no command for it.

Before Red, establish requirements and layer applicability, and declare the runs that already exist (the repository's checks and its suite) with their setup; mappings for tests still to be written may wait. After Red, finalize mappings to actual tests and declared commands without silently changing the approved requirement/component scope. A legitimate test rename or consolidation is a replacement; the mapping review verifies the old assertion semantics remain covered. Test replacement is distinct from requirement supersession. A mapping names a test by what its assertions cover, as the mapping review below checks.

## Test authoring and execution

A test writer adds to the existing test file that covers the module or behaviour, matching its imports, fixtures, naming and helpers, and creates a new file only when none covers the area. Where an existing test already encodes a criterion, keep it and do not write a second one. Tests synthesize, build or render the thing under test during the run; they never read a committed build output.

When given `regressionPlanPath`, read that artifact and the cited requirement sections before editing. Review, extend and refactor the existing suite while preserving valid earlier obligations. Cover impacted behavior at the appropriate layers, including happy, negative, edge and boundary cases. Keep existing test IDs stable or record equivalent replacement mappings. Tests may pass immediately when behavior already exists; no initial failure is required. Review poor new tests as readily as poor existing tests. A prerequisite in another repository is built by a Task of its own, which maps its evidence there. Never build it here, and never assume that it passes.

Use repository-supported test commands and reporting configuration; do not narrow the whole-suite gate to only the new tests, omit failing tests, or rewrite expected behavior to match the implementation. Report unsupported or unavailable execution/reporting capabilities explicitly. The deterministic gate executes each declared run after its setup and checks its fresh result: in a fresh JUnit report every mapped test of a requirement of origin task, and every mapped test the ledger records as proven, passing; or a check's zero exit status. An agent's claim, a stale report, a test run's exit code alone, a skipped/disabled test, or an unmapped green suite is insufficient. Cross-repository impacts need mapped execution evidence in the owning repository; inaccessible dependencies remain gaps rather than assumed passes.

## Self-check before handing over

The assessor checks its artifact against the review checklist below (Plan review, and in finalize mode Mapping review) before it hands the artifact over, and corrects what fails. These are the checks reviews most often find failed:

- `runs`: a run whose command or setup invokes a program the repository's declared install does not provide (for example `uvx`) has a presence check for it in its setup.
- `source-refs`: every sourceRef and every `sourceFiles` entry names a document that exists, holding the ids the requirement cites.
- `criteria-ownership`: no requirement groups criteria owned by different Tasks; such a requirement is split, one per owning Task.

## Independent review

The review's shape is artifact-handoff's `schemas/regression-review.schema.json`, whose descriptions define every member. Reviewers read source requirements, relevant code/contracts, the prior ledger, changed test assertions and current mappings, never the assessor's prose alone, and check omissions as well as listed entries. Report each finding with its source reference, a verifiable correction that the regression plan contract can express, and the `check` it fails: the name of the checklist item below that it falls under, or `other` when no item covers it (the schema lists the names). The named checks make what reviews find countable, so each frequent `other` becomes a checklist item and an assessor self-check. Do not edit the producer's artifacts or approve your own assessment. The workflow retains the accepted cumulative ledger only after independent approval and deterministic execution evidence; unresolved gaps prevent completion.

### Plan review (before Red)

Check the scope as the regression plan contract states it before any test is written. Each item's name is the `check` a finding under it carries:

- `components`: the changed components and their actual files;
- `discovery`: discovery against the scope rule above, no further;
- `requirements`: every requirement the scope rule reaches, carried forward or new, with each of its four layers assessed from the sources;
- `origin`: each requirement's origin: task exactly for what the Task's contract cites as what it builds, existing for every other. The gate raises a requirement the Task's contract cites to task and derives a missing origin, so neither is a blocking finding; a requirement the Task builds that its contract does not cite and the plan marks existing would let the gate pass without evidence for it, and is blocking;
- `source-refs`: each requirement's sourceRef names a document that exists and holds the exact AC-n and DOD-n ids the requirement rests on, written after the spec or PRD they belong to;
- `criteria-ownership`: each requirement rests on the criteria of one owning Task. A requirement that groups acceptance criteria or Definition of Done items owned by different Tasks of the Story makes the Task citing any one of them answer for all of them, so it is split into one requirement per owning Task;
- `supersession`: supersession, and any test removal, weakening or newly skipped test, backed by an accepted source;
- `runs`: the runs the repository already supports, each with the setup its preconditions need, every program its command and setup invoke included: one the repository's declared install provides, or one the environment must supply (for example `uvx` on PATH) checked by a presence check (`command -v uvx`) in the setup;
- `kept-mappings`: the kept mappings of existing tests.

A plan review does not judge tests still to be written: not their design, not what they will assert, and not whether a mapping's assertions substantiate a requirement. Those belong to the mapping review.

### Mapping review (after Red)

Each item's name is the `check` a finding under it carries:

- `mapped-tests`: every mapped test exists, and its assertions substantiate the mapped requirement. One test may substantiate several requirements only when its actual assertions cover each; a file name, a test count or a collection count is not evidence.
- `replacements`: every replacement preserves the old requirement and assertion semantics.
- `run-collection`: the run commands and report configuration are real and collect the mapped tests; a green subset is insufficient.
- `source-files`: `sourceFiles` covers the actual requirement documents.
- `approved-scope`: the approved scope is unchanged: components, discovery less its free-text `evidence`, requirements less their origin, and `sourceFiles`.

### Severity

A finding is blocking when the artifact as written would let the gate pass without evidence for a current obligation, or would record evidence that cannot exist: a requirement the scope rule reaches that is missing or dropped, a required layer with no run (in a mapping review, no mapping) of an impacted requirement that binds the Task (origin task, or holding a test the regression ledger records as proven), an unsupported supersession or test removal, a run that cannot execute or collect its mapped tests, a run whose preconditions are not declared as setup, and in a mapping review a mapped test that is absent or whose assertions do not cover the requirement, or a changed approved scope. A failing or absent test of an existing requirement no completed build proved is not blocking: the gate records it as unmet for the Epic that owns the requirement. Every other finding is non-blocking: it loses no evidence (for example a flag or reason that misstates risk while the run still executes, a more precise source reference, or a search past the scope rule). The review is approved exactly when no finding is blocking; non-blocking findings are carried with it as notes.

### Re-review

When the brief names a previous review of the artifact, rule first on each of its findings: resolved or not, with the evidence. An unresolved finding that the Severity rule above still makes blocking is raised again as a blocking finding; one it no longer makes blocking (for example an absent test of an existing requirement that does not bind the Task) is resolved. After that, raise a new finding only when it is blocking and concerns content the previous review could not judge: content that changed since the version it read (the brief names that version), or content the correction added. Content the previous review read and accepted or let pass, and that is unchanged since, is not reopened.
