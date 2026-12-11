# The pipelines: deploy

Parent: [The pipelines: overview](pipelines.md)

The deploy pipeline runs once per Story. It takes a Story whose Tasks are all built, with their
code and tests on the Story's branch in the Story's worktree, and produces the Story's repository
deployed to AWS dev with CDK when it has anything to deploy, the deployment working, and one pull request
into develop that GitHub merges once the shepherd has its checks
passing and its threads resolved, and sets the Story's status to `deployed`. When the Story's test passes (its CI checks and the test that its
CDK deployment works), what the Story built and tested is set verified in the matrix, before and
apart from the merge. This document draws the deploy
**as the owner wants it**. The sources are the owner's messages of 2026-10-19 (Part 1 of the
elaboration plan, items 1.8, 1.11 and 1.13, and its questions), the vault's `docs/sdlc/sdlc.md`,
the SkillSpoke repository's `.claude/rules/git-conventions.md` for how any pull request is opened and
merged, and
[requirements/pipelines.md](../requirements/pipelines.md) and
[requirements/matrix.md](../requirements/matrix.md) where they agree with the owner's words. Where
the owner has not said what is wanted, the step is drawn as an open question, listed at the end
with a recommendation. The approved and verified states this pipeline ends in are drawn in
[The pipelines: architecture and matrix states](pipelines-architecture-states.md), sections 2 to
4; the build that comes before is [The pipelines: build](pipelines-build.md).

The owner, on what the deploy proves: "Once all of the tasks for all of the stories for and Epic
have been built and tested (including CI (CDK), which means deployemen must also work), then all
of the architecture and rellationships for the Epic can be set to verified." and "Verification is
the only way to prove tht the architecture is likely to work."

## Legend

| Notation | Meaning |
|---|---|
| `A ->> B` (sequence) | A calls or starts B: B does work for A |
| `B -->> A` (sequence) | B returns its result to A |
| `A -) Store` (sequence) | A writes to a store; nothing is returned |
| `alt` / `opt` labelled "open - Qn", or a node "OPEN Qn" | The owner has not decided this. Every branch shown is one the owner named or one listed as a question, and none is a decision. Qn is listed under "Open questions" at the end |
| `([...])` (activity) | Start or end |
| `{...?}` (activity) | A decision; every outgoing edge is labelled with its guard |
| "fork" / "join" nodes (activity) | Work that runs concurrently, and the point where all of it has finished |
| "merge" node (activity) | Alternative paths coming back together; no waiting |
| `[*]` and labelled transitions (state machine) | Initial state; event [guard] / effect |
| `keeper.py`, `supervisor.py` | The driver in `ops/sdlc-automation`. The owner runs only `keeper.py`, which runs `supervisor.py`; the supervisor's deploy lane starts the deploy of a Story and sets the Story bead's status to `deployed` |
| beads | The issue tracker that holds the Epic, its Stories and their Tasks |
| matrix | The one record of how Epics, documents, resources, stacks, SSM parameters and repositories relate ([requirements/matrix.md](../requirements/matrix.md)). It holds no Story and no Task |
| arc42 (vault) | The arc42 architecture and design documents in the `skillspoke-docs` vault |
| vault | The `skillspoke-docs` vault outside arc42, for example the record of what was built (`tech/architecture/built/`) |
| git / GitHub | The Story's repository: its worktree, the Story's branch, the pull request and `develop` |
| AWS dev | The one development AWS account, with the CloudFormation stacks CDK deploys |
| "(no agent yet)" | A role the owner's design has that no agent file implements today |

Agents are named by their role. Where a roster agent fits a role, it is named "for example", with
the subject in its own file that gives it a reason to be used. Which agent is started is reasoning,
not code (the owner: "What I do not want is python code deciding which specialists to use");
how it is chosen is plan question 4.

## 1. One Story, through deploy

