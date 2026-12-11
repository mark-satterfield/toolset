# The pipelines: build

Parent: [The pipelines: overview](pipelines.md)

The build takes a Task under a Story and produces code and tests committed in the Story's
worktree, with its complete repository suite passing. SkillSpoke Tier-1 Stories branch from develop; workspace provisioning refreshes origin/HEAD and rejects another integration base before creating a worktree. A build never creates a repository: while the creation of the Task's repository is unfinished, the Task is held with no worktree until the repository's correction record is done. The Python orchestrator owns ordering,
subprocesses, artifacts, correction bounds and journal transitions. Headless agent sessions do
reasoning, code, test and documentation work. No model session relays a command or parses its
exit status.

Documentation selection records `documentationSelection`. Its dispatcher plans one following
`build:docs-specialist` step per selected agent, passing its `agent` parameter, and the `review`
parameter when the writers correct that review's documentation findings.
An empty selection completes without writers. Each writer records `documentationWork` before
the final independent review of the resulting diff.

## Execution and resumption

`orchestrator/flows/task_to_deploy.py` is the `task-to-deploy` composite. The driver dispatches it
through `orchestrator/run.py`. `pipeline-steps.json` defines the up-front build plan and its
script keys. The shared journal reader/writer and `JournalRunner` preserve each step's UUID,
accepted artifacts and failure. An interrupted build begins at its first unfinished step;
accepted work is not discarded.

The build owns its steps. A Task's journal records only the steps that ran and the steps a step's
result added at run time (a `Completion`'s `add`, `again` and `drop`); elaboration's Task-writing
step creates the journal with that step alone, and a Task with no journal gets one holding the
first up-front step when its build starts (`pipeline_steps.open_journal`). The build runs the
journal's first step not done, so a step a result added or set back runs first. When no step is
left, it adds the next up-front step from the current plan (`pipeline_steps.plan_next`): the kind
after the furthest up-front kind the journal holds, where an up-front step is an outermost step of
a plan kind that no step records planning. The furthest kind counts, so a journal begun under an
earlier plan goes on from where it stands. The new step's inputs are the latest up-front steps of
earlier kinds that record an artifact it reads. After the last up-front step a release Task plans
its release. A step not done whose kind `pipeline-steps.json` no longer defines is taken out of the
journal before the build runs (`pipeline_steps.retired_steps`); a done one stays as the record of
what ran. A change to the build's steps therefore needs no change to any journal. The dashboard
counts the up-front steps still to come (`pipeline_steps.coming`) among a Task's steps.

The driver validates transport arguments for the selected flow, then the shared
`task-build-args.schema.json` validates the build leaf. Its Task brief keeps the Story under
`bead.story` and the design choice under `bead.cdsDesignSource`, matching the actual producer.
Story deploy leaves use their own exact argument definitions. Host execution identity is
separate from leaf fields; obsolete relay and PR-command settings are not sent to Python builds.
The producer-contract checker includes the real dispatch builder/parser and checks the projected
Task fields against the canonical bead metadata.

The build writes and runs only the repository's own tests, inside the Task's worktree. It writes
two kinds of test: unit tests, which test only the repository's code and mock everything outside it,
and deployment validation tests, with no mocks, which the Story deploy runs after each deployment and
the build never runs. No test of the build needs a deployed resource, another repository or a running
environment; system integration, functional and regression tests live in the project's system test
repository and are written by its own Tasks. A Task of the system test repository (type `tests`)
is built the same way with its own writers (`aws-integration-test-writer`,
`playwright-e2e-web-test-writer`, `mobile-e2e-test-writer`): its `test` task loads and collects the
system tests and runs none, the build never runs them against an environment, and it has no
coverage gate. While it has no Taskfile or no `test` task yet, each of its suite steps records
`no test task yet` and passes. The build reads no PRD: the Task, its acceptance
criteria and specification, the TRD, the Story document and the architecture are its contract. The
Task's own tests, its whole unit suite, its deterministic checks and the coverage gate are the
build's verification. `step_journal.record_artifact`, through which every artifact is recorded, refuses a
file that does not exist.

`build_workspace.py` calls the existing git utilities directly to create or reuse the Story's
worktree and independently confirm its repository and branch. Every command pins its working
directory. A Task cannot commit on the default branch or detached HEAD.

`build_sessions.py` plans actual reasoning agents as journal children. Their shared schemas,
facts file and current journal are passed by path. The journal records a shared schema by its
path under the plugin root, and the launch resolves it against the running plugin's root and
hands it to the session as a file, so a journal written under one plugin version launches under
any later one. No file under the plugin root is an input of the step's fingerprint. The facts file carries the role's accepted
evidence, resolved once from the journal: pointers to the requirements and acceptance criteria,
the workspace, the result the role's own agent recorded on its last accepted step, the artifacts
accepted since that step, and the unresolved review findings and test defects, with small values
inline and large ones written beside the facts file; and, by reference only (a path or a value file
beside the facts file), the latest accepted artifact of every other name with its producing step
and role. The journal stays
available for full primary evidence. The journal runner owns session IDs,
resumption, output validation and acceptance. A missing dynamically selected specialist is an
item failure; a missing fixed contract is a pipeline defect. New specialist selections name
bare roster roles without a plugin prefix. Before roster lookup and journal planning, the
shared reasoning boundary canonicalizes saved names with the journal's existing name helper.
The journal, registry, definition lookup and session launcher use the bare name. User and
project sources load so Claude Code applies its definition precedence. This applies to documentation writers, test writers and implementers, including
names retained in accepted artifacts.

A same-agent `Finish` continues the original agent step's semantic contract: its description,
parameters, input artifacts and saved evidence. The continuation retains its own journal ID,
session and completion status. Explicit nested Finish steps resolve to the same semantic origin;
ordinary helper steps keep their own contracts.

## One Task

```mermaid
flowchart TD
    start([Task under its Story]) --> workspace[Create or reuse and verify Story worktree]
    workspace --> delivery[Add the delivery entry points the repository's type requires and lacks]
    delivery --> policy[Write and validate the Task's execution policy]
    policy --> setup[Run the repository's install task and record whole-suite baseline]
    setup --> tests[Select specialists; review, update, refactor or add suite tests]
    tests --> suite[Run the whole suite directly]
    suite --> judgment{Trustworthy behavioral evidence?}
    judgment -->|Poor tests or setup| tests
    judgment -->|Environment prevents verification| stop[Record failure and preserve accepted work]
    judgment -->|Passing behavior or valid product failure| review[Review architecture, correctness, code and test quality]
    review --> needed{Required implementation or warranted improvement?}
    needed -->|Yes| code["Select specialists, develop the Task's own behavior and report missing prerequisites"]
    code --> suite
    needed -->|No| checkpoint[Record Green checkpoint and snapshot]
    checkpoint --> refactor[Review and apply worthwhile scoped code and test refactoring]
    refactor --> regression{Whole suite still passes?}
    regression -->|No| restore[Restore Green snapshot and verify]
    regression -->|Yes| audits[Shared capability and applicable CDS review]
    restore --> audits
    audits --> docs[Update documentation made stale by the change]
    docs --> finalreview[Independent review of resulting code and test diff]
    finalreview --> final[Whole suite and deterministic checks verified]
    final --> commit[Commit through normal hooks on Story branch]
    commit --> follow[Correct the matrix from the committed code]
    follow --> done([Task built; driver sets its status to built])
```

## Delivery entry points

A repository delivers only through the Taskfile tasks its type requires, so a Task's build makes sure
its repository has them before the Story deploys it (`orchestrator/flows/build_delivery.py`). The
type is the suffix of the repository's name, the naming convention's one source; nothing else records
it and nothing infers it from the files. The name is that of the main repository folder, the folder
holding the worktree's git-common-dir (`gitutils.main_repository`), never the worktree's folder name
nor the git remote:

| Type | Entry points |
| --- | --- |
| `-service`, `-infra` | `test`, `deploy` (its stacks through CDK); optional `coverage`, `test:deployment` |
| `-lib` | `test`, `publish` (to AWS CodeArtifact), and `deploy` when it has a root `cdk.json` (a Lambda layer); optional `coverage`, and `test:deployment` with a root `cdk.json` |
| `-web` | `test`, `deploy` (install, build, `aws s3 sync` into the bucket and `aws cloudfront create-invalidation` on the distribution its paired `-infra` repository publishes to SSM; no CDK of its own); optional `coverage`, `test:deployment` |
| `-mobile`, `-extension` | `test`; optional `coverage` (they ship to app and browser stores, never to AWS) |

`test` runs the whole unit suite. `coverage` runs the whole unit suite with line coverage measured
over the whole repository (application code, infrastructure code and deployment code) and writes a
Cobertura XML report (a JaCoCo XML report for Kotlin) to `.agent-workforce/reports/coverage.xml`.
`test:deployment` runs exactly the repository's deployment validation tests against the deployment
that `ENV` and the AWS profile name; `test` and `coverage` never collect them. The optional entry
points are run when the repository declares them; a repository that does not declare one yet is
recorded as not having it yet and is never failed for it. An `-assets` or `-docs` repository, and
the control repository, have no entry points.

`build:delivery-entry-points` runs after the workspace, before the execution policy and Red. It
reads the declared tasks with `task --list-all --json` (`scripts/portfolio/declaredtasks.py`, the one
Taskfile reader) and records `deliveryEntryPoints`. Each missing required entry point becomes the
Task's own work: a CDK `deploy` of a service, infra or library repository goes to `cdk-stack-author`,
a library's `publish` to `python-library-implementer`, and every other one (a web `deploy`, a missing
`test`) to the specialists the implementation lead selects; a declared `coverage` task whose dry run
fails goes to `tdd-unit-test-generator`, and a declared `test:deployment` to `smoke-test-author`. Each `build:delivery-entry-points-work`
session is told the exact tasks to add and why, adds them to the repository itself (a template is
never changed), and never runs them for real. A repository that declares them all adds no work.

