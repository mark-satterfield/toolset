# The repository span

Code: `orchestrator/flows/repo_scoping.py`, `repo_placement.py`.

The span is what the Epic's Stories build, grouped by repository. A Story is one repository's
share of what the Epic's architecture adds or changes. No session is started. The span is the
first step of the outermost step "Specs and Stories"; its script key is still
`atw-matrix epic --closure` (renaming it needs a journal migration).

## What the step reads

- The architect's result: `architecture_files.read_result(run, read_context(run))`, the file
  `<work>/architecture/result.json` that `<work>/architecture/context.json` names as
  `resultPath`. The two fields read are `addedOrChangedElements`, the matrix ids of every element
  the design adds or changes for the Epic, and `unchangedWorkElements`, the existing elements the
  architect names as where the Epic's work that leaves them unchanged lands. The Stories build in
  both: an Epic that adds a service and changes the wording of an existing page has work in each,
  and an Epic that only changes the wording of a page still has a spec. The TRD is not read here; its requirements reach
  every Story because the spec authors and reviewers are handed the TRD file.
- The matrix (`atw-matrix`'s file), used only to find the stacks each item is built in
  (`repo_scoping.placements`) and each stack's repository, the documents that describe it
  (`describedBy`), an event's description and architecture-side producers (as information on
  its item), and the architecture-side dependency relationships between the items.