**Subject:** the deploy of one Story.
**Scope:** from a Story whose Tasks are all built to what it built set verified, its pull request
merged and the Story set `deployed`.
**Purpose:** the order of the steps, what each needs before it starts, and where each loop ends.
**Boundary:** the build of each Task is in [build](pipelines-build.md); each step here is drawn in
detail in the sections that follow.
**Sources:** the owner: "keeper is what knows to deploy a story."; the code, which is the source for
`keeper.py` and `supervisor.py`: `keeper.py` runs `supervisor.py`, whose deploy lane
(`selection.select_deploy`, `storyscope.deploys`) takes a Story, whatever its status while it is open, only when it has at least one Task
and every Task of it is `built` or closed (`storyscope.deployable`), before any deploy step, `cdk` command or
agent runs; a Story with no Task is never deployed. Elaboration creates a Story bead only in the
transaction that creates its Tasks (`beadwrite.write_story_tasks`), and its done rule records any
open Story of the Epic left with no Task as a finding and leaves it open for the owner
(`beadwrite.stories_without_tasks`). One deploy of a repository runs in AWS dev at a
time (section 2). It runs a Story's deploy through `storydeploy.run`, whose
last step sets the Story bead's status to `deployed` (`ops/sdlc-automation/keeper.py`, `supervisor.py`, `selection.py`, `storyscope.py` and `storydeploy.py`); the requirements row for Deploy:
"A Story whose Tasks are all built" ([requirements/pipelines.md](../requirements/pipelines.md));
publishing, the owner: "deploy means deploy to AWS. It doesn't mean publish to codeartifact" (a
package is published by its release Task's build, [build](pipelines-build.md), "Releasing a package");
not every repository has a stack, the owner: "I want to remind you
that not all repos have stacks."; verification, the owner, quoted above; the statuses,
[requirements/pipelines.md](../requirements/pipelines.md), "Statuses, and the owner's acceptance";
the pull request, `git-conventions.md`, which section 6 links to.

```mermaid
flowchart TD
    start(["keeper.py runs supervisor.py, whose deploy lane takes a Story whose Tasks are all built"]) --> look["deploy-mechanism: read whether its code holds a CDK app and whether its Taskfile declares deploy"]
    look --> what{"Does the repository have anything to deploy to AWS?"}
    what -->|"yes"| dep
    what -->|"no"| must{"Does its type deploy through a deploy task, or does its Taskfile name one otherwise?"}
    must -->|"no"| none["Record nothing to deploy"]
    must -->|"yes: no-deploy-task"| corr["Record the repository's correction record: the elaboration lane writes a Task that adds its deploy task, and the build lane builds it"]
    corr --> waitC(["Story waits at the mechanism step until its branch or develop changes, or the supervisor starts"])
    waitC --> look
    dep["Take in what other Stories deployed - section 2 - and deploy with CDK - section 3"]
    merge2(("integration"))
    dep --> works{"Every stack complete and the deployment validation tests passing?"}
    works -->|"yes"| merge2
    works -->|"no"| fix["story-deploy-fix: deploy-failure-fixer - section 4"]
    fix --> fixed{"How did the fix resolve it?"}
    fixed -->|"changed and committed, or a rerun succeeds"| what
    fixed -->|"the same failure twice in this dispatch, six fixes spent, or the fix stalled"| heldS(["Story held with a deploy-stopped finding until its code or stacks change, or the supervisor starts"])
    fixed -->|"design, or outside with a repository that must change"| back(["Correction record for the elaboration lane; the Story waits until it is done or its code changes - sections 4 and 5"])
    fixed -->|"outside, owner pipeline: the pipeline's own check is wrong"| checkW(["The Story waits until the pipeline's template check or its code changes, then the synth runs again - section 4"])
    none --> merge2
    merge2 --> built["What was built that differs from arc42 is recorded and sent to the architecture stage - section 5"]
    built --> pr["Push the Story's branch and open one pull request with skillspoke-pr from the Story's worktree - section 6"]
    pr --> shep["The shepherd fixes until checks pass and threads resolve"]
    shep --> ok{"Checks passing and threads resolved?"}
    ok -->|"yes"| ver["A deterministic step sets what the Story built and tested verified in the matrix - section 7"]
    ver --> gh["GitHub auto-merge merges the pull request, a separate step after the test"]
    ok -->|"no: the shepherd cannot fix what is left, or something other than the pull request blocks it"| blocked2(["Pull request and Story stay open, cause reported to the owner"])
    gh --> clean["The shepherd removes the Story's worktree, local branch and GitHub branch immediately after the merge"]
    clean --> doneS(["Set the Story's status to deployed"])
```

Notes on the diagram:

- The deployment fix loop returns to the deploy decision and exits when the deployment works, when
  a fix of this dispatch already targeted the same failure twice or the dispatch ran six fixes, when
  the fix stalls, or when the fix hands the problem to a correction record (section 4).
- A script runs `cdk deploy`, and an agent works only on a failure, because running a named command
  needs no reasoning.
- A repository deploys when the Story's branch (develop while it has none), or develop, which the
  deploy merges into the branch before every synth, holds a root `cdk.json`, or a Taskfile that declares
  the standard `deploy` task, because the repository's own files are the one source of how it deploys.
  Whether it publishes a package plays no part. A worktree with no root `cdk.json`, for example a static
  site's, is deployed by `task deploy` (section 3). The build of each Task gives its repository the
  `deploy` task its type requires before the Story reaches the deploy ([build](pipelines-build.md),
  "Delivery entry points"), so this lane never adds one.
- A repository with neither is `no-deploy-task` when its type, the suffix of its name (the name of its main
  repository folder, never its git remote), delivers through a
  `deploy` task (`-service`, `-infra` and `-web`; the types and their entry points are
  `build_delivery.ENTRY_POINTS`), or when its Taskfile declares a deploy task under another name
  (`cdk:deploy`, for example), which the pipeline never guesses at. That is missing work in the
  repository, not a failed deploy, so it never reaches the deploy-failure fixer and starts no backoff.
  The mechanism step records it as one `missing-work` correction record for the repository (output key
  `deploy-entry-point`, every Task of the Story a non-blocking waiting row), the same record the build
  lane writes for missing work, and the elaboration lane turns it into a Task of that repository whose
  build adds the `deploy` task. The Story waits at its mechanism step (`waiting-for-correction`) while
  its branch and the head of develop on GitHub are unchanged, because nothing else can change the
  answer; once either changes, or the supervisor starts, the step reads the code again and the deploy
  goes on when it holds the `deploy` task.
- A Story with Tasks and no branch opens its worktree from develop when a commit of develop on
  GitHub names every Task (an `Atw-Task` trailer, or a `feat(build)` subject), because develop then
  holds its work. Otherwise the Tasks' work is missing: the workspace step records a `missing-work`
  correction for the repository (output key `story-work-<Story>`) and the Story waits until it is done
  or develop changes.
- A repository with nothing to deploy records that and goes on to its pull request, because not every
  repository has a stack and the Story still needs its code merged. A branch that would change no file
  on develop, whose work another Story's pull request already merged (`storydeploy.commits_ahead`),
  is set `deployed` with no pull request.
- A fix continues only while the failures change: a failure identical to one a fix of this dispatch
  already targeted gets one more fix, told the earlier cause was wrong, and then the Story is held
  until its inputs change, so one failing Story's work is bounded and does not hold up the rest.
- When the shepherd cannot finish, the pull request and the Story stay open and the cause is
  reported to the owner, because merge is automatic and never forced.
- The shepherd, which waits for the merge, removes the Story's worktree, local branch and GitHub
  branch right after it, as the last step of landing, so no leftover branch outlives its work.
- A Story is deployed when its code has merged and its deploy, when its repository has one, was
  verified working, because both are proof; the driver then sets the Story bead's status to
  `deployed`, in the last step of `storydeploy.py` that the deploy lane of `supervisor.py` runs,
  because the driver is the one setter of pipeline states. Only the owner closes the Story, on
  acceptance ([driver](pipelines-driver.md), section 4.2).
- A value known only at deploy time, such as the region or the environment, is supplied at
  deploy time and stops nothing (section 3). The environment is the one the driver names in
  `ATW_DEPLOY_ENV`; every CDK command of the deploy passes it as `--context env=<name>`, and every
  `task deploy` as `ENV=<name>`.
- The deploy checks nothing the build already did, because the owner wants trust: "I need more
  fault-tolerance for the pipeline, and need more trust." The repository's deployment validation
  tests run here, after the stacks are verified: the tests its build wrote, with no mocks, run by its
  `test:deployment` task in the Story's own worktree, when its Taskfile declares that task.
- The deploy adds no Story and no Task to the matrix. The owner: "The matrix does not include
  stories and tasks (it isn't a build tracker), and it doesn't care about what has actually been
  deployed."

## 2. What a deployment takes in first

A deployment replaces a repository's stacks with the ones the deployed branch defines, so a resource
the branch lacks is removed. Stories of one repository deploy from their own branches and nothing
waits for another Story to merge. Before each synth, retries included, the Story's run therefore
holds the repository's deploy lock and puts into its branch (`orchestrator/flows/deploy_integration.py`):

1. `origin/develop`;
2. the commit each other open Story of the repository has in AWS dev and has not merged. It arrives by
   the rules that bring a producer Task's work into a dependent Task (`build_integration.bring_in`):
   the whole commit when every commit it adds is finished Tasks' work, otherwise only the finished
   commits. The Story's pull request may then hold another Story's code.

The driver keeps those commits as refs of the repository: `refs/atw/deploying/<Story>` from before
`cdk deploy` until the stacks are read, and `refs/atw/deployed/<Story>` once the deploy exited 0 or left
a stack in a verified status. A run stopped in between leaves the first, and its commit counts as
deployed, because AWS may still finish that deploy. A deploy that did not succeed removes the first ref
only when every stack's status was read and proves nothing new is left: the stack does not exist, or it
is `ROLLBACK_COMPLETE` or `UPDATE_ROLLBACK_COMPLETE`. The deployed commit then stays as it was, so code
that cannot deploy does not reach the other Stories. Any other status, one that could not be read
(`UNREAD`) included, keeps the first ref. When the Story's next deploy has a different commit, the kept
one first becomes the deployed commit, because a failed deploy rolls back to it. Setting a Story
`deployed` removes its refs: develop holds its work.

A conflict, a merge git refuses, or a merge commit the hooks reject is a failed `integrate` step. The
merge or pick stays in progress; the fix of section 4 resolves it in place, its commit step concludes
it, and the next synth step continues with what is left. Tooling files (`AGENTS.md`, `CLAUDE.md`,
`.claude/`, the code-check configuration) are never committed by a Story's work and stay uncommitted
in the worktree. Before a merge, each one that the merged commit also changes is set aside under
`refs/atw/set-aside/tooling/<id>` (`build_integration.merge`, `build_tree.set_aside_paths`), so git
never refuses the merge for it.

After the synth, the driver checks every synthesized template before anything is deployed
(`code_checks/template_check.py`, run by `storydeploy.synth`): the rule and group descriptions of
EC2 security groups (under 256 characters, from the character set EC2 accepts) and the Error-level
findings of the latest `cfn-lint` release, refreshed on every run so a cached older copy never
runs. A finding fails the synth step with the
finding's exact words, which go to the fix of section 4; a check that cannot be found or cannot run
stops the step as a defect of the pipeline, never as a passed check: the Story's handback states the
handback contract's lane-wide cause, and the driver stops the deploy lane until the supervisor
restarts, because every Story meets the same check. A step journal that cannot be read or refuses a
change, and a driver contract that cannot be loaded or drifted, stop the deploy lane the same way
(`storydeploy.LANE_WIDE_ERRORS`). The same check runs in the build wherever the
repository's `cdk_nag_synth` check synthesizes an app. When a Task's `build:commit` recorded that the
template check passed on the Story branch's head commit for the deploy's environment
(`templateCheckPassed`, `build_checks.template_pass`), and the worktree holds no uncommitted change,
the synth skips the check and records one event saying why.

A producer deploy, which the SSM check makes of another repository's develop, would remove what that
repository's open Stories have in AWS dev. Its throwaway worktree first takes in develop as it is now,
so it holds the work of a Story that merged or closed meanwhile, and then each open Story's deployed
commit exactly as deployed (`deploy_integration.join`, `--detached`). The worktree is on no branch and
nothing of it is pushed, so no pull request can carry that code. A conflict no rule settles deploys
nothing. A producer deploy is made once for the same develop head and deployed commits. One that waits
for SSM parameters itself deployed nothing and is no failure: its record keeps those parameters
(`waits`), and it is made again once AWS dev holds one of them or the deploy of one's producer is due.

A producer deploy whose integration, synth (its template check included), `cdk deploy` or verification
fails records the failed step the way a Story's deploy records it, and what its stack recovery refused.
The code of the producer exists and has a defect, so the deploy lane fixes it in the producer's
repository, never the elaboration lane (`storydeploy._fix_producer`), for each producer whose deploy
failed, through producers that wait for their own. Under the producer's deploy lock, it opens a worktree of
the producer on a branch of its own (`deploy-fix/<repository>-<develop head>-<n>`) cut from the develop
head that failed, holding develop alone so the fix's pull request carries no open Story's deployed work,
and runs the deploy-failure fixer there through the story-deploy-fix workflow of section 4, as the one
`deploy:fix` step of a journal of its own, so it never counts as the waiting Story's own fix. The fixer's
resolution decides the rest, as in section 4: a `changed` fix is committed on that branch and shipped with
`skillspoke-pr` as a pull request to the producer's develop, with GitHub auto-merge on and its shepherd
started; the Story is handed back `waiting-for-producer-fix`, no failure and no backoff, and waits until the
producer's develop on GitHub changes (or the pull request closes unmerged), when its SSM check deploys the
producer again. `rerun` makes the next SSM check deploy the producer again; `design` and `outside` with a
repository hold the Story for the correction the fix recorded; `outside` with owner `pipeline` holds the
producer and the Story until the pipeline's template check changes, and the next fix of the producer starts then. The fix allowance is a Story deploy's
(`SAME_FAILURE_FIXES` fixes of one failure, `MAX_FIXES_PER_DISPATCH` in all), counted since the producer
last deployed and verified, and started again when a stop or a correction hold of its fixes is released (a
correction hold is released when the correction is done or the producer's develop changes). When it is spent,
the fix stalls, the owner is `aws-dev` or stack recovery lacks an entry, the Story records a `deploy-stopped`
finding that is a priority failure naming the repositories that depend on the producer, whose Stories wait
until the producer deploys, and the Story waits until the producer's develop changes; the priority failure
does not hold the Story that recorded it, whose SSM check then deploys the producer again. What stack recovery refused because of the producer's design (a name
another stack owns, a retaining removal policy) is `missing-work` for the producer, as for a Story's own deploy.

Only work no code provides is handed to the elaboration lane, and the consumer Story waits for that
correction record instead of the parameter (`storydeploy._producer_problems`): a parameter no repository's
stack publishes in the matrix, and one whose producer deployed from its develop and verified while AWS dev
still lacks it, are matrix problems, recorded as `architecture` corrections of the consumer Story's Epic. A
producer that waits, is locked or is due is no problem: the Story waits for the parameter as before.

The lock is held from there through the synth, the SSM check, the deploy and the verification, so what
is deployed is what was synthesized. The SSM check releases it while it deploys producers. When the
lock was released since the synth, the SSM check or the deploy step plans the synth again and deploys
nothing.

```mermaid
flowchart LR
    lock[Take the deploy lock] --> dev[Merge develop]
    dev --> others[Bring in what other open Stories deployed]
    others -->|conflict or refusal| fix[Fix in place - section 4]
    fix --> lock
    others --> synth[Synth]
    synth --> ssm[SSM check]
    ssm -->|lock released to deploy producers| lock
    ssm --> deploy[cdk deploy]
    deploy --> verify[Verify the stacks, run the deployed tests]
```

## 3. Deploy to AWS dev with CDK

**Subject:** the `cdk deploy` of the stacks a Story's repository holds.
**Scope:** from what the deployment takes in (section 2) to every stack deployed in AWS dev and
the deployment working.
**Purpose:** where a stack finds another stack's SSM parameter, in what order stacks deploy, how
values known only at deploy time are handled, and what decides that the deployment works.
**Boundary:** a failed deploy goes to section 4. What the deploy records in the matrix is only
the verified flag, when the Story's test passes (section 7).
**Sources:** `AGENTS.md`: "Anything deployed to AWS dev can be torn down and redeployed" and
"Cross-stack references: do not use CDK/CloudFormation exports or imports to share values between
stacks. The producing stack stores the value in an SSM Parameter Store parameter; the consuming
stack reads that parameter's value."; the owner: "Your question should be, "How can stack-B know
what ssm stack-A is saving (or will saved once deployed)?" The answer for that is, it should look
in the matrix." and "for each stack, I should be able to see what SSM parameters it would write";
deploy-time values, the owner: "there may be some information that just simply isn't known until
deploy time, such as the region or environment where we are deploying. We don't want to stop
because of that. We need to make sure some of that is accommodated and handled at run time
(deploy time)."; names, the owner: "I don't want to encourage an agent to start naming things,
when the names should have already been provided in the task (or spec)."

```mermaid
sequenceDiagram
    autonumber
    participant DW as Deploy of the Story
    participant RUN as Deploy script
    participant CHK as Deployment check - script
    box Stores
        participant MX as matrix
        participant G as git / GitHub - the Story's worktree
        participant AWS as AWS dev
    end

    DW->>MX: the Story's stacks, the SSM parameters each writes, and the parameters each reads with the stack that writes them
    MX-->>DW: stacks, parameter names, writing stacks - open Q15
    DW->>DW: order the stacks so a stack that reads another stack's SSM parameter deploys after it
    DW->>RUN: cdk deploy, in that order, with the region and environment supplied at deploy time
    RUN->>G: synthesize the CDK app from the Story's branch, names as the task and spec give them
    loop each stack, in dependency order
        RUN->>AWS: deploy the stack
        AWS->>AWS: the stack reads the SSM parameters it needs, by the names the matrix gave
        AWS-)AWS: the stack writes its own SSM parameters
    end
    alt every stack complete
        AWS-->>RUN: CREATE_COMPLETE or UPDATE_COMPLETE for each stack
        RUN-->>DW: deployed
        DW->>CHK: does the deployment work?
        CHK->>AWS: run task test:deployment against what is deployed
        alt the deployment validation tests pass
            CHK-->>DW: working
        else a deployment validation test fails, or the task is missing
            CHK-->>DW: not working, with the evidence
            DW->>DW: story-deploy-fix - section 4
        end
    else a stack failed
        AWS-->>RUN: failure events
        RUN-->>DW: failed, with the output
        DW->>DW: story-deploy-fix - section 4
    end
```

Notes on the diagram:

- A script runs `cdk deploy` and reports its exit status and output; running a command needs no
  reasoning.
- Stacks deploy in dependency order taken from the matrix: a stack that reads another stack's SSM
  parameter deploys after it, because the matrix holds those links.
- The deployment works when every stack reaches a complete state and the repository's deployment
  validation tests pass. The verify step runs `task test:deployment ENV=<environment>` in the Story's
  worktree with the deploy's AWS profile (`storydeploy.deployed_tests`): the tests check that each
  resource exists and is configured as designed, its security configuration and access controls, that
  its endpoints are reachable, and its critical paths through non-destructive smoke tests. The build
  writes them (`smoke-test-author`) and the `test:deployment` task, an optional delivery entry point of
  every deployable repository, and never runs them. A failing test goes to the fixer with its evidence
  (section 4). A repository with no Taskfile, or whose Taskfile declares no `test:deployment` task yet,
  has no deployment validation tests yet: the verify step records that in `deployed.json` and its
  output, and passes.
- The names of stacks, resources and parameters come from the task and the spec, and the
  parameter names another stack writes come from the matrix. The deploy creates no name.
- A repository with no root `cdk.json` is deployed by `task deploy`, under the same lock, included work, refs and deployed tests. The synth step runs `task install` and
  `task --dry`, which runs none of the deploy. The SSM check reads from that plan each parameter named
  literally that another repository publishes, deploys the producers and waits for them. A plan that holds a
  command that publishes a package fails the synth step, which names the command for the fixer: only a release
  Task's build publishes. Such a deploy has no
  stack to read, so it works when every command exits 0 and the deployment validation tests pass. A failed one goes
  to the fixer and keeps its deploying ref, because nothing shows how much of it was deployed.
- The region and the environment are supplied when the deploy runs and are not a reason to stop
  or to report a gap: the region by the AWS profile, the environment as `--context env=<name>` from
  `ATW_DEPLOY_ENV` on every CDK command. Every `cdk` command names as its deploy environment the AWS
  profile `SKILLSPOKE_AWS_PROFILE` gives; it has no default, and the deploy lane does not start
  without it.
- Stacks deploy only through this lane, in the order above. The SkillSpoke repository's
  `deployment/` waves and its `deploy-wave` skill are a manual tool outside the pipelines.

## 4. The fix of a failed deploy (story-deploy-fix)

**Subject:** the fix of a Story's failed integration, synth, deploy, deployment check or deployed
tests.
**Scope:** from the failure's output to a fix committed on the Story's branch, a rerun shown to
succeed, a correction record for whoever must act, or the fix stopping.
**Purpose:** what the fix is given, who makes it, what it may change, where it commits, and where
the loop ends.
**Boundary:** the redeploy after the fix is sections 2 and 3. A finding that would change the
design goes to the architecture stage (section 5).
**Sources:** the owner, on the build: "The architecture process is designed to clean up the matrix
is it works, and the same with the build."; on what an implementer sees: "even if it has only the
specific steps in a task that it needs to perform, it should still have access to the full
architecture for the component that it is working on"; on trust: "I need more fault-tolerance for
the pipeline, and need more trust."; on upstream decisions: "the task should be detailed so that
the build doesn't need to guess or interpret or decide on how to do anything that was already
concluded upstream in the elaboration (and architecture) pipeline."; the project's Testing
Standard, "Unit tests" ("Isolation"); `git-conventions.md`: "When a pre-commit hook fails:
fix **all** findings, restage, retry.", "If findings can't be fixed, **abort with no commit** and
report." and "`git commit --no-verify` / `git push --no-verify` / `git commit -n` are
**forbidden**".

```mermaid
flowchart TD
    in(["A failed integration, synth, deploy or deployment check, with its output"]) --> progress{"A merge or pick in progress?"}
    progress -->|"yes"| who
    progress -->|"no"| new{"A commit on the branch that neither failed nor is the fixer's own?"}
    new -->|"yes"| redeploy
    new -->|"no"| integ{"The integration failed?"}
    integ -->|"yes"| who
    integ -->|"no"| up{"Output names an SSM parameter or export missing upstream?"}
    up -->|"yes"| ssm["Synth and SSM check again: deploy the producer repositories, the Story waits for them - section 3"]
    up -->|"no"| synthfail{"The synth failed?"}
    synthfail -->|"yes: no assembly and no stack to recover"| who
    synthfail -->|"no"| vain{"The fix before this one only deleted stacks?"}
    vain -->|"yes: the same deploy failed again"| who
    vain -->|"no"| stuck{"A stack in a state CloudFormation must delete first (ROLLBACK_COMPLETE and the like)?"}
    stuck -->|"yes, AWS dev account confirmed"| orphan["Clear each orphan of the stack's own literal name no stack owns, then delete the stack"]
    orphan --> redeploy
    stuck -->|"no, but its last change set failed early validation on a name that already exists, AWS dev account confirmed"| early["Clear each such orphan of the stack's own literal name no stack owns; the stack stays"]
    early --> redeploy
    stuck -->|"an orphan another stack owns, or one cleared once already"| corrR(["missing-work correction for the Story's repository, one per resource; the Story waits for it"])
    stuck -->|"a blocking resource of a type recovery does not clear, or with no literal name"| held
    stuck -->|"no"| released{"A stack whose update rolled back because its current resource kept a replacement from being created (a type in RELEASE_KINDS)?"}
    released -->|"yes, AWS dev account confirmed"| release["Release the stack's own current resource and wait until it is gone"]
    release --> redeploy
    released -->|"one released once already"| corrR
    released -->|"no"| stale{"Stacks stand differently than when the deploy failed?"}
    stale -->|"yes"| redeploy
    stale -->|"no"| who["Start deploy-failure-fixer"]
    who --> ctx["The fixer reads the output, the Task and spec, and the full architecture of the component through the spec's links in arc42 (vault)"]
    ctx --> cause{"Which resolution does the fixer report?"}
    cause -->|"changed: a change within the design the task and spec give"| change["Change the code or CDK in the Story's worktree"]
    cause -->|"design: AWS refuses what the spec or design requires"| design(["wrong-spec correction record with the exact text; the Story waits until it is done or its code changes"])
    cause -->|"outside, owner a repository"| outside(["missing-work correction record for that repository; the Story waits until it is done or its code changes"])
    cause -->|"outside, owner pipeline"| checkHold(["No record; the Story waits until the pipeline's template check or its code changes, then its fix step settles with no agent and the synth runs again"])
    cause -->|"outside, owner aws-dev"| held(["Story stopped with a deploy-stopped finding until its code or stacks change, or the supervisor starts"])
    cause -->|"rerun: the failure does not recur"| rerun["The flow runs the fixer's command again and requires exit 0"]
    rerun --> redeploy
    change --> tests["The flow runs the fixer's test command"]
    tests --> green{"Tests passing?"}
    green -->|"no: back to the fixer once in this dispatch"| change
    green -->|"yes"| commit["Commit on the Story's branch, every quality gate passing, never bypassed"]
    commit --> gate{"Commit made?"}
    gate -->|"yes"| redeploy["Redeploy - sections 2 and 3"]
    gate -->|"hooks found findings: back to the fixer once with every finding"| change
    gate -->|"the second attempt failed too and its findings did not shrink"| held
    redeploy --> rd{"Deployment working?"}
    rd -->|"yes"| okEnd(["Deployment working - on to section 5"])
    rd -->|"no"| att{"Same failure signature as two fixes of this dispatch, or six fixes spent?"}
    att -->|"no: a new failure, or the second fix of this one, told the first one's cause was wrong"| in
    att -->|"yes: this failure recorded, with its own fix step"| held
```

Notes on the diagram:

- Every step before the fixer is the driver's code (`storydeploy.py` and `stackrecovery.py`) and
  spends no tokens. A failed deployment check reads each failed stack's events
  (`describe-stack-events`, every page) for its latest operation and records every resource whose
  status ends in `_FAILED`, with its logical id, type, status and reason, except one CloudFormation
  cancelled because another failed. These `resourceFailures` go into the failure, the ledger and the
  fixer's request, with the earlier fixes of the Story (`earlierFixes`). A failed synth leaves no assembly and changes no stack, so it goes to the
  fixer with the synth's own output, and the synth runs again after the fix. A missing upstream SSM parameter or export is the upstream repository's work,
  so the Story goes back to its SSM check, which deploys the producers and checks exports, and
  waits for them. A stack CloudFormation must delete before it creates it again is deleted, and
  is also deleted before every deploy; a resource that blocked it because the name is taken is
  deleted first, only when the stack's own template gives that literal name, no CloudFormation
  stack owns it, and it was not cleared once already in this Story's deploy. Every deletion first
  shows that the deploy commands reach the account of the `dev` AWS profile; nothing is deleted
  in any other account. A producer repository's deploy recovers its stacks the same way.
- Before any other cause is looked for, a commit on the Story's branch that neither failed nor is the
  fixer's own counts as the fix, so it is synthesized and deployed. A merge or pick in progress never
  counts as one: the fixer resolves it, the measuring step refuses a file that still holds a conflict
  marker, and the commit step concludes the operation with every edit made for it.
- A fix that only deleted stacks runs the same deploy again. When that fails too, the fixer works on
  the failure, before the stack is deleted again.
- The failed step plans the synth, SSM check and deploy that follow its fix. A fix settled in code
  adds none, so each failure is followed by one deploy.
- A failure is identified by its signature: the failed step and the sorted logical id and reason of
  each failed resource, else its first error (`storydeploy.failure_signature`); each fix records the
  signature it addressed. A new signature is progress, so its fix runs. A signature a fix of this
  dispatch already targeted gets one more fix, whose `earlierFixes` says the earlier fix's cause was
  wrong. When two fixes of this dispatch targeted the same signature, or the dispatch ran six fixes,
  the Story is not dispatched again and is not backed off: its fix step stays open, a
  `deploy-stopped` finding names the cause, and the Story waits until the fingerprint of the fix
  step's inputs (the worktree's head and uncommitted files, the failure and the current status of
  its stacks) changes or the supervisor starts. A fix that changed nothing, or stalled (below), and
  a fixer that reports `outside` with owner `aws-dev`, stop the Story the same way; for `aws-dev` the
  finding names the `stackrecovery.KINDS` entry the recovery lacks.
- The fixer reports a resolution, with the evidence it requires (`deploy-fix.schema.json`), and the
  flow checks it (`story_deploy_fix.py`): `changed` requires changed files and a test command that
  passes when the flow runs it; `rerun` requires the command and its exit status, and the flow runs
  it again and accepts it only on exit 0, after which the deploy runs again with no change; `design`
  requires the specification or design document, its exact current text, the proposed text and the
  reason, which the flow records as a `wrong-spec` correction; `outside` requires the owner, a
  repository, which the flow records as `missing-work` for it (its output key is the kebab-case
  `story-deploy-<story>`), `pipeline`, or `aws-dev`. `pipeline` writes no record: the driver holds the
  Story at its fix step (`waiting-for-check`) while its branch, develop and the SHA-256 of the installed
  plugin's `template_check.py` are unchanged (`storydeploy.check_inputs`), or until the supervisor
  starts; the next dispatch settles the fix step with no agent, so the synth runs the changed check. Each correction record
  lists every Task of the Story as waiting, none blocking (`deploy_corrections.py`), and the Story
  waits at its fix step while the record is not done and its branch and develop are unchanged; the
  next dispatch settles the fix step with no agent, so the synth takes in what develop now holds.
- A failed measurement, test run or commit goes back to the fixer once in the same dispatch, with
  what failed; for commit hooks, the complete findings, read by the shared findings parser
  (`build_findings.py`), are written to a file the fixer is given. Hooks that only fixed files are
  committed again at once, and hooks that cannot run are repaired once and committed again, with no
  fixer. When the second attempt fails too, the fix ends as `fix-stalled` and the Story stops, unless
  the hooks' findings shrank, in which case the fix fails and the next dispatch starts it again.
- Failed deployment validation tests go to the fixer with their evidence (`deployed.json` in the
  evidence folder the failure names: the command, its exit status and its output); the fixer fixes the
  code or a test proved wrong, and the redeploy runs `task test:deployment` again.
- CloudFormation's early validation fails a change set before it touches any resource, when a
  resource the template names already exists: the stack keeps its status (`REVIEW_IN_PROGRESS` for
  a stack the change set was to create, which holds nothing and never moves on its own, so the
  verification does not wait for it) and its stack events show nothing. Stack recovery reads the
  conflicts from the operation events of the stack's newest failed change set, which is the last
  attempt to change the stack because executing a change set deletes every other, and clears each
  orphan the way it clears one of a stuck stack, without deleting the stack. The failure record
  states the CDK CLI's early-validation report, with each failing resource and why, as its cause.
- Stack recovery that refuses a blocking resource hands it on with no agent: a literal name another
  stack owns, or an orphan that blocks again after it was cleared once (a retaining removal policy),
  is the Story's repository's design, recorded as a `missing-work` correction for that repository,
  one record per resource name; a type the recovery does not clear, or a resource its template gives
  no literal name, is the pipeline's gap, and the Story stops with a finding that names the
  `stackrecovery.KINDS` entry it lacks.
- A stack in `UPDATE_ROLLBACK_COMPLETE` whose last update failed because the stack's own current
  resource kept its replacement from being created (a type in `stackrecovery.RELEASE_KINDS`, such as a
  Route 53 Resolver query logging association, which a VPC holds once per destination type) has that
  current resource released with no agent, and the deploy runs again; the stack is not deleted. One
  that blocks again after it was released once is handed on like an orphan that blocks again.
- The fixer is `deploy-failure-fixer`, which diagnoses and fixes in the Story's worktree with the
  CDK and CloudFormation skills, because deploy failures are CDK and infrastructure work. Its report
  names, in `resourceFailuresAddressed`, the change it made for each resource of `resourceFailures`;
  the flow refuses a fix that leaves one of them unaddressed, and a fix that changes only tooling
  files, which no Story commit carries. A fix that repeats an earlier one is no fix: the fixer starts
  from what `earlierFixes` already tried.
- Before the fixer changes code for a checker finding (`cfn-lint`, the template check, cdk-nag), it
  confirms the finding against the current AWS documentation or the resource type's schema; when AWS
  accepts what the checker rejects, it changes no code and reports `outside`, owned by `pipeline`
  when the pipeline provides the check (the synth step's template check, cfn-lint, and the
  repository's `.code-checks/`), else by the repository whose code configures it.
- A Story whose repository other repositories depend on (shared infrastructure: the matrix's
  dependency family reaches one of its stacks from another repository's stack, `atw-matrix deps
  --on`) ranks before every other deploy. When its deploy stops, the stop is a priority failure: the
  `deploy-stopped` finding and the dashboard name the stack, resource and reason, and no Story of a
  repository that depends on it is dispatched until a Story of the shared repository deploys and
  verifies (`state/deploy-priority/`). The record also goes when the Story that wrote it is `deployed` or closed, and
  when it is read after that Story's journal was removed.
- A fix that would change the design is not made in the deploy; it becomes a `wrong-spec`
  correction record, which the elaboration lane settles, because the specification and the
  architecture own design.
- The inner loop from "Tests passing?" or the commit back to the change runs once in a dispatch,
  and ends when the tests pass and the commit is made, or when the fix stalls.
- The outer loop from the redeploy back to the start ends when the deployment works, or when the
  signature rule above holds the Story. The next dispatch, once the hold ends, starts at the open fix
  step and counts its own fixes.
- A fix commits on the Story's branch in the Story's worktree. It opens no pull request; the one
  pull request of the Story is section 6.

## 5. What the deploy finds wrong in the architecture

**Subject:** a difference between what a Story built and deployed, and arc42 and the matrix.
**Scope:** from the difference found to arc42 and the matrix corrected.
**Purpose:** that what the build and deploy find wrong is cleaned up, where it runs, and who
corrects it.
**Boundary:** how arc42 document states change is in
[architecture and matrix states](pipelines-architecture-states.md), section 1.
**Sources:** the owner: "The architecture process is designed to clean up the matrix is it works,
and the same with the build." and "It will not be 100% complete, and it may not be 100% accurate
in it's current state, but that's ok."; the owner: "Any updates or corrections to arc42 must also
be made."; `docs/sdlc/sdlc.md`: "**Built** (`built/<subject>/`) - what the build delivered where
it differs from the effective version, which is then corrected to match."

```mermaid
sequenceDiagram
    autonumber
    participant DW as Deploy of the Story
    participant CMP as Comparer - for example built-architecture-comparer
    participant AS as Architecture stage
    participant AM as architecture-maintainer
    participant AP as The architecture agent responsible for approving the architecture
    box Stores
        participant G as git / GitHub - the Story's branch
        participant V as vault - built/
        participant A42 as arc42 (vault)
        participant MX as matrix
    end

    Note over DW,MX: after the deployment works and before the pull request
    DW->>CMP: the Story's branch and the arc42 documents for what its Tasks build
    CMP->>G: reads the code and CDK
    CMP->>A42: reads the effective documents
    alt no difference
        CMP-->>DW: nothing to record
    else a difference
        CMP-)V: what was built, recorded against the element where it differs from the effective version
        CMP-->>DW: the differences
        DW->>AS: the differences, against their elements
        AS->>AM: correct arc42 and the matrix from the built record
        AM-)A42: corrected documents, in-review
        AM-)MX: the matrix corrected to match
        AM->>AP: approve the correction
        AP-->>AM: approved
        AM-)A42: effective
    end