The deterministic checks then dry-run every required entry point, and every optional one the
repository declares, on each passing suite, so the Task does not commit until each exists and compiles. A failing dry run stands in for the suite as any
failing check does; routed to implementation, it plans `build:delivery-entry-points` again for that
entry point (repaired even when the Taskfile declares it), then the suite and checks run again,
within the build correction allowance. It is never a hold and never a carried finding.

## Execution policy and evidence reuse

Before the baseline, the build-execution-policy-author writes the Task's execution policy, whose
contract is `build-execution-policy.schema.json`, from the Task's requirements, spec, design,
recorded surfaces and test strategy and the repository's own instructions. It is the build's one
planning session for the Task, not a reviewer of every stage. The build checks the policy, corrects
it within the build correction allowance, and records the identity of the requirements it was
written for (`orchestrator/flows/build_policy.py`).

The build follows the policy only while that identity still matches. Without an accepted,
current policy every stage runs, so an older journal, a refused policy or changed requirements
never skip a check. The policy may omit test work, the shared-capability review, refactoring and the
documentation audit with an applicability reason; the code review, the final review and the
final suite always run. The code review and the final review start
`code-correctness-reviewer` only when a deterministic check fails or cannot decide
(`orchestrator/flows/build_gate.py`): the whole suite exits 0 on the current tree, the Task's
tests were written in this build, and the deterministic checks exit 0. The final suite runs
before the final review for that reason, and a failing final suite goes to its judgment.

The deterministic checks (`orchestrator/flows/build_checks.py`) run on every passing suite of the
green check, the refactor check, the refactor restoration and the final suite: the repository's
`task lint` (lint, format, type checks, and cdk-nag with the template check of every synthesized
template: EC2 security group descriptions and `cfn-lint` errors, `code_checks/template_check.py`), the
commit hooks on the Task's changed product paths (`pre-commit run --files <paths>`, check kind `hooks`,
planned when the repository has a `.pre-commit-config.yaml` unchanged against `HEAD` and the Task has
product paths that exist; a run whose failed hooks only changed the files they checked runs once more), a
`task --dry <entry point>` of every delivery entry point the repository's type requires and every
optional one it declares ("Delivery entry points" below), and, for every Task whatever its type or labels, a real
`cdk synth --profile $ATW_DEPLOY_ENV --context env=$ATW_DEPLOY_ENV --quiet --output <scratch>` of
every CDK app the repository declares (the environment's name is also the AWS profile, so the
check never depends on an inherited `AWS_PROFILE`) (`.code-checks/checks.json` `cdk_apps`, else `cdk.json`),
each followed by the repository's own `.code-checks/template_check.py` on that synth's output (check kind
`template-check`: exit 1 for findings, 3 when it could not run). Any change can alter what an app
synthesizes, and a defect already on develop that the Task did not write fails the deploy all the same,
so the build finds it before the deploy does. A `.code-checks/checks.json` that cannot be
read records a `tooling-finding` (below) and falls back to `cdk.json`. With
`ATW_DEPLOY_ENV` unset the synth check of a repository with a CDK app fails with the handback contract's
lane-wide cause (`LANE_WIDE_CAUSE`); the build never guesses an environment, and the driver stops the
build lane until the supervisor restarts, since every such Task meets the same unset variable.

