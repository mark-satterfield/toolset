# The pipelines: deploy

Parent: [The pipelines: overview](pipelines.md)

The deploy pipeline runs once per Story. It takes a Story whose Tasks are all built, each Task's
code and tests merged into `develop` through the Task's own pull request, and produces the Story's
repository's one stack deployed to AWS dev with CDK from a fresh checkout of `develop` when it has
anything to deploy, the deployment working, and sets the Story's status to `deployed`. The Story has
no worktree, no branch and no pull request, and the deploy opens no pull request; a deploy fix opens
its own. When the Story's test passes (the deploy of `develop` and the test that its CDK deployment
works; every Task's pull request passed its CI checks before it merged), what the Story built and
tested is set verified in the matrix. Deploying to AWS dev is the last step of building, not a
release. This document draws the deploy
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
| `sdlc.py` | The SDLC process in `ops/sdlc-automation`, which only the owner runs; its deploy lane starts the deploy of a Story as the item process `story-deploy` and sets the Story bead's status to `deployed` when the attempt hands back `advanced` ([driver](pipelines-driver.md)) |
| beads | The issue tracker that holds the Epic, its Stories and their Tasks |
| matrix | The one record of how Epics, documents, resources, stacks, SSM parameters and repositories relate ([requirements/matrix.md](../requirements/matrix.md)). It holds no Story and no Task |
| arc42 (vault) | The arc42 architecture and design documents in the `skillspoke-docs` vault |
| vault | The `skillspoke-docs` vault outside arc42, for example the record of what was built (`tech/architecture/built/`) |
| git / GitHub | The Story's repository: `develop`, the fresh checkout of it the deploy makes, and each deploy fix's own branch, worktree and pull request |
| AWS dev | The one development AWS account, with the CloudFormation stacks CDK deploys |
| "(no agent yet)" | A role the owner's design has that no agent file implements today |

Agents are named by their role. Where a roster agent fits a role, it is named "for example", with
the subject in its own file that gives it a reason to be used. Which agent is started is reasoning,
not code (the owner: "What I do not want is python code deciding which specialists to use");
how it is chosen is plan question 4.

## 1. One Story, through deploy