```

Notes on the diagram:

- What the build or deploy finds wrong in the architecture is recorded against the element and
  sent to the architecture stage, where `architecture-maintainer` corrects the document (it goes
  `in-review`, then `effective` when approved) and the matrix, because architecture has one
  approver. A fix that would change the design (section 4) takes the same path.
- When the correction rounds are spent and the review still has findings, or a correction changed
  no file since the one before it (recorded as `correctionStalled`, after which no review session
  runs again), the deploy does not stop: the latest correction stands, the reviewed documents are promoted, the remaining findings
  (review findings and changed files the review did not cover) and the built views they leave
  unmatched are carried in `built-version-carried.json` in the Story's built-version artifact
  folder and in the step's `carriedFindings` value, the dashboard shows their count and that
  file, and the deploy goes on to the pull request. A write outside the Story's bounds, a change
  to section 2 or a promotion the architecture tool refuses for another reason still fails the
  Story.
- Each built-version step that writes the vault commits and pushes exactly what it wrote
  (`vaultgit.commit_paths`): the accepted comparison its `built/<element>/` views, the accepted
  correction the effective documents it changed, the approval the documents it set effective, and
  the removal (`archstate.remove_built`) the built views it deleted
  ([pipelines.md](pipelines.md), "Every vault write is committed and pushed by the step that wrote it").
- The comparison runs after the deployment works and before the pull request, so the record
  describes what was deployed and works.
- The comparer's subject in its own file is "Compare the code one Story built with the approved
  architecture for its elements and record each difference", which gives it a reason to be used
  here.
- The comparison covers everything the approved documents state for the Story's elements, in
  arc42 and in the detailed architecture under `detailed/`: responsibilities, data ownership,
  interactions, placement, and the detailed design (routes, fields, keys, types, schemas, names).
  A name, field or value no approved document states is outside it. The "arc42 (vault)" store in
  the diagram stands for both.

## 6. The pull request, the shepherd and auto-merge

**Subject:** the one pull request of a Story.
**Scope:** from the Story's branch, deployed and working, to the pull request merged by GitHub.
**Purpose:** who opens the pull request, from where, what the shepherd does, who merges, and what
follows the merge.
**Boundary:** CI here is the pull request's checks; the CI the owner names in verification is
these checks passing.
**Sources:** the SkillSpoke repository's `.claude/rules/git-conventions.md`, "Tier 1: the product
flow", the one home of how any pull request is opened with `skillspoke-pr`, shepherded and merged
by GitHub auto-merge, and of the rule that no agent merges; the requirements row: "one merged pull
request"; the merge gate, the project's Testing Standard ("Test gates", "Merge into `develop`").

```mermaid
sequenceDiagram
    autonumber
    participant DW as Deploy of the Story
    participant PRC as skillspoke-pr, in the Story's worktree
    participant SH as The shepherd
    participant GH as GitHub
    box Stores
        participant G as git / GitHub - the Story's branch
        participant BD as beads
    end

    DW->>G: push the Story's branch
    DW->>PRC: open the pull request
    PRC->>GH: one pull request, the Story's branch into develop, auto-merge on
    GH-->>PRC: the pull request URL
    PRC->>SH: hand the pull request to the shepherd
    PRC-->>DW: the pull request URL
    DW-)BD: the Story's pull request URL
    loop until checks pass and threads resolve
        SH->>GH: read checks, conflicts, review threads, change requests
        GH-->>SH: what keeps it from merging
        SH-)G: fixes committed and pushed on the Story's branch, gates never bypassed
        GH->>GH: the repository's checks run again on the push
        SH->>GH: replies, threads resolved
    end
    alt checks passing and threads resolved
        GH->>GH: auto-merge merges into develop
        GH-->>DW: merged
    else the shepherd cannot fix what is left, or something other than the pull request blocks it
        SH-->>DW: what is left or what blocks it, with its cause
        Note over DW,BD: the pull request and the Story stay open, and the cause is reported to the owner
    end