When every check passes, the build runs the Story deploy's SSM check (`build_checks.parameter_wait`,
through the driver surface's `storydeploy.build_parameter_wait`, the same code as the deploy's `ssm`
step; a release's checks skip it, because a release deploys nothing). Its reads are the deploy's: the
SSM parameters the stacks of the root CDK app read, from the assembly this synth check wrote, or, for a
repository with no root CDK app, those the dry run of its `deploy` task names literally. A parameter
AWS dev lacks that another repository's stack publishes (the matrix), while every producer of it is
being deployed now or waits for its own producers, means the Task waits for the producer: `build_waits.parameters_held` hands it back
`stopped-until-changed` with `holdInputs` whose `parameters` name the parameters, their producers and
their state (`storydeploy.parameter_wait_state`), no failure and no correction record. The driver
(`buildstop.py`) reads that state at most every 300 s and ends the hold when it changes: AWS dev holds
one of the parameters, or where a producer stands changes (its deploy ends, its own wait ends, its
develop branch on GitHub moves, or a Story of it deploys); every supervisor start also releases it.
Every other missing parameter is left to the Story deploy's SSM check, because waiting for it here would
never end: only that check deploys a due producer (never deployed as a producer, or its develop or
deployed commits changed since); it fixes, in the deploy lane, a producer whose deploy from the same
inputs failed; it records the correction of a producer that deployed and verified yet left the parameter
missing, and of a parameter no other repository publishes; and it
names a producer the pipeline cannot deploy (no checkout, no CDK app) in the Story's wait. An SSM
check that cannot read AWS dev, the matrix or a producer's develop fails the step.

Every failing check's output is parsed into findings (`orchestrator/flows/build_findings.py`:
hook or check, file, line, rule, message, for the Ruff, mypy, tsc, ESLint, ShellCheck, cdk-nag, `cfn-lint`,
formatter and large-file formats, and each other reported line as a finding with no rule), written whole to
the step's findings file, and its result names that file (`findings`) and whether the checker could not
run (`unrunnable`: an exit status other than 0 or 1, a traceback, a missing file or command, with no finding
carrying a rule). The checks run on every passing suite of `build:green-check`, of `build:red-check`
once implementers have worked on the Task, of the restored suite and of the final suite. When the
implementers or the refactoring reported in `specConflicts` (their `codeWork` or `refactorWork` since
the Task last waited for a specification correction) a finding the failing check's output names, those
conflicts are gathered as `implementationConflicts` and `build:hook-spec` records the specification
text for the elaboration lane; the Task waits at `build:correction-ready` before any commit and resumes
at its green judgment. Every implementer and the refactoring are asked for `specConflicts`
(`build_hooks.CONFLICTS_REQUEST`). A failing `lint` or `hooks` check (`build_checks.LINT_KINDS`) needs no
judgment: `build_lint_fix.route` records `checkFindings` and corrects it in rounds. A checker that could not run gets
one repair of the worktree's environment per failure in any dispatch (`checkRepair`), and the same failure
after that repair records a `tooling-finding` and holds the Task. Otherwise the first failure since the
Task last waited for a specification correction plans `build:lint-fix`, which hands the findings file,
every finding and the `specConflicts` and `behaviorChanges` it must report to `lint-finding-fixer`, then
the check again. A later failure plans `build:hook-spec` when the fixer reported `specConflicts`; another
round (after an implementation-lead selection when it reported `behaviorChanges`) while each round leaves
fewer distinct findings than the round before (the line number left out), within `build_rounds()`; else a
`check-rejected` finding listing every remaining finding and the Task held until its worktree changes. Any
failing synth or template check whose checker ran (exit status 1, `build_checks.ASSEMBLY_KINDS`) needs no
judgment either: it is the Task's own work even when the failing code predates the Task, so it goes
straight to the implementation lead's selection of the CDK implementer (`_assembly_routed` in
`task_to_deploy.py`), never upstream, never the environment and never a correction record; one whose
checker could not run goes to the suite judge, which routes a failure of the app's own code to
implementation. Any other failing check stands in for the suite as the failing result: it goes to
the suite judge and, routed to implementation, to the implementation lead, which selects the
specialist that owns it (the CDK implementer for a synth, template check or cdk-nag failure); each selected
implementer is given the check's command, evidence and findings file (`failedCheck`), and a failing
delivery entry point's work is given its dry run's output. Then the suite and the checks run again,
within the build correction allowance. When the allowance is spent the Task
is held and not committed, as for a failing suite. A failing deterministic check is never carried
as a tooling or contract review finding; only findings whose correction lies outside the build
are carried. Checks that passed on a content tree, with its SSM check, are recorded and reused while the
tree, the environment, the delivery entry points and whether the coverage gate ran are unchanged.

At the final suite only, after every other check passes, the coverage gate runs the repository's own
`task coverage`, when the repository declares it, and reads its report (`orchestrator/flows/build_coverage.py`). At least 80% line
coverage of the whole repository passes. A lower total is a failing check of kind `coverage` whose
findings name the total (`COV001`) and each file with uncovered lines (`COV002`); it goes with no
judgment to `tdd-unit-test-generator` (`build:red-write` with `correction` `coverage` and the gate's
findings as `coverageEvidence`), which adds unit tests and never excludes code or lowers the
threshold, and then the final suite runs again, within the build correction allowance. A repository
that declares no `coverage` task yet is not measured: the checks record `coverage not measured: no
coverage task yet` in `deterministicChecks` `notes` and pass. A `coverage` task that writes no
readable report is not measured either: the gate's output records `coverage not measured` with the
reason, and the gate passes. A `coverage` task that fails goes to the suite judge, which routes it to
implementation, and the build repairs the entry point through `build:delivery-entry-points`.