**Subject:** the deploy of one Story.
**Scope:** from a Story whose Tasks are all built (their pull requests merged into `develop`) to
what it built set verified and the Story set `deployed`.
**Purpose:** the order of the steps, what each needs before it starts, and where each loop ends.
**Boundary:** the build of each Task is in [build](pipelines-build.md); each step here is drawn in
detail in the sections that follow. How a lane takes, settles and backs off an item is the
[driver](pipelines-driver.md).
**Sources:** the owner: "keeper is what knows to deploy a story."; the code: the deploy lane of the
SkillSpoke driver (`ops/sdlc-automation/lanes.py`, `DeployRank`) takes a Story only when it has at
least one Task and every Task of it is `built`, `deployed` or closed, and runs one Story of a
repository at a time (the lane's exclusive key is the repository); it starts the item process
`orchestrator/run.py story-deploy --bead <story>`, whose flow is
`orchestrator/flows/story_deploy/flow.py`; when that process hands back `advanced`, the lane sets the
Story's status to `deployed`. The requirements row for Deploy: "A Story whose Tasks are all built"
([requirements/pipelines.md](../requirements/pipelines.md)); publishing, the owner: "deploy means
deploy to AWS. It doesn't mean publish to codeartifact" (a package is published by its release
Task's build, [build](pipelines-build.md), "Releasing a package"); not every repository has a stack,
the owner: "I want to remind you that not all repos have stacks."; verification, the owner, quoted
above; the statuses, [requirements/pipelines.md](../requirements/pipelines.md), "Statuses, and the
owner's acceptance"; a deploy fix's pull request, `git-conventions.md`, which section 6 links to.

The steps are the deploy pipeline's in `pipeline-steps.json` (`pipelines.deploy`), one module of
`orchestrator/flows/story_deploy/` per part: `workspace.py` (`deploy:workspace`; the checkout itself
is `checkout.py`), `synth.py`
(`deploy:synth`, `deploy:ssm-check`), `deploy.py` (`deploy:deploy`, `deploy:verify`), `failure.py`
and `fix.py` (the fix rounds), and `closing.py` (`deploy:mechanism`, `deploy:built-version`,
`deploy:mark-verified`, `deploy:close`). The up-front plan is `deploy:mechanism`, `deploy:workspace`,
`deploy:built-version`, `deploy:mark-verified` and `deploy:close`; every other step is added by the
step before it. Each attempt rebuilds the plan from the Story's `run_progress` and the completion
records of its done steps (`core/progress_run.py`), so a Story resumes where it stopped and the step
names stay the ones its progress recorded.

```mermaid
flowchart TD
    start(["The deploy lane starts story-deploy for a Story whose Tasks are all built"]) --> look["deploy:mechanism: read whether the code holds a CDK app and whether its Taskfile declares deploy"]
    look --> landed{"Every Task of the Story built, deployed or closed?"}
    landed -->|"no"| waitT(["again, reason backoff: checked again on the next dispatch"])
    landed -->|"yes"| co["deploy:workspace: fresh detached checkout of origin/develop"]
    co --> what{"Does the repository deploy to AWS?"}
    what -->|"no"| merge2(("merge"))
    what -->|"yes"| synth["deploy:synth: cdk synth and the template check, or the dry run of task deploy - section 3"]
    synth --> ssm["deploy:ssm-check: does AWS dev hold every SSM parameter the deploy reads? - section 2"]
    ssm -->|"a parameter another repository's undeployed Story publishes"| waitP(["again, reason backoff, until the producer's deploy creates it"])
    ssm -->|"an export the assembly imports is missing"| waitP
    ssm -->|"all present"| dep["deploy:deploy: stack recovery, then cdk deploy --all, tagged DeployedCommit, or task deploy"]
    dep --> works{"deploy:verify: every stack complete and the deployment validation tests passing?"}
    works -->|"yes"| merge2
    synth -->|"failed"| round
    ssm -->|"a parameter nothing still to deploy publishes"| round
    works -->|"no"| round["fix round deploy:fix-N: deploy:fix, then its pull request and merge wait - section 4"]
    round -->|"changed and merged, or rerun"| synth
    round -->|"limits spent, outside the Story's code, or stalled"| failedA(["the attempt fails with a deploy-stopped finding"])
    merge2 --> built["deploy:built-version: what was built that differs from arc42 is recorded and sent to the architecture stage - section 5"]
    built --> ver["deploy:mark-verified and deploy:close: what the Story built and tested is set verified in the matrix - section 7; the checkout is removed"]
    ver --> doneS(["advanced: the deploy lane sets the Story's status to deployed"])
```

Notes on the diagram:

- A script runs `cdk deploy`, and an agent works only on a failure, because running a named command
  needs no reasoning. Every `cdk` command goes through the `Cdk` port (`atw.adapters.cdk.CdkCli`,
  `npx --yes aws-cdk@latest`) and every AWS call, read or deletion, through the `Aws` port (`atw.adapters.aws.AwsCli`).
- A repository deploys when `develop` holds a root `cdk.json`, or a Taskfile that declares the
  standard `deploy` task, because the repository's own files are the one source of how it deploys.
  Whether it publishes a package plays no part. A checkout with no root `cdk.json`, for example a
  static site's, is deployed by `task deploy` (section 3). The build of each Task gives its repository
  the `deploy` task its type requires ([build](pipelines-build.md), "Delivery entry points").
- A repository with neither is `no-deploy-task` when its type, the suffix of its main folder's name,
  delivers through a `deploy` task (`build_delivery.ENTRY_POINTS`), or when its Taskfile declares a
  deploy task under another name, which the pipeline never guesses at. `deploy:mechanism` records it
  with the statement of what the standard `deploy` task must do, and `deploy:workspace` starts a fix
  round with it (section 4), whose fixer adds the `deploy` task on the fix's own branch; once the fix's
  pull request has merged, the synth after the round runs `task deploy` from the fresh checkout.
- Before the checkout, `deploy:workspace` confirms that every Task of the Story landed: its status is
  `built`, `deployed` or closed, which its build sets once its pull request merged or it had nothing
  to merge ([build](pipelines-build.md), "The Task's pull request"). While one has not, the Story is
  handed back `again` with reason `backoff`, no failure.
- A step that waits for something outside the Story raises `StepWaitError`, which hands the Story
  back `again` with reason `backoff`; nothing is held and no stop file exists. Every other problem
  fails the attempt with its finding on the Story, and the lane backs the Story off (from 5 minutes,
  doubling to 6 hours); the next attempt resumes from the Story's progress.
- A fix continues only while the failures change (section 4): an attempt runs at most six fixes and
  at most two of one failure, and then fails, so one failing Story's work is bounded and does not
  hold up the rest; the next attempt has the whole allowance again.
- A Story is deployed when every Task's pull request has merged into `develop` and the deploy of
  `develop`, when its repository has one, was verified working, because both are proof. The flow
  writes no status: the deploy lane sets `deployed` when the attempt hands back `advanced`, because
  the driver is the one setter of pipeline states. Only the owner closes the Story, on acceptance
  ([driver](pipelines-driver.md), section 4.2).
- The environment is the one the driver names in `ATW_DEPLOY_ENV`, and the AWS profile the one in
  `ATW_AWS_PROFILE`; every CDK command passes `--profile <profile> --context env=<environment>`, and
  every task command runs under `AWS_PROFILE=<profile>` with `ENV=<environment>`.
- The deploy checks nothing the build already did, because the owner wants trust: "I need more
  fault-tolerance for the pipeline, and need more trust." The repository's deployment validation
  tests run here, after the stacks are verified: its `test:deployment` task, in the deploy's fresh
  checkout of `develop`, when its Taskfile declares that task.
- The deploy adds no Story and no Task to the matrix. The owner: "The matrix does not include
  stories and tasks (it isn't a build tracker), and it doesn't care about what has actually been
  deployed."

## 2. What a deployment takes in first

**Subject:** what the deploy checks and reads before `cdk deploy` runs.
**Scope:** from the Story taken to the deploy starting.
**Purpose:** the checkout, and the SSM parameters and CloudFormation exports the deploy needs from
other repositories.
**Boundary:** the deploy itself is section 3.
**Sources:** `orchestrator/flows/story_deploy/workspace.py`, `checkout.py`, `ssm_check.py` and `export_check.py`; the deploy lane's rank
(`DeployRank`).

A deployment replaces a repository's stacks with the ones the deployed code defines, so a resource
the code lacks is removed. The deploy therefore deploys `develop`, which is the truth, from a fresh
detached checkout of `origin/develop`, `<repository>/.worktrees/deploy-<story>`, made after a fetch
and replacing an older one. One deploy of a repository runs at a time, because the deploy lane's
exclusive key is the repository; no lock file is kept.

`deploy:ssm-check` reads the SSM parameters the deploy reads: those the stacks of the synthesized
assembly read, or, with no root `cdk.json`, those the dry run of each deploy command names. It asks
AWS dev which exist (`Aws.ssm_parameters_exist`), in each stack's own region.

- A missing parameter that another repository publishes (its stacks in the matrix publish it), where
  every such repository has a Story not deployed yet, is waited for: the Story is handed back `again`
  with reason `backoff` until those Stories deploy. The deploy lane ranks a Story that blocks a Story
  of another repository first, so the producer deploys first.
- Any other missing parameter (none publishes it, or its producers are all deployed and AWS dev
  still lacks it) is the Story's own code to fix: the step records it as a failure of the deploy and
  starts a fix round (section 4). The deploy never fixes another repository.

With every parameter present, the step reads the CloudFormation exports the assembly's stacks
import by a literal name (`Fn::ImportValue`), leaving out those another stack of the same assembly
declares, because this deploy creates them. It asks AWS dev for each region's exports
(`Aws.exports`). While one is missing, the Story is handed back `again` with reason `backoff`: the
matrix records no producer of an export, so the Story waits for the deploy of whichever repository
creates it.

The template check runs on every synth (section 3), because the deploy has no record of the build's
own run of it on this commit.

## 3. Deploy to AWS dev with CDK

**Subject:** the synth, the deploy and its verification.
**Scope:** from the fresh checkout to every stack verified and the deployment validation tests
passing.
**Purpose:** each command, what it records, and what a failure starts.
**Boundary:** a failure's fix is section 4.
**Sources:** `orchestrator/flows/story_deploy/synth.py`, `deploy.py` and `stack_recovery.py`; the `Cdk` and `Aws` ports
(`lib/atw/ports.py`).

```mermaid
flowchart TD
    co(["Fresh checkout of develop"]) --> app{"root cdk.json?"}
    app -->|"yes"| inst["task install, when the Taskfile declares it"]
    inst --> syn["Cdk.synth --context env=environment"]
    syn --> tc["template_check.py on the assembly"]
    app -->|"no"| dry["task deploy --dry for each recorded command; a command that publishes is refused"]
    tc --> ssm["deploy:ssm-check - section 2"]
    dry --> ssm
    ssm --> rec["stack recovery: clear what CloudFormation must clear before it deploys again"]
    rec --> dep["Cdk.deploy --all, every stack tagged DeployedCommit; or task deploy under the deploy's AWS profile"]
    dep --> settle["Aws.stack_state of each stack of the assembly until none is in progress"]
    settle --> ok{"exit 0, every stack CREATE_COMPLETE or UPDATE_COMPLETE and tagged with the deployed commit?"}
    ok -->|"yes"| tests["task test:deployment, when declared"]
    ok -->|"no"| fail["deployFailure with the stacks and the resources the latest operation failed"]
    tests -->|"exit 0"| done(["stacks recorded"])
    tests -->|"otherwise"| fail
    syn -->|"failed"| fail
    tc -->|"exit 1: a finding"| fail
    fail --> round(["fix round - section 4"])
```

Notes on the diagram:

- The synth runs `cdk synth --profile <profile> --context env=<environment> --output cdk.out --quiet`
  in the checkout; the template check (`skills/polyrepo-repo/scripts/code_checks/template_check.py`)
  checks the assembly for what AWS rejects only at deploy time (for example the text of an EC2
  security group). Exit 1 is a finding of the Story's code and starts a fix round; any other failure
  of the check fails the attempt, because the check itself is broken.
- Before a CDK deploy, stack recovery (`stack_recovery.py`) clears what CloudFormation must clear
  first, through the `Aws` port, and only once the deploy's profile is shown to reach the account of
  the `dev` profile:
  - a stack in `ROLLBACK_COMPLETE`, `ROLLBACK_FAILED`, `CREATE_FAILED` or `DELETE_FAILED` is deleted
    (`Aws.delete_stack`), after each resource of it that failed because its name was taken has that
    name cleared;
  - a name conflict CloudFormation's early validation reported on the stack's newest failed change
    set (`Aws.change_set_rejections`) has that name cleared; the stack stays;
  - a stack in `UPDATE_ROLLBACK_COMPLETE` whose replacement of a Route 53 Resolver query logging
    association was refused while the current one stood has the current one released
    (`Aws.release`); the stack stays.

  A name is cleared (`Aws.delete_orphan`) only when the stack's own template gives the resource that
  literal name, the type is one recovery clears (`stack_recovery.NAME_PROPERTIES`: SQS queue,
  DynamoDB table, log group, SSM parameter, Lambda function) and no stack owns the existing resource
  (`Aws.stack_owner`). Each cleared name is recorded in `clearedOrphans`, and a name that blocks the
  Story's deploy again after it was cleared once is refused. What recovery refuses is left for the
  failure that follows (section 4).
- The deploy runs `cdk deploy --all --require-approval never` with `--tags DeployedCommit=<commit>`,
  so each stack carries the develop commit it was deployed from, and records `deployOutput`
  (`{ deployedCommit, exitCode, tail }`), whatever its exit status. The CDK CLI compares a stack's
  tags as well as its template before it skips an unchanged stack, so a new commit always updates the
  tag.
- `deploy:verify` waits for every stack of the assembly to leave its `*_IN_PROGRESS` status, polling
  from 5 to 60 seconds for at most 30 minutes. The deploy counts only when the command exited 0 and
  every stack is `CREATE_COMPLETE` or `UPDATE_COMPLETE` (`story_deploy_args.VERIFIED_STATUSES`) and
  holds the deployed commit in its `DeployedCommit` tag, read back through `Aws.stack_tags`; a stack
  that holds another commit is a failure of the step `verify`. With no root `cdk.json` the exit
  status of `task deploy` decides.
- A failure records `deployFailure` (`{ step, output, stacks, resourceFailures, earlierFixes }`,
  `story-deploy-args.schema.json`, `DeployFailure`) and `failedHead`, the develop commit that failed.
  `resourceFailures` are the resources each failed stack's latest operation failed, read from its
  stack events (`Aws.stack_events`) back to the stack's own `*_IN_PROGRESS` event, without those
  CloudFormation only cancelled ("Resource creation cancelled").
- The deployment validation tests run under the deploy's AWS profile, in the checkout, after every
  stack is verified; a failure is the step `deployed-tests`.

## 4. The fix of a failed deploy (story-deploy-fix)

**Subject:** one fix of a failed synth, SSM check, deploy, verification or deployment validation
test.
**Scope:** from the failure recorded to the deploy running again, or the attempt failing.
**Purpose:** the fix round, its limits, and how each resolution continues.
**Boundary:** how a pull request is opened, shepherded and merged is `git-conventions.md` (section 6).
**Sources:** `orchestrator/flows/story_deploy/failure.py`, `fix.py`, `settle.py`, `stack_recovery.py` and `plan.py`, and
`orchestrator/flows/story_deploy_fix.py`, whose steps run under `deploy:fix`.

```mermaid
sequenceDiagram
    autonumber
    participant S as Failing step
    participant R as Fix round deploy:fix-N
    participant F as deploy:fix - story-deploy-fix steps
    participant FX as deploy-failure-fixer
    participant CA as cdk-stack-author
    participant PR as deploy:fix-pull-request
    participant MW as deploy:fix-merge-wait
    box Stores
        participant G as git / GitHub
        participant BD as beads
    end

    S->>S: signature of the failure; the attempt's fix limits
    alt limits spent
        S-)BD: deploy-stopped finding on the Story
        S-->>S: the attempt fails
    else
        S->>R: deployFailure with earlierFixes; fix round, then deploy:synth
        R->>F: deploy:fix with the failure
        opt the cause is known: develop moved, missing upstream, recovered or stale
            F->>F: settled with no agent; the synth after the round deploys again
        end
        F-)G: worktree on deploy-fix/repository-head-n, cut from the failed commit
        F->>FX: diagnose and fix
        opt a CDK cause
            F->>CA: the CDK fix in the same worktree
        end
        F->>F: deploy:fix-verify and deploy:fix-commit
        alt changed
            F->>PR: open the fix's pull request into develop with ATW_PR_COMMAND
            PR-)G: skillspoke-pr pushes, opens with auto-merge and starts the shepherd
            MW->>G: while open, again with reason pull-request and prUrl
            MW->>G: merged, merge commit on develop's first-parent history; fix worktree and branch removed; fresh checkout of develop
        else rerun
            F-)G: fix worktree and branch removed
        else outside, aws-dev or pipeline, or stalled
            F-)BD: deploy-stopped finding naming the owner and the cause
            F-->>F: the attempt fails
        end
    end
```

Notes on the diagram:

- A failure is identified by its signature (`plan.failure_signature`): the failure step and the
  sorted `logicalId: reason` of each failed resource, else its first error, with times, identifiers
  and counts removed from the reasons. Each failure that may be fixed adds, after the failing step, a
  fix round: a container step `deploy:fix-<n>` holding `deploy:fix` with the failure as its
  parameter, followed by `deploy:synth`, so the deploy runs again from the synth. The round's number
  counts the Story's rounds, so its step key, `story-deploy/deploy:fix-<n>`, is recorded once in the
  Story's progress.
- The fixer is told what the Story's earlier fixes did (`earlierFixes`, the newest ten), and, for a
  failure a fix of this attempt already targeted, that the earlier fix's cause was wrong.
- An attempt runs at most six fixes (`plan.MAX_FIXES_PER_ATTEMPT`) and at most two of one signature
  (`plan.SAME_FAILURE_FIXES`); a fix counts for the attempt when it finished after the attempt began.
  Past either, the failing step records a `deploy-stopped` finding and the attempt fails; the lane
  backs the Story off, and the next attempt has the whole allowance again.
- `deploy:fix` cuts the fix's own branch, `deploy-fix/<repository>-<first 12 characters of the
  failed develop commit>-<n>`, in its own worktree,
  `<repository>/.worktrees/deploy-fix-<repository>-<head>-<n>`; a worktree an earlier attempt of the
  same fix left is used as it is. Its children are the story-deploy-fix steps (`deploy:fix-author`,
  `deploy:fix-cdk`, `deploy:fix-verify`, `deploy:fix-commit`); a failed measurement or commit goes
  back to the fixer once in the attempt, and a second failure ends the fix as `fix-stalled`, which
  fails the attempt.
- The fixer's resolution decides what follows. `changed`: the fix is committed on its branch, and
  `deploy:fix-pull-request` and `deploy:fix-merge-wait` are added to the round; where the
  specification requires what AWS refuses, the fixer changes the code to what AWS accepts and states
  the departure, which the Story's built version records (section 5). `rerun`: nothing in the code
  was wrong, and the synth after the round runs again. Any other resolution (`outside` with an owner,
  `aws-dev`, `pipeline`) records a `deploy-stopped` finding naming the owner and the cause, and the
  attempt fails.
- While GitHub reports the fix's pull request open, the Story is handed back `again` with reason
  `pull-request` and the pull request's URL, before the merge wait runs; the driver's pull request
  watcher dispatches the Story again once the pull request merged or closed. A pull request closed
  without merging is opened again once; closed a second time, the attempt fails.
- Once merged, the merge commit must be on `develop`'s first-parent history; the fix's worktree and
  local branch are removed and `develop` is checked out fresh, so the synth after the round deploys
  the fix with everything else on `develop`.
- Before its fixer starts, `deploy:fix` settles the failure with no agent where its cause is known
  (`settle.py`), and the synth after the round deploys again. A settled fix is recorded as a `fix`
  with its `cause` and counts against the attempt's limits like any other:
  - `changed`: `develop` moved past the failed commit; it is checked out fresh;
  - `upstream`: the failed output names an SSM parameter (`Unable to fetch parameters [...]`) or an
    export (`No export named ... found`) missing upstream; the SSM check after the round waits for it
    or fails it into the next round;
  - `recovered`: stack recovery (section 3) deleted a stack or cleared a name, with
    `deletedStacks` and `deletedOrphans`;
  - `stale`: a stack the failure recorded stands differently in AWS dev now.

  A failed synth, a deploy by `task deploy`, and a failure that follows a fix that only deleted
  stacks go to the fixer. A `deploy:fix` whose fixer already started in an earlier attempt goes on
  with the fixer. What recovery refused because the resource's type is not one it clears, or because
  the template gives it no literal name, is a gap in the recovery: the attempt fails with a
  `deploy-stopped` finding naming the missing `stack_recovery.NAME_PROPERTIES` entry. A name another
  stack owns, or one that blocks again after it was cleared once, is the repository's design: the
  fixer is given the failure with what the design must change added to its output.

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
        participant G as git / GitHub - the checkout of develop
        participant V as vault - built/
        participant A42 as arc42 (vault)
        participant MX as matrix
    end

    Note over DW,MX: after the deployment works
    DW->>CMP: the checkout of develop and the arc42 documents for what its Tasks build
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
  folder and in the step's `carriedFindings` value, and the deploy goes on to verification. A write outside the Story's bounds, a change
  to section 2 or a promotion the architecture tool refuses for another reason still fails the
  Story.
- Each built-version step that writes the vault commits and pushes exactly what it wrote
  (`vaultgit.commit_paths`): the accepted comparison its `built/<element>/` views, the accepted
  correction the effective documents it changed, the approval the documents it set effective, and
  the removal (`archstate.remove_built`) the built views it deleted
  ([pipelines.md](pipelines.md), "Every vault write is committed and pushed by the step that wrote it").
- The comparison runs after the deployment works, on the checkout of `develop` that was deployed, so
  the record describes what was deployed and works.
- The comparer's subject in its own file is "Compare the code one Story built with the approved
  architecture for its elements and record each difference", which gives it a reason to be used
  here.
- The comparison covers everything the approved documents state for the Story's elements, in
  arc42 and in the detailed architecture under `detailed/`: responsibilities, data ownership,
  interactions, placement, and the detailed design (routes, fields, keys, types, schemas, names).
  A name, field or value no approved document states is outside it. The "arc42 (vault)" store in
  the diagram stands for both.

## 6. Pull requests

The deploy opens no pull request; a deploy fix opens its own (section 4), and a Task's pull request is
the build's ([build](pipelines-build.md), "The Task's pull request"). The SkillSpoke repository's
`.claude/rules/git-conventions.md`, "Tier 1: the product flow", is the one home of how any pull request
is opened with `skillspoke-pr`, shepherded and merged by GitHub auto-merge.

## 7. Verification: the matrix's verified marks

**Subject:** the verified marks of what one Story built and tested.
**Scope:** from the Story's test passing (its deploy of `develop` verified working) to what it built
and tested set verified.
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
    participant K as sdlc.py deploy lane - story-deploy
    participant VS as Verification step - deterministic
    box Stores
        participant MX as matrix
    end

    K->>K: the deploy and task test:deployment passed on the deployed develop commit
    K->>VS: verify what the Story built
    VS->>MX: the stacks and entries the Story's Tasks state they built, and the relationships starting there
    MX-->>VS: entries and links, with their marks
    VS-)MX: verified set on every one of them
    VS-->>K: what the Story built is verified
```

Notes on the diagram:

- A deterministic step sets the mark when the Story's test passes, because the condition is
  factual and needs no judgment. It names no branch ([the matrix design](matrix.md), section 1.4.2).
- The deploy marks the matrix verified when the deploy and `task test:deployment` pass against the
  deployed `develop` commit. Every Task's pull request passed CI before it merged, so no Story pull
  request check is needed; together they are the "built and tested (including CI (CDK), which means
  deployemen must also work)" the owner requires
  ([requirements/pipelines.md](../requirements/pipelines.md)).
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
    state "every Task built, its pull request merged into develop" as built
    state "deploying a fresh checkout of develop to AWS dev" as deploying
    state "checking - stacks complete, deployment validation tests" as checking
    state "fixing - story-deploy-fix" as fixing
    state "fix pull request open, waiting for its merge" as fixpr
    state "built record, differences sent to the architecture stage" as record
    state "tested - what it built set verified" as verifiedS
    state "deployed - status deployed" as closed
    state "attempt failed - backed off, with a deploy-stopped finding" as held

    [*] --> building
    building --> built : the last Task's pull request merged into develop
    built --> deploying : the deploy lane starts the deploy [something to deploy to AWS] / fresh checkout of develop
    built --> record : the deploy lane starts the deploy [nothing to deploy to AWS] / recorded
    deploying --> checking : every stack complete
    deploying --> fixing : a stack failed
    checking --> record : the deployment validation tests pass
    checking --> fixing : a deployment validation test fails
    fixing --> fixpr : fix committed on its own branch / pull request opened with skillspoke-pr
    fixpr --> deploying : the fix merged into develop / a new fresh checkout of develop
    fixing --> deploying : rerun / the synth after the fix round runs again
    fixing --> held : two fixes of one failure or six fixes in this attempt, the fix stalled, or a cause outside the Story's code
    held --> deploying : the next attempt, after the lane's backoff / resumed from the Story's progress
    record --> verifiedS : the deploy and its tests passed on the deployed develop commit / what the Story built and tested set verified
    verifiedS --> closed : checkout removed, advanced / the deploy lane sets the Story's status to deployed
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
in sections 3 and 4. For the deploy lane, the code: `ops/sdlc-automation/sdlc.py` and `lanes.py`;
for the deploy, `orchestrator/flows/story_deploy/`.

```mermaid
sequenceDiagram
    autonumber
    participant KP as sdlc.py deploy lane - story-deploy
    participant DP as cdk deploy script and check
    participant FX as story-deploy-fix
    participant BR as Built record
    participant AM as architecture-maintainer, in the architecture stage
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
    DP->>G: checks out origin/develop fresh, detached
    DP->>MX: reads stacks, SSM parameter names, writing and reading stacks
    DP->>G: synthesizes from the checkout of develop
    DP-)AWS: deploys stacks in dependency order, which read and write SSM parameters
    FX->>A42: reads the full architecture of the component
    FX-)G: commits a fix on its own branch, pushes it and opens its pull request into develop
    BR->>A42: reads effective documents
    BR-)V: writes what was built where it differs, against the element
    AM-)A42: writes corrections, in-review then effective when approved
    AM-)MX: corrects to match
    VF-)MX: sets verified on what the Story built and tested, when the deploy and its tests passed on the deployed develop commit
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
knows to deploy a story."; `ops/sdlc-automation/sdlc.py` and `lanes.py`, for who starts the deploy and sets the Story `deployed`.

| Role | Who fills it | Reason it is used |
|---|---|---|
| Starts the deploy of a Story, starts the verification of what it built, and sets the Story bead's status to `deployed` | The deploy lane of `sdlc.py` (the owner: "keeper is what knows to deploy a story"; `lanes.py`), which starts `orchestrator/run.py story-deploy` | Knows the Story's Tasks are all built, and is the one setter of pipeline states |
| Reads whether the repository has anything to deploy to AWS, and rules a `no-deploy-task` for the deploy fix | `orchestrator/flows/deploy_mechanism.py` | Whether `develop` holds a CDK app, whether its Taskfile declares `deploy` (`task --list-all --json`), and whether the repository's type deploys through one (`build_delivery`) |
| Runs `cdk deploy`, or `task deploy` when there is no root `cdk.json` | A script: `orchestrator/flows/story_deploy/deploy.py`, through the `Cdk` port | Running a named command needs no reasoning |
| Decides that the deployment works | A script: every stack complete and `task test:deployment`, when declared, passing | Deploy success alone does not show the code runs |
| Fixes a failed deploy | `deploy-failure-fixer` | Its subject: diagnosing a failed synth, deploy, verification or deployment validation test and resolving it: a fix in the deploy fix's own worktree with its tests, landed through its own pull request, a rerun shown to succeed, or the name of whoever outside the repositories must act |
| Records what was built where it differs | For example `built-architecture-comparer` | Its subject: "Compare the code one Story built with the approved architecture for its elements and record each difference" |
| Corrects arc42 and the matrix from the built record, and takes a design-changing finding | `architecture-maintainer`, in the architecture stage | The arc42 writer; architecture has one approver |
| Approves that correction | The architecture agent responsible for approving the architecture | An `effective` document is an approved one |
| Opens the pull request | `skillspoke-pr`: run by the build in the Task's worktree for a Task, by the deploy fix in its own worktree, and by a release Task's build in its release worktree; the deploy opens none | `git-conventions.md` |
| Gets the pull request to merge | The shepherd | `git-conventions.md`: "fixes until checks pass and threads resolve" |
| Merges | GitHub auto-merge | `git-conventions.md`: "Never ask the owner to merge, and never merge yourself." |
| Sets what the Story built and tested verified | A deterministic step, `deploy:close` (`matrixcode.record_verified`), run when the Story's deploy of `develop` and its tests pass | The condition is factual |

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