```

Notes on the diagram:

- A change the shepherd pushes re-runs the repository's checks. The deployment made before the pull
  request is not repeated by the merge. The Story waits for GitHub to report the pull request merged.
- The loop exits when the checks pass and the threads are resolved, and GitHub merges; or when
  the shepherd cannot fix what is left or something other than the pull request blocks it, when the
  pull request and the Story stay open and the cause is reported to the owner, because merge is
  automatic and never forced.
- No agent merges and the owner is never asked to merge.
- The pull request's checks are the merge gate of the Testing Standard: GitHub merges only when the
  repository's whole unit suite has passed on the commit being merged.
- In the pipelines a Task's build commits on the Story's branch and opens no pull request; this
  step opens the Story's one pull request after its deploy is verified.
- A pull request `skillspoke-pr` opened with auto-merge not armed (exit 3) or with no shepherd
  started (exit 4) is recorded as a `tooling-finding` of the Story, because nothing moves it on; a
  release pull request the build opens is recorded the same way (`build_release.py`).
- The mark-verified step waits while checks are pending. When checks failed and no shepherd holds the
  pull request's lock (its owner alive and its heartbeat fresh), the deploy starts `shepherd-prs.sh`
  once for that head commit (`state/deploy-pull-request/`). When the same head still fails after that
  shepherd ended, or the pull request merged with a failed check, the Story stops with a
  `deploy-stopped` finding naming the checks and who fixes them, until its branch or develop changes.
- A pull request GitHub reports closed is reopened once; closed again, the Story stops with a
  `deploy-stopped` finding until its branch or develop changes. Setting the Story `deployed` removes what the
  deploy recorded for its pull request.

## 7. Verification: the matrix's verified marks

**Subject:** the verified marks of what one Story built and tested.
**Scope:** from the Story's test passing (its deploy verified working and its CI checks passing) to
what it built and tested set verified.
**Purpose:** when verified is set, by what, on what, and what it does not touch.
**Boundary:** the states of an entry over time, and what a later spec reads from the last
verified version, are in [architecture and matrix states](pipelines-architecture-states.md),
sections 2 and 4. The requirement is [requirements/matrix.md](../requirements/matrix.md),
section 3.5 and R25.
**Sources:** the owner: "Once all of the tasks for all of the stories for and Epic have been built
and tested (including CI (CDK), which means deployemen must also work), then all of the
architecture and rellationships for the Epic can be set to verified.", "The verified flag remain
false or unverified. This means we have an approved, but unverified architecture for that Epic as
documented in the matrix, but none of has been verofied by building and testing.", "The linkage
could have a verified flag. The node could have a verified flag. Neither wold be required for
every situation." and "For an Epic, I should be able to instantly know what AWS resources are
invalidated and what stacks and repos those AWS resources are in."; the owner's later statement of
the requirement, recorded in [requirements/matrix.md](../requirements/matrix.md) section 3.5: the
test passing is the trigger, not a merge, and verified belongs to each stack and component, valid
for every Epic that relates to it; [requirements/pipelines.md](../requirements/pipelines.md),
"Statuses, and the owner's acceptance"

```mermaid
sequenceDiagram
    autonumber
    participant K as keeper.py - supervisor.py deploy lane
    participant VS as Verification step - deterministic
    participant GH as GitHub
    box Stores
        participant MX as matrix
    end

    K->>GH: the Story's checks
    GH-->>K: passing, on the tested commit; the deploy test passed before the pull request opened
    K->>VS: verify what the Story built
    VS->>MX: the stacks and entries the Story's Tasks state they built, and the relationships starting there
    MX-->>VS: entries and links, with their marks
    VS-)MX: verified set on every one of them
    VS-->>K: what the Story built is verified
    Note over K,GH: the merge follows as a separate step and decides nothing about verified