`acceptance-criteria-coverage-assessor` judges only a failing suite. The test writers
review the tests of the components the Task changes (the policy's `affectedComponents`), not the
whole suite; each acceptance criterion and definition-of-done item the Task cites has a test that
asserts it, and every test file passes the repository's `task lint`. `build:tests-authored` runs
`task lint` after each writer: findings in the files the writer names in `testFiles` go back to that
writer once, with the findings file, and what remains reaches `lint-finding-fixer` at the next
deterministic checks. A test repair the suite judge asks for (`correction` `suiteReview`) repairs
exactly the test defects the latest `suiteReview` names and changes no other test. Infrastructure work is verified with CDK assertions
and synthesis checks rather than invented application unit tests, and no verification method is
an AWS action.

The test-design-lead selects the test specialists under the policy and the Task's recorded test
strategy, only among the writers of the two kinds of test a build writes: `tdd-unit-test-generator`
(Python, TypeScript, Swift and Kotlin), `consumer-driven-contract-test-writer`,
`data-pipeline-test-writer`, `ml-evaluation-tester` and `security-test-case-designer` for unit
tests, and `smoke-test-author` for deployment validation tests. `build:plan-tests` plans no other
writer, whatever the selection names. A test that fails because it needs a deployed resource,
another repository or a running environment is a test defect, routed `test-repair`. The test-strategy-decider decides only a strategy concern that selection names as
unresolved, and the lead then selects again under that decision.

A passing whole-suite result the build executed stands for a later run only when the policy marks
the suite reusable and the evidence key matches: the work tree's content with its untracked
files (the Taskfile's install task among them), the requirements, the command, the runtime and tool
configuration, the contract
version and the evidence scope. A no-change claim never stands in for that key, and the
post-prerequisite suite always runs fresh. A final review covers only the content tree it
approved. Refactoring is satisfied without a new session when the policy omits it or when the
accepted code review of the exact current tree approved it with no improvement finding. A
correction selects implementers for the unresolved findings of the review that raised them, and
the re-review judges what changed since against those findings.

Every decision to run, omit or reuse a stage is recorded on its step and carried on that step's
event, and the commit records the Task's model sessions, correction steps and decisions, so owner
runs measure what the policy saved.

Correction work is bounded by the accepted outcomes this dispatch recorded in the Task journal
(steps finished since the dispatch began, `build_state.count_in_dispatch`), so a dispatch that
follows a failed one has its full allowance again, with the failing evidence the journal holds. Implementation
and suite-quality correction have three rounds. Running ancestors count only with their own
completed outcome or their immediate agent child's accepted result. A correction round continues
only while it shrinks the failures: a green run of this dispatch that, after a test-repair or
implementation round, fails on the same failing tests or findings as the previous green run of the
dispatch, or more, whatever the round changed in the tree, and a test repair round after which the
red suite fails on as many tests or more, record a `rounds-without-progress` finding that names them and
hold the Task at `build:prerequisites-suite` (`build_correction_wait.stop`): each later dispatch runs the
suite again, and an agent judges it only when its failures or the Task's inputs changed. A runner that
names no failing test is compared by its whole evidence identity. When a step's correction rounds, or
this dispatch's diagnoses, are spent, the step fails with the message `correction rounds spent;
failing tests: <sorted ids>` (or `findings: <sorted ids>`) and the evidence path, never an agent's
wording, so the same failure always reads the same. Only an error stops a build: a failed command or suite, a crash, an exhausted retry of failing work, or a
missing input; the Task is set `built` only when its tests pass, and a stopped build is dispatched again
after the driver's backoff, resuming at the failed step. A review finding is a judgment that something should
change, never an error: an unresolved failing suite or scope check records its evidence and stops,
and a review finding still open when its correction allowance is spent is carried, so no quality
gate is bypassed and none is turned into a stop. An empty implementation selection
accepted before the latest suite judgment or code review is replaced by one fresh selection for
the current failures and findings. An empty implementation selection made for the current
judgment and review while the suite fails goes back to the implementation lead once, which is asked
to select at least one specialist; when it selects none again, no agent in the roster covers the
failing tests: a `roster-finding` names them and the Task is held until an agent definition under
`agents/`, its inputs or its worktree changes (`build_waits.roster_held`). The repository-setup
selection is asked again the same way. With the whole suite passing, what remains is review findings, so the implementation findings are
carried with that rationale and the build continues to Green. Passing tests alone do not override
an unapproved review while an implementer is selected for its implementation findings.

Code review findings identify the owner of each required correction: implementation, tests,
documentation, tooling or contract. A re-review judges only the artifacts changed since the previous
review against its unresolved findings, and does not raise again a finding that was carried or that
the contract or the tooling owns. Each review records how many required findings it leaves for the
Task's test, documentation and implementation specialists (`codeReviewOpen`); a re-review that leaves
as many, or more, ends the correction rounds, and its findings are carried. Legacy findings receive one fresh ownership review, never a filename-based
classification. Test findings receive a fresh test-specialist selection, author fingerprints,
factual suite execution and independent re-review, within the build correction allowance. An empty
test-specialist selection with its rationale is the judgment that no test specialist can make the
correction (for example a criterion only a person could perform): the test findings are carried
with that rationale, the tree and governing sources are recorded, and the re-review of that
unchanged tree under unchanged sources carries them again rather than asking for another
correction round.
Implementation findings and suite failures go to the specialists the implementation-lead selects.
Documentation findings (a README, a CHANGELOG, developer documentation) go to the documentation
writers the documentation-lead selects (`build:correct-documents`, then `build:docs-write` with the
review named), within the build correction allowance, and the code is reviewed again; once the
allowance is spent they are carried. The implementation-lead is never handed a documentation finding.
Tooling and contract findings are never assigned to product implementers and never stop the build:
they are carried. The same holds for the shared-capability and CDS reviews and the final code
review: their implementation, test and documentation findings are corrected within the allowance, and their
contract and tooling findings, and any finding still open when the allowance is spent, are carried.
A final review whose remaining findings are carried covers the current tree, so the final suite
runs next. An empty corrective selection cannot count as completed work.

A carried finding is recorded as the `carriedFindings` value artifact on the step that decided it,
with its review, owner, severity, detail, location and the reason it was carried. The build
handback lists every carried finding once in `carriedFindings` (kept in the run's `run.json`) and
counts them in its headline, and the dashboard's detail pane for the Task shows them above its step
journal. The build still ends only with its whole suite passing: a carried contract finding that
leaves an acceptance criterion unmet names that criterion, so the Task's record states the criterion
as unmet rather than met.

## Tests and existing behavior

The Task's acceptance criteria and specification, the TRD and the Story document state requirements;
the build never reads a PRD, which elaboration has already turned into them. Specs, architecture
and Task activities provide implementation detail. Tests reflect that full contract in the existing suite; a Task is not
itself a replacement requirements document.

Test specialists consider happy paths, negative cases, edge cases and boundaries. They may
review, update and refactor existing tests as well as add new tests. Tests are code, and newly
written tests can be poor. A failing suite therefore receives a quality judgment before its
failure is treated as missing product behavior. The accepted route distinguishes test repair,
product implementation within the Task, missing upstream producer output and environment failure.
When the failing tests belong to more than one route, the judgment lists each route with its failing
tests (`groups`) and the failures this Task owns go first: test repair, then implementation; an
upstream or environment group is diagnosed only once the owned groups pass.
An upstream judgment cites the actual failed execution and missing producer output, names its
owning component or repository, and says whether it must be built or its package published.
It does not invent producer Task IDs or send the consumer implementers work owned by a producer.

An upstream or environment judgment appends one targeted `task-dependency-mapper` diagnosis using
current tracker, repository and readiness evidence. The result names, each by itself and on any
route, every real producer Task with its parent Story and whether its output must be built or its
package published, every consumed output no Task builds (`missing`), and every exact specification
text that is wrong (`wrongSpecs`). A wrong text's file is a specification or design document, or the
Epic's Tasks file (`tasks-<slug>.json`) when the text is a Task's; the output check refuses any other
file, and the correction of a Tasks file's text changes the bead fields that quote it
(`correction_copies.py`). A real producer is named even when depending on it would close a
cycle; the elaboration lane decides that case: the Tasks' split of work is wrong, so it splits
their work again until the dependency is acyclic (pipelines-elaboration section 9).

The build only records. `build:prerequisites-diagnosed` writes each problem as a correction record
(`build_corrections.py`, one file in `.claude/workflow-runs/corrections/`) with the Task that needs
it. It writes no dependency, Task, score, design or specification: only the elaboration lane does,
as a small addition to the owning Epic, which stays done. An entry the tracker, the matrix or the
files contradict is refused alone, as a `prerequisite-carried` or `contract-finding` finding, and
the others stand. A `missing-work` diagnosis that names no exact work or text is made once more.

While a record is not settled for the Task, or a Task it needs is open, the Task stands at
`build:correction-ready` (`build_correction_wait.py`), which starts no agent. The dispatch hands
back `stopped-until-changed` with no failure and gives its slot back, and the step stays planned.
When a correction finds that the design does not need a missing output, the gate also waits for the
`wrong-spec` records that replace it. A record that has left the Task waiting longer than
`ATW_CORRECTION_STALL_HOURS` (default 24) gets one `correction-stalled` finding for the Task that
names the record and its lane state (its status, its attempts and the last one's outcome); it
dispatches nothing.
The Task keeps its bead, journal, branch and work. Once what it waits for is there, the same step
brings in the finished work, plans the upgrade to a released package, and continues at the step
that failed. Text the elaboration lane corrected is recorded as `correctedText`, so the next
judgment sends a test that holds the old text to its author. Work the elaboration lane moved out of
or into this Task to open a dependency cycle is recorded as `movedWork`, so the next judgment sends
a test of work moved out to its author as well, since the Task it moved to builds and tests it, and
treats work moved in as this Task's own. Wrong text the suite does not depend
on holds nothing. A record whose owning Epic is ready or in progress waits for that Epic's
elaboration, which may write the missing work itself.

A passing suite does not prove that a Task has what it needs, so missing work that is reported is
diagnosed the same way before the build goes on (`build_reported.py`). A report is a prerequisite
any session that changes files returns in `prerequisites` (for the implementers and the refactoring,
the latest ones), or a blocking contract finding, in a code, CDS or final review, that names no exact
wrong text. `build:green-check`, `build:code-reviewed`,
`build:audit-reviewed` and `build:final-review-checked` take the reports. The refactoring's is taken by
a second `build:refactor-check` step, after the suite is judged and any restoration is done. When
the Task lacks work it depends on, that work is brought in first. The refactoring's report is then
taken again, because the refactoring does not run again. After the implementers' or a review's
report, the implementers or the review that reported it run again.

The other sessions are the documentation writers, the commit hook fixer, the correction of the
repository's declarations, the package upgrade and the release correction. The final suite
(`build:final-suite`, `build:final-suite-checked`) takes what they report before its own review and
suite. `build:commit` commits nothing while one of them has reported something since the latest
final suite: the final suite runs first, then the commit. Once the Task is being released,
`build:release-checks` takes it, after it commits any correction and before it tests. Such a report
is taken once (`reportTaken`), except one that holds the Task. Where nothing is reported, no
session, review or suite is added.

What the diagnosis records holds the Task at `build:correction-ready`. Afterwards the implementers
continue, or the suite and the review that reported it run again; the suite, the code review and the
final review follow a refactoring's report, and those and then the final suite follow a report the
final suite takes. After a report the release checks take, they run again. A diagnosis says that
nothing is missing with route `prerequisites` and no producers. It goes once to the implementers who reported; after the report of
the refactoring or another session the build goes on, and a review's finding is carried. One that
says work is missing but leaves nothing to wait for is a finding and holds the Task until an input changes. A report is
diagnosed once for the Task's inputs and what it names (the repositories, or the review's
findings), not for each work tree. While the Task's inputs stay the same, what one session had
diagnosed is not diagnosed again when another session reports it.

The suite runs again after a diagnosis only when something the failing tests depend on changed: the
repository's declarations or specification text corrected, a prerequisite Task finished, or the
diagnosed environment cause observed cleared. When a diagnosis leaves nothing to wait for and
something this Task can change (a `prerequisites` or `repository` route), the failure goes once to
the implementers with the diagnosis as feedback, recorded as `prerequisiteHandoff`: the implementers
already selected, or the implementation lead's selection; in Red, before any implementer is
selected, the build continues to its own selection. When it leaves nothing this Task can change,
the finding is recorded and the Task is held at `build:prerequisites-suite`: each later dispatch
runs the suite again, and an agent judges it only when its result or the Task's inputs changed. A
failing install with nothing left to correct does not stop the build: the baseline is measured
without it.

`build:prerequisites-diagnosed` records each applied diagnosis's inputs fingerprint as
`prerequisiteFingerprint`: the hash of the phase, what fails (the sorted failing test ids, or the
failing check's finding keys; the work tree for a failing baseline install or a runner that names no
failing test), the Task's content, blockers and specification files, and the settled records it
waited for, never the judgment's wording. An implementer's edit that leaves the same tests failing
is the same failure. Each dispatch makes at most `build_rounds()` diagnoses. A failure
on inputs already diagnosed, in any dispatch, is not diagnosed again, and an unrelated bead change
is no new input. A new round is placed directly after the round that started it, under the nearest
ancestor outside every prerequisite round, so it runs before the steps already planned there and
the journal never grows deeper round by round.

A failure whose cause is the Task repository's own declarations (a dependency manifest, lock file,
override, peer-dependency conflict, or a test configuration naming a package no manifest declares)
is routed `repository`, not `environment`: it is build work in the Task's worktree. After its
fingerprint is recorded, `build:repository-setup` has the implementation lead select specialists,
each corrects only those declarations in a `build:repository-setup-work` step, and
`build:repository-setup-done` resumes the build. A failure found at the
baseline then reruns the baseline, whose install task installs the declared dependencies; a
failure a suite judgment routed reruns and reassesses the suite when the correction
changed the work tree, and is handed to the implementers when it changed no file.
`build:repository-setup` records the work tree's content before the correction
(`repositorySetupTree`), which tells whether the correction changed a file. When the content changed, or a journal recorded none, the Task continues as
it does when missing work has arrived, so the changed tree is reviewed and its suite is run before
it counts as reviewed. Unchanged content is handed off as when nothing is missing. An empty
selection is asked again for at least one specialist, and a second one holds the Task with a
`roster-finding`. `environment` remains for a cause outside the repository (a missing tool
or runtime, credentials, network or service availability); it is a `prerequisite-carried` finding
and the Task is held at `build:prerequisites-suite`, with no implementer, until its inputs change. An
install failure at the baseline on inputs already diagnosed is a `prerequisite-carried` finding,
and the baseline is measured without it.

A producer whose output must be built or published holds the Task until the producer Task is
`built` (or closed by the owner): a release Task is set `built` only on the proof of what its
published version holds ("Releasing a package"). The build's tests need nothing deployed, so no
deployment holds a Task. Accepted history is retained.

An empty implementer selection is reassessed only after its recorded test/tree fingerprint
changes. One appended whole-suite run and independent code review then use the normal selector.
The same tree digest is not reassessed twice, and the build correction allowance bounds changed
trees. This refreshes a decision made before a repository repair without resetting completed
journal steps.

Structured `buildPrerequisites.producers` from decomposition is stored as the canonical
`build_prerequisites` metadata object, the evidence of the dependencies elaboration writes for the
Task. The dependencies alone decide when the Task can be selected. Older Tasks without that field
are not retroactively assigned guessed dependencies; a diagnosis of the Task that needs one records
it, and the elaboration lane writes it, splitting the Tasks' work again first when it would close a
cycle.

Build artifact readers expose recorded facts from completed steps and running structural
ancestors only, through one accepted view per journal revision and step
(`core/journal_views.py`); a new revision builds a new view. An ancestor's own deterministic completion already accepted those artifacts,
even while its children keep it running. Running siblings, future steps and raw unvalidated
session outputs remain excluded; invalidation clears the source artifacts through the normal
journal operations.

Passing required behavior is valid evidence. The build manufactures no Red, performs no
sabotage and requires no test-the-test demonstration. Passing tests still leave architecture
conformance, correctness, quality and best practices to review. Refactoring receives an
opportunity every time; a justified no-change result is valid when no improvement is warranted,
and an accepted assessment of the current tree satisfies the opportunity.
Changes stay within the assigned behavior and its prerequisites.

`build_suite.py` uses an already recorded suite command or the repository's explicit Taskfile
`test` task, read with `task --list-all --json` (`scripts/portfolio/declaredtasks.py`, the one
Taskfile reader of the build). A genuinely unstructured or conflicting declaration receives one configuration
judgment, whose result is recorded and reused. No test framework command is guessed. Commands
execute through `Tools.command`; full stdout, stderr and exit status remain in evidence files.
A zero exit alone does not establish behavioral coverage: the Task's own tests assert its
acceptance criteria, and fresh execution evidence remains required.

## Prerequisites and shared capabilities

A missing prerequisite service, library or infrastructure is built by a Task of its own, in its
owning repository. The build of the Task that needs it records it as "The build only records"
above describes, and waits with no slot. It takes a behaviour a shared capability provides from
that capability rather than writing it locally. A consumer pin or lockfile is never changed ahead
of publication.

Shared-capability review considers the capabilities named by the Task's matrix IDs
(`matrix_elements`). The matrix is a best guess the build corrects from the code, so every
finding of this review is a note: divergence is never a build failure, starts no correction round
and gives implementers no work. `build_reuse.py` first runs `check-reuse` in process against the changed
source files of the Story worktree (suffixes in `matrixreuse.SOURCE_SUFFIXES`, outside the
pipeline's `.agent-workforce` folder, so test reports and logs are never read): a line that does what a capability provides, a relied-on
capability nothing references and an id the matrix does not hold are notes it settles. A duplicate
is a note too: the owner's architecture constraints (arc42 section 2) hold no general rule that
code must use shared components, and the duplicate signals are the matrix's own guess. A capability the Task's own repository provides is not checked, since
its definitions there are its implementation, and neither is what a feature that only consumes
such a capability is supported by, when another repository realizes that feature too. A product
definition (test files are not read) whose name shares two words outside `matrixreuse.STOP_WORDS`
with a provided behaviour is a candidate match, recorded as a note with the capability item it
matches. The audit step records the review itself, always, by script, and starts no agent. UI work is
reviewed against the Task's stated supplied bundle or live CDS source; its blocking and warranted
improvement findings receive bounded implementation and re-review.

After the commit, `build:matrix-follow` (`build_follow.py`, `matrixfollow.follow_code`) fetches the
repository's `origin` and makes the matrix follow the committed code under the matrix's lock, for
features wholly in the worktree's repository only. It drops a relied `provides` item whose use
signals occur nowhere (not in the worktree, the integration branch or any Story branch) from the
architecture-side `supportedBy` (unlinking it when none is left) when no other Task still builds
the feature (open, or closed in another Story not closed yet). It adds an item the code (not the
comments or docstrings) of the Task's changed product files uses through a code-shaped signal,
and no reached relationship records, to `relies` of the relationship from the Task's one
wholly-local feature, or links it from that feature. A wrong removal is worse than a stale guess:
everything else that diverges, and a use shown only by prose signals, is recorded as deferred with
its reason, and ids the matrix lacks as unknown, in the `matrixFollow`
value. Only a matrix read or write that cannot be made fails the step.

## Commit and completion

The build checkpoints a verified Green state before refactoring. A regressing refactor restores
that snapshot and verifies the suite again. Before final commit, an independent reviewer inspects
the resulting code and test diff, and the complete suite and the deterministic checks pass. A restored or final suite that fails is never rerun as it stands: it is
judged and routed as Green routes it, to the specialist that owns the failure (a failing lint or hooks
check goes to `lint-finding-fixer` with no judgment), and the final suite runs again after the
correction. Only once this dispatch's correction rounds are spent does the
build stop, and the next dispatch starts again at the implementer with a fresh allowance.

Repository hooks run normally at commit. When the hooks reject a checkpoint commit (`build:commit` or
`build:refactor-snapshot`), the fixes the hooks made to the paths the commit staged are staged again and the
step records `commitHookRejection` (the failing hook ids, their trimmed output, the command evidence and
`autoFixed`). Its correction (`build_hooks.py`) takes the first route that applies:

- Every failed hook only reported that it modified files: the step commits again at once, with the hooks'
  edits staged and no fixer, once per step and dispatch.
- No round yet since the Task last waited for a correction of its specification: `build:hook-fix` writes
  every finding (`build_findings`, none trimmed) to `hook-findings.json` beside the step's evidence and hands
  that file and every finding to `lint-finding-fixer` (smallest change that satisfies the rule and keeps the
  tested behavior and the approved specification's public contract; structural changes allowed; no rule
  suppressed or reconfigured), and the step commits again. A recorded rejection whose `build:hook-fix` step
  is not done is no round.
- The fixer reported `specConflicts` in its `hookFixWork` (the finding's line of the output, the
  specification document, its exact text and why no code that meets that text passes the rule, with the
  change to the text that would let it): `build:hook-spec` (`build_hook_spec.py`, which takes the work
  artifact, the rejection or findings artifact and the step to resume as parameters, so the lint fix uses it
  too) turns each conflict whose finding the checks still report into a `wrong-spec` correction record in
  `.claude/workflow-runs/corrections/`, whose authority is a plain-text copy of the checks' full output and
  whose reason asks the elaboration lane to correct the text so that the code it requires passes the
  checks. The Task waits at `build:correction-ready` with `holdInputs`, like every correction wait, and
  resumes at `build:green-reviewed`.
- `build_rounds()` rounds are spent, or the last round left no fewer distinct findings than the round
  before it (the line number left out): nothing is committed, the step records a `commit-hook-rejected`
  finding listing every remaining finding, and the Task hands back `stopped-until-changed`, no failure,
  with its `hold`: the worktree the step uses and any refs that also matter. The driver holds it until one
  of them changes, and the next dispatch runs the step again.
- The fixer reported `behaviorChanges` (findings whose only fix changes tested behavior or a public
  contract): the implementation lead selects the specialists that own them, `build:plan-code` runs their
  work, and the step commits again.
- Otherwise the fixer gets another round, and the step commits again.

The fixer never suppresses, reconfigures or asks for a change to a rule or to the checks' configuration:
loosening the checks is never a resolution.

A hook that could not run reported no finding (`build_workspace.hook_failure`): a failed hook whose exit
status is not 1 (the repository's `.code-checks/run.py` exits 3 when a check could not run: its environment
or tool missing, or the tool failing with a status that is not a findings status), whose output is a
traceback, a failed `[Errno` or a missing file with no finding carrying a rule, a hook whose program
pre-commit cannot find, or pre-commit's own error. No fixer works on it: the committing step records
`hookRepair` and repairs the worktree's environment (the Taskfile's `install` task when it declares one,
then `pre-commit install-hooks`) and commits again. Each failure (the hooks and their output) is repaired
once in the Task's whole journal, in any dispatch. When the same hooks still cannot run with the same
output after that repair, the step records a `tooling-finding` naming the hooks and their output and the
Task is held until its worktree changes: only the repository's tooling owner can correct it.

A `tooling-finding` (`build_carried.record_tooling`) is the finding of a problem only the repository's
tooling owner can correct: a hook or check that still cannot run after its repair, an uncommitted hook
configuration, a `.code-checks/checks.json` that cannot be read, and a review finding the build carries to
the tooling. It names the repository, the subject, the problem and the evidence, and is recorded once per
finding text per repository in the Epic's `findings.jsonl`.
A check configuration committed broken is repaired only by
`polyrepo checks-sync`, so such a Task holds on its `tooling-finding` until its worktree changes. An
uncommitted change to a tracked `.pre-commit-config.yaml` makes pre-commit refuse every commit, and no fixer
may change that file, so the checkpoint stages and commits nothing and the Task is held the same way at once,
with a `tooling-finding` holding the configuration's diff and naming the file and the route its change
takes. An implementer never edits a tooling file, and a check's finding is fixed in
the code, never by changing a check. Any other git failure of the commit, remaining
product changes, or modified preserved tooling after the hook is a recorded work failure. A failed command's
message states the error its JSON output reports, else its own error output, first and its evidence file last. Hooks are never bypassed.

Story checkpoints commit explicit product paths only. Instruction files, `.claude/`, and canonical
code-check configuration are Tier 2, including checker-owned sections of mixed configuration
files. Unrelated tooling changes remain byte-for-byte unchanged in the worktree and index and
are named as preserved, undelivered tooling in checkpoint evidence. A mixed configuration change
that requires both owning flows stops with an actionable pipeline ownership error: deliver its
tooling through a separate main worktree and integrate it before the product checkpoint.
Preserved tooling dirt is not a failed product checkpoint or evidence of tooling delivery.
Test reports under `.agent-workforce/reports/` are transient run output, never product: a
checkpoint leaves them uncommitted.
The rule is public: `build_workspace.classify_tooling_paths` states it once, the checkpoint commits
by it, and `orchestrator/tooling_paths.py` prints it for a caller outside the plugin (the
pipeline-contracts skill, "The build's tooling-path rule").

The Task's build sets no matrix approval or verified gate. The Story's deployment follows only
when its Tasks are built, as described in [deploy](pipelines-deploy.md).

## Finished work from other Tasks

`build:integrate` (`build_integrate.py`, `build_integration.py`) brings the finished Tasks of the
repository that a Task depends on, directly or through others, into its worktree. No Story has to close,
merge or deploy first. A worktree is used by one process at a time: a build, the deploy integration, the
deploy fix and the built-version comparison all take its lock (`build_tree.WorktreeLock`).

- **The commit.** A producer's commit is the one its ref `refs/atw/tasks/<task>` keeps, else the one its
  journal records, else the newest commit on its Story's branch that names the Task. With none, the
  integration branch is merged and a `prerequisite-carried` finding is recorded once.
- **When.** Before the first baseline, where a wait ends, and at every safe point (`build_integrate.before`):
  a failing suite before it is judged, a failure before it is diagnosed, the final suite, and
  `build:commit`. After each of them the suite, and any review of the changed tree, runs again. A
  dependency added to a started Task takes effect at its next safe point, and no Task commits without the
  work of every Task it depends on.
- **Waiting.** Nothing is brought in while a Task it depends on is open, or while a producer's work shares
  a commit with an open Task's work (a commit names every owner in `Atw-Task` trailers). The Task hands
  back `stopped-until-changed`, with hold inputs that name those Tasks (`build_waits.py`), no failure and
  no build slot, and the driver holds it while none of them changes.
- **Only finished work.** A commit is merged when everything it brings is finished Tasks' work. Otherwise
  only the finished commits are picked. A finished merge commit that holds more than git's own merge of its
  parents is picked whole, so the resolution its Task tested arrives with it. The result is read back.
- **Conflicts a rule decides** (`conflict_rules.py`). The regression ledger is merged by entry and field
  against the version both sides came from (`regression.py merge-ledger`), so a pick never takes in an
  unfinished Task's entries. A version-line conflict keeps the higher numeric version; only a release sets
  the version that is published. A `uv.lock` is ours, locked again with exactly the versions that only the
  other side moved or added.
- **Any other conflict** goes to one `code-refactoring-specialist` session
  (`build-integration.schema.json`). Before its resolution of a pick is committed, every line it adds is
  compared with the lines of the unfinished commits the pick leaves out. A resolution that holds one is
  corrected once. When it still does, or the specialist names the unfinished Task the change cannot work
  without, a missing dependency is recorded for the elaboration lane (`core/corrections.py`, one file in
  `.claude/workflow-runs/corrections/`). The attempt is kept under `refs/atw/set-aside/`, the worktree is
  free again, and the Task waits for that Task. The build writes no dependency. A conflict the session left
  unresolved goes back to the specialist with only the paths still unresolved, while those paths are fewer
  than, and among, the paths it was last handed, up to `build_rounds()` sessions in a dispatch; a set that
  does not shrink holds the Task until its worktree changes. The comparison is by line, so it cannot
  find unfinished work that was rewritten, or lines shorter than twelve characters.
- **The Task's own parked work** (`build_tree.py`). Another Task's uncommitted work in the worktree is
  parked under `refs/atw/parked/<task>` and put back, uncommitted, when that Task uses the worktree
  again. Where it conflicts with the commits made since, the conflict is resolved like any other, and the
  record `atw-unparked.json` in the worktree's git directory says the work was put back, so it is never
  applied over its resolution again. The parked ref goes only when the worktree holds all of the parked
  work: a parked change the tree lacks on a path the commits since left alone is put back from the ref,
  and one whose resolution kept the committed side stands as resolved, with the parked commit kept under
  `refs/atw/set-aside/<task>/`. Putting parked work back never fails, holds or stops the Task.
- **Hooks.** When the hooks reject a merge or pick, the operation stays in progress, and the fixer's edits
  are part of its commit. Hooks that could not run are repaired and the commit is tried again, as for a
  checkpoint.

A failed refactoring is taken out the same way: its uncommitted product changes are kept under
`refs/atw/set-aside/`, and a commit another Task of the Story made in the meantime stays.

## Releasing a package

A Task whose `releases_package` names a package publishes it inside its own build, after `build:commit`
and `build:matrix-follow` (`build_release.py`, `release_publish.py`, `release_proof.py`). A release Task
whose steps are all done without a recorded `packageRelease` gets the same steps. Publishing a package is
never a deployment, and nothing here waits for a Story.

1. **A branch of its own.** `build:release-branch` opens `release/<task>` from the integration branch in
   its own worktree, and every later step and session uses that worktree. `build:release-integrate` brings
   in the release Task's commit and its finished producers' commits with the rules of `build:integrate`,
   and nothing unfinished. While that work shares a commit with an open Task's, the release Task waits
   for that Task.
2. **The version.** One session applies the project's version rules. The script reads the registry and
   the remote's tags again. It accepts a version only when it is above every version the registry holds,
   keeps a pending version the rules keep, has no tag yet, and the session changed only the version and
   the package's own lock entry. A refused result is corrected once in a dispatch. What the rules say to
   report holds the Task; no version is ever guessed.
3. **The checks.** `task test` when the tree's Taskfile declares `test` (else the suite command the build resolved) and the
   deterministic checks run on exactly the tree to be merged. A failure goes to the implementation lead's
   selection; a further correction runs while the failing check's problems (its failing tests, else the
   command) are fewer than, and among, those the last correction was handed, up to `build_rounds()`
   corrections in a dispatch, and a set that does not shrink holds the Task.
4. **The pull request.** The project's command (`prCommand`) opens it. GitHub is asked for an open or
   merged one first and again afterwards, so none is opened twice. While it is open the Task hands back
   `waiting-for-pull-request` with `prUrl`, no failure, and holds no build slot. A closed one fails the
   step, and the next dispatch opens a new one. When the integration branch already holds everything the
   release would add, none is opened and that branch's commit is released.
5. **Publication.** The merge commit must be on the integration branch's first-parent history, and the
   merged pull request must have held the tested head. The suite runs in one
   detached worktree at exactly that commit, and `task publish` in another, which is clean; a tree whose
   Taskfile declares no `publish` task fails the step. The receipt it writes is checked. A `task publish`
   that fails for the network or its sign-in (an unresolved host, a refused or reset connection, an
   expired token) fails the step with cause `network`, which clears with time. Any other failure of it
   holds the Task with a `release-held` finding that names the repository's `publish` task, until the
   integration branch or the publish worktree changes.
6. **Proof.** A release is proved only when the remote's `v<version>` tag is on the integration branch's
   first-parent history, declares that version of that package and contains the merge commit, and
   CodeArtifact reports the version Published now. The newest such version is recorded as
   `packageRelease`. A receipt, an upload that was skipped, a local tag or a closed Task proves nothing.
   Proving a release only reads: no publish command runs at any commit but the release's own.

When another release took the version and lacks this code, or the merged commit's tests fail, a
further round starts on `release/<task>-<round>` from the integration branch as it is then. The
same outcome on the same version, commit and tag holds the Task until that branch or a tag changes.
Parallel releases of one package need no lease: the publish command serializes uploads, and a commit that
is not in the version another release published takes a further round. Every step reads its own result
first, so a stopped release resumes where it stopped.

The build's success carries `packageRelease`, and the driver sets a release Task `built` only with it.
Nothing in the pipelines closes a release Task, and nothing refuses the owner's close of one. A release
made before this rule is proved the same way, and its proof is kept in
`.claude/workflow-runs/package-releases/<task>.json` (`release_proof.record_earlier`).
`release_proof.recorded` reads either one, and a
release Task that is `built` or closed without one has released nothing.

A consumer Task builds with the proved version of each release it depends on directly. `build:integrate`
plans `build:package-upgrade` when a `uv.lock` resolves such a package to an earlier version, or takes it
from anywhere but a package index. Every safe point checks again ("Finished work from other Tasks"); the
last one is `build:commit`. The upgrade session is handed the packages still behind, recorded as
`packagesBehind`; a further session runs while that list shrinks, up to `build_rounds()` sessions in a
dispatch. A list that does not shrink holds the Task, naming each package's release Task, because the
package index then does not serve the proved version.