- The project's naming command (`$ATW_NAMING_COMMAND`, `name check <stack name> --kind
  repository`, then `name convert <stack name> --from cdk-stack --to repository`), for the
  repository of a stack that names none.
- The repository inventory, read once without fetching (`polyrepo inventory --no-fetch`), and
  `polyrepo inventory --no-fetch --all --name <name>` for the one repository a creation looks up.
- The GitHub organisation repositories are created in: `github_owner` of the `polyrepo` tool's
  configuration (`.polyrepo/config.yaml`, found as the tool finds it: `$POLYREPO_CONFIG`, the
  working directory or a folder above it, then the control repository), for the GitHub
  membership check before a repository is created.

## What the Story builds

`story_build_entries` is the result's ids and nothing more: what a Story builds is every
architecture-side element the architect names as new or changed, of any kind. Each entry is
built in the stacks `placements` names: for an event, each stack that holds one of its
architecture-side producers (`Matrix.publisher_stacks`); for any other entry, the stack the
architecture side places it in (`matrixtraverse.authority_holder`). A routing rule is placed in
its home stack, the stack of its targets. Each entry and stack becomes one item
(`story_builds`): its id (`E<n>`), its matrix id, its name, the documents that describe it, kind
`implementation-gap`, the stack's repository, the evidence `[<matrix id>, "architecture result"]`,
and the items it requires and is required by. An event built in several stacks has one item per
stack, each with the same matrix id. An event's item also carries, as information:

- `trigger`: the event's description, the event entry's purpose.
- `publishedBy`: each architecture-side producer homed in the item's stack, as the id of the
  item that builds it when one in the same item set does, else as its matrix id.

`requires` is the other items its dependency relationships on the architecture side reach
directly (`BUILD_DEPENDENCY_KINDS`). Publishing an event, a rule matching an event and a call make
no build dependency: a caller is built against the callee's specified contract, so a call holds
only at run time. A rule's `onBus` and `routesTo`, an import, a layer used, a value read and
shared infrastructure run in do. A repository-side relationship never makes a `requires`, and a
dependency on something no Story builds is context, not an item. A dependency that ends at a
stack, or at a layer or package homed in one (`matrixtraverse.build_home`), such as an `imports`
of a library's stack through its package, reaches the items built in that stack, never those of
the item's own stack (`_needed_items`). `build_context` follows the
same kinds and calls for `dependsOn` (`CONTEXT_DEPENDENCY_KINDS`): what a Task calls is context.
The rule is stated once, as `matrix_contract.NO_BUILD_ORDER_KINDS`, and every step that turns a
`requires` into a Task edge (`hierarchy.derive_prerequisites`, `hierarchy.task_grouping_problems`,
`beadwrite.closure_task_edges`) applies it again to the relationships the matrix states between
the two entries (`hierarchy.build_relations`: to the required entry itself, else to the stack it
is homed in or a layer or package of that stack), so a `requires` a span file wrote before the rule
makes no edge. A `requires` is between items, not Tasks: it becomes a Task edge only when one Task
builds each of the two items; otherwise which Tasks consume and provide it is judged from the
Tasks' content (the decomposer's edges within a Story, the mapper's `itemNeeds` across Stories).
A need stated through the required item's stack (`hierarchy.build_via`), such as an import of a
library, is satisfied by that stack's release, not by one element of it: across Stories its
providers are the Tasks of the required item's Story that no other Task of that Story depends on
(`beadwrite._release_builders`; for a library Story, the Task that releases the package), and the
edge's reason names the relationship `via` the stack.

Everything else the Epic reaches in the matrix is context: the Tasks are handed it as what they
depend on (`task-decomposition.md`), never as work.

## Failures

`story_build_problems` reports, one sentence each, a text that is not a matrix id, and an entry
of `story_build_entries` that the matrix lacks, that is not on the architecture side, that is an
event whose purpose (its description) is empty, or that is built in no stack (for an event: none of
its architecture-side producers is homed in a stack). The architect's step refuses such a result (`architecture.md`); the span raises the
same problems again as a backstop for each list, naming the field the ids come from. The step also fails when
both `addedOrChangedElements` and `unchangedWorkElements` are empty, and when a
repository may hold no product entry (the control repository, the architecture folder).

## The span and a missing repository

The order is fixed, and only the stacks of what the Stories build are reached:

1. The items are built (`story_builds`); an item whose entry carries the verified flag has
   `state` `built`. Then beads is read once and each item records, under `builtBy`, the Tasks of
   the Epic that owns its entry when that is another Epic (`buildowner.mark_built_by`), `[]`
   otherwise. The owner of an entry is, among every Task of every Epic that builds it (any status,
   closed included; `builds_entries`, else the built kinds of `matrix_elements`), the Task whose
   build started, else the earliest written, else the lowest id. An item with `builtBy` is never
   built again by this Epic: its spec states only this Epic's addition (`spec-authoring.md`), one
   Task builds that addition, and no Task cites it when the spec records under `usedAsBuilt` that
   the Epic adds nothing to it (`task-decomposition.md`). A started build of the same entry by a third Epic is
   a warning of the elements file, for the owner's ruling.
2. A stack that names no repository is given the repository name the naming command
   validates or converts (`repository_name`, run with list arguments, not through a shell): a
   stack is named after its repository, so its own name when `name check <stack name> --kind
   repository` passes (for example, for `stack:Acme-sms-service` it is `Acme-sms-service`), else
   the name `name convert <stack name> --from cdk-stack --to repository` gives a CDK stack name
   (for `stack:acme-sms-service` it is `Acme-sms-service`), written on the stack as its `repository`
   on the architecture side in one matrix change, so the stack and the created repository carry
   one name. A write keeps the approved flag (`matrixstore._flags_settled`), so naming the repository
   after promotion does not undo the Epic's approval.
3. The items are grouped by repository (`repository_stacks`), and `_ruling` looks each name up in
   the inventory. A repository exists only when its row shows it cloned, on GitHub and in the
   manifest (`present`, `PRESENT_WHERE`), its creation finished (`create_unfinished` false) and a
   commit (`last_commit`) (`repository_creation.existing_path`); only then is its path placed. A repository is a
   frontend repository when the type of its stacks is `web`.
4. Each name that does not exist becomes a missing repository (`_missing`), one an earlier
   `polyrepo create` left unfinished included, whatever records of it exist: its stacks must have
   one app.
5. `_create_missing` makes the creation attempt of each missing repository
   (`repository_creation.attempt_for`). The repository has one correction record, of the kind
   `repository`: its key is the repository, and its relevant inputs are its name and the app and
   repository of each stack that names it. `create` makes a whole attempt under the repository's
   creation lock (a file beside the matrix's lock, named for the repository):
   - It runs only when the record allows an attempt: the record is new, its inputs changed, or a
     supervisor start released it. An attempt that was interrupted goes on.
   - It reads the inventory for that name again. A repository that now exists by the same rule
     (another Epic created it meanwhile) is used.
   - Any other is created, since `polyrepo create` completes a repository an earlier run made in
     part. The naming command must accept its name, and the GitHub CLI must be signed in as an
     active member of the organisation. It runs `polyrepo create <name> --space <app>` once, with
     no retry and a timeout of `$ATW_REPO_CREATE_TIMEOUT` (3600 s); the `polyrepo` tool takes the
     template from the name. Success is judged from the JSON object it prints: it names the
     repository's absolute path, no `error` and no `create_unfinished`.
   - An environment that does not set up or synthesize (a shared package that is not published,
     for example), and a first commit the commit hook refuses, stop `polyrepo create` before its
     first commit with an `error`. The folder it leaves is its own unfinished output, which the
     next `polyrepo create` of the name replaces. A failed GitHub creation or push after the first
     commit leaves the scaffold commit, and the next `polyrepo create` of the name continues from
     the push and the manifest entry. A failed step after the push to GitHub (formatting, matrix,
     beads, GitNexus) that leaves the creation finished is kept in the creation record as a
     problem; one that leaves it unfinished (a product repository's branches wait for the matrix,
     beads and GitNexus steps) is a failed creation, and the next one finishes it.
   - A failed creation finishes the attempt as failed, is recorded as a `correction-failed`
     finding and in the creation record, and fails no step. The span goes on with the folder the
     creation left, so every other repository, and this one's specifications, Story and Tasks,
     continue. A setup, transient or pipeline failure finishes no attempt and fails the step.
   - The step fails as an item failure at stage `repo-creation` only when a missing repository
     has no folder, after every other one was attempted.

   Two other steps of the elaboration lane make the same attempt: `spec_authoring.context`, when
   the repository of its container is unfinished, and `correction.resolve`, for the record itself.
   The second does not touch the Epic or its journal. The build lane never creates a repository.
   While the repository's creation stopped part way (`create_unfinished`), or it is neither cloned
   nor on GitHub, `build:workspace` adds the Task to the record and holds it, with no worktree and
   no failure, until the record is done (`build_correction_wait.hold_for_repository`). A missing
   manifest entry alone holds no Task.
   `span-elements.json` is replaced only after the creation attempts, so a step that fails there
   leaves the items the next run compares with as they were.
6. When the created repository's name differs from the one recorded, the step records it on each
   stack (`put stack --repository`).
7. The locked local matrix writes in steps 2 and 6 are complete and visible to later readers.
8. Only then are the spec steps planned.

A stack arc42 names that has no repository, and in which no Story builds, is never touched.

## What the step writes and records

| File | Artifact | Content |
|---|---|---|
| `<work>/span-elements.json` | `elements` | the items of what the Stories build, each with its `builtBy`, and `warnings` naming started duplicate builds |
| `<work>/repo-scoping.json` | `span` | one placement per repository: its path, name, item ids and whether it is a frontend repository |
| `<work>/repo-creation.json` | `repository creation` | only when a repository had to be created: what was created and what failed |
| | `repositories` (value) | the repository paths of the span, in order |

## What the step plans

After itself, one container per repository, named for the repository, each with its first step
`spec_authoring.context`. That step is handed the repository's path, its slug, its Story key
(`S1`, `S2`, ...) and whether it is a frontend repository, and the artifacts of the span step and
the TRD step. `spec-authoring.md` describes the steps it plans.