```

Notes on the diagram:

- A deterministic step sets the mark when the Story's test passes, because the condition is
  factual and needs no judgment. It runs before and apart from the merge, and names no branch
  ([the matrix design](matrix.md), section 1.4.2).
- The mark is set per Story on what that Story built and tested, and waits for no other Story of
  any Epic, because an Epic owns no stack or component.
- Verified is a plain yes that names no Story and no commit: it is set on every stack and entry
  the Story built and every relationship starting there, and a later change clears it.
- Verification writes only the matrix. It changes no arc42 document; `effective` is the
  architecture agent's approval, not a build result.
- The marks are `approved` and `verified`, plain yes/no marks on every entry and relationship
  ([the matrix design](matrix.md), section 1.4).

## 8. The states of a Story through deploy

**Subject:** one Story bead.
**Scope:** from its last Task built to the Story `deployed`, and what it built set verified.
**Purpose:** every state the deploy moves a Story through, and what moves it.
**Boundary:** the states of the matrix entries are in
[architecture and matrix states](pipelines-architecture-states.md), section 2.
**Sources:** those quoted in sections 1 to 7.

```mermaid
stateDiagram-v2
    state "Tasks being built" as building
    state "every Task built" as built
    state "deploying to AWS dev" as deploying
    state "checking - stacks complete, deployment validation tests" as checking
    state "fixing - story-deploy-fix" as fixing
    state "built record, differences sent to the architecture stage" as record
    state "pull request open, shepherd working" as shepherding
    state "tested - what it built set verified" as verifiedS
    state "merged" as merged
    state "deployed - status deployed" as closed
    state "held - until its inputs change" as held
    state "open - cause reported to the owner" as stuck
    state "waiting for a correction record" as design

    [*] --> building
    building --> built : the last Task built and tested
    built --> deploying : the deploy lane starts the deploy [something to deploy to AWS]
    built --> record : the deploy lane starts the deploy [nothing to deploy to AWS] / recorded
    deploying --> fixing : what other Stories deployed conflicts
    deploying --> checking : every stack complete
    deploying --> fixing : a stack failed
    checking --> record : the deployment validation tests pass
    checking --> fixing : a deployment validation test fails
    fixing --> deploying : fix committed, or a rerun succeeds
    fixing --> held : the same failure after two fixes of this dispatch, six fixes spent, the fix stalled, or owner aws-dev
    held --> fixing : code or stacks changed, or the supervisor started
    fixing --> design : resolution design or outside with a repository / correction recorded
    fixing --> checkwait : outside with owner pipeline / no record
    checkwait --> deploying : the template check or the code changed, or the supervisor started / fix step settled with no agent
    design --> fixing : the correction is done, the code changed, or the supervisor started
    record --> shepherding : branch pushed, pull request opened with skillspoke-pr
    shepherding --> shepherding : the shepherd pushes a fix / checks re-run
    shepherding --> verifiedS : checks pass / what the Story built and tested set verified
    verifiedS --> merged : threads resolve / GitHub auto-merge
    shepherding --> shepherding : checks failed on a head not yet shepherded / the shepherd is started
    shepherding --> stuck : the shepherd ended and the head still fails, the pull request merged with a failed check, or it was closed twice / deploy-stopped finding
    merged --> closed : the driver sets the Story's status to deployed
    record --> closed : develop already holds its content
    closed --> [*] : the owner closes the Story on acceptance
```

## 9. Where the stores are read and written

**Subject:** every read and write the deploy makes.
**Scope:** one Story's deploy, and the verified flag on what it built.
**Purpose:** which step touches beads, the matrix, arc42 (vault), the vault, git / GitHub and AWS
dev, and how.
**Boundary:** the order of the reads and writes is in sections 2 to 7.
**Sources:** the owner: "arc42 is both input and out. The matrix is both input and output.", "The
matrix does not include stories and tasks (it isn't a build tracker), and it doesn't care about
what has actually been deployed." and "The architecture process is designed to clean up the
matrix is it works, and the same with the build."; `git-conventions.md` and `AGENTS.md`, quoted
in sections 3 and 6. For the deploy lane, the code: `ops/sdlc-automation/keeper.py`,
`supervisor.py`, `selection.py` and `storydeploy.py`.

```mermaid
sequenceDiagram
    autonumber
    participant KP as keeper.py - supervisor.py deploy lane
    participant DP as cdk deploy script and check
    participant FX as story-deploy-fix
    participant BR as Built record
    participant AM as architecture-maintainer, in the architecture stage
    participant PR as Pull request and shepherd
    participant VF as Verification step
    box Stores
        participant BD as beads
        participant MX as matrix
        participant A42 as arc42 (vault)
        participant V as vault - built/
        participant G as git / GitHub
        participant AWS as AWS dev
    end

    KP->>BD: reads the Story and its Tasks
    DP-)G: merges develop and what other open Stories deployed, keeps the deployed commit as a ref
    DP->>MX: reads stacks, SSM parameter names, writing and reading stacks
    DP->>G: synthesizes from the Story's branch
    DP-)AWS: deploys stacks in dependency order, which read and write SSM parameters
    FX->>A42: reads the full architecture of the component
    FX-)G: commits fixes on the Story's branch
    BR->>A42: reads effective documents
    BR-)V: writes what was built where it differs, against the element
    AM-)A42: writes corrections, in-review then effective when approved
    AM-)MX: corrects to match
    PR-)G: pushes the branch, one pull request, merged by GitHub
    PR-)BD: records the pull request
    VF-)MX: sets verified on what the Story built and tested, when its checks pass and before the merge
    KP-)BD: sets the Story bead's status to deployed
```

Notes on the diagram:

- The matrix gets no Story, no Task and no record of what is deployed. Its only writes from this
  pipeline are the corrections the architecture stage makes from the built record and the verified
  marks.
- AWS dev can be torn down and redeployed; what is deployed there is never a source of matrix
  facts.

## 10. The agents and roles the deploy starts

**Subject:** every role that does work in the deploy.
**Scope:** one Story's deploy and the verified flag on what it built.
**Purpose:** each role, whether an agent or a script fills it, and the subject that gives a named
agent a reason to be used.
**Boundary:** how a specialist is chosen is plan question 4.
**Sources:** the owner: "Ever agent needs to have a reason to be used.", "I also do not want a
pipeline that blindly sends everything to ever agent", "I do prefer to spin up agents in headless
claude sessions to do work, and then get out." and "i'm a huge fan of the contracs being
deterministic in files and code"; `git-conventions.md` on the shepherd; the owner: "keeper is what
knows to deploy a story."; `ops/sdlc-automation/keeper.py`, `supervisor.py`, `selection.py`, `storyscope.py` and `storydeploy.py`, for who starts the deploy and sets the Story `deployed`.

| Role | Who fills it | Reason it is used |
|---|---|---|
| Starts the deploy of a Story, starts the verification of what it built, and sets the Story bead's status to `deployed` | The deploy lane of `supervisor.py`, which `keeper.py` runs (the owner: "keeper is what knows to deploy a story"; `selection.select_deploy`, `storydeploy.py`) | Knows the Story's Tasks are all built, and is the one setter of pipeline states |
| Reads whether the repository has anything to deploy to AWS, and records the correction of a `no-deploy-task` | `orchestrator/flows/deploy_mechanism.py` | Whether the Story's branch or develop holds a CDK app, whether their Taskfiles declare `deploy` (`task --list-all --json`), and whether the repository's type deploys through one (`build_delivery`) |
| Takes in what other Stories deployed | `orchestrator/flows/deploy_integration.py` | A deployment removes what its branch lacks |
| Runs `cdk deploy`, or `task deploy` when there is no root `cdk.json` | A script | Running a named command needs no reasoning |
| Decides that the deployment works | A script: every stack complete and `task test:deployment`, when declared, passing | Deploy success alone does not show the code runs |
| Fixes a failed deploy | `deploy-failure-fixer` | Its subject: diagnosing a failed integration, synth, deploy, verification or deployment validation test and resolving it: a fix in the worktree with its tests, a rerun shown to succeed, or a correction for whoever must act |
| Records a correction the deploy cannot make | `orchestrator/flows/deploy_corrections.py`, called by the fix and the mechanism step and run by the driver's workspace, SSM and stack recovery steps | A correction record is the elaboration lane's input, and the Story waits on it |
| Records what was built where it differs | For example `built-architecture-comparer` | Its subject: "Compare the code one Story built with the approved architecture for its elements and record each difference" |
| Corrects arc42 and the matrix from the built record, and takes a design-changing finding | `architecture-maintainer`, in the architecture stage | The arc42 writer; architecture has one approver |
| Approves that correction | The architecture agent responsible for approving the architecture | An `effective` document is an approved one |
| Opens the pull request | `skillspoke-pr`, run by the deploy in the Story's worktree | `git-conventions.md` |
| Gets the pull request to merge | The shepherd | `git-conventions.md`: "fixes until checks pass and threads resolve" |
| Merges | GitHub auto-merge | `git-conventions.md`: "Never ask the owner to merge, and never merge yourself." |
| Sets what the Story built and tested verified | A deterministic step, run when the Story's test passes, before the merge | The condition is factual |

## Open questions

Q1 to Q16 are the owner's questions from the elaboration plan.

- **Q4. How are specialists chosen?** Appears in the legend. Section 4's fixer is one fixed
  specialist, `deploy-failure-fixer`, whose subject is every deploy failure.
  Recommendation, as the plan gives it: the step that has the reasoning names the subjects that
  need a specialist, with the reason for each, and the workflow sends the work to the specialist
  for each named subject, from a list of subjects and specialists the owner approves. Reason: the owner: "What I do
  not want is python code deciding which specialists to use" and "Ever agent needs to have a
  reason to be used."
- **Q15. How is an SSM parameter recorded in the matrix?** Appears in section 3. Recommendation,
  as the plan gives it: as its own entry, linked from the stack that writes it and to each stack
  that reads it. Reason: the deploy then reads the parameter name and the writing stack by
  following links.
