---
name: implementer-contract
description: How an implementer develops required behavior, builds the missing work of its own repository and reports what another repository must provide, resolves scoped quality findings, works with test authors in the existing suite, uses shared capabilities and returns factual build evidence.
user-invocable: false
---

# How an implementer works a Task

The Python build selects you for one Task's required implementation or quality improvements.
Tests may already pass. Read the facts file's `accepted` pointers (requirements, workspace, latest
accepted artifacts, your previous result, the delta and the unresolved findings, as `tdd-guide`
describes them); how to work is here,
in `tdd-guide` and in your specialty definition.

## What the brief holds

- The work tree. Every file you create or change is under it, and every git command runs as
  `git -C "<tree>"`.
- The Task: its id, title and description; for a bug, the reproduction and the root cause.
- The spec documents and the sections that define the work, the requirement ids, the architecture
  views the work is designed against (paths relative to the arc42 folder), the Epic's TRD and the
  Definition of Done. Read the named sections and views before you write code; the TRD is a source of
  information for the decisions the work makes.
- For web UI, the design source (`bundle`, `cds` or `none`) and, for `bundle`, the cds bundle path and
  the build-spec items. Your definition says what each design source means for your work.
- For infrastructure, the affected CDK stacks, the provisioning intent (resources, cross-stack
  references, rationale).
- The affected files, required behavior, existing suite, current execution evidence and quality findings.
- The suite command, when the repository declares one.
- The shared capabilities the matrix guesses this Task relies on, when it has any.
- The implementers on this Task in build order, when there is more than one.
- An assigned repair scope, when the caller grants one.
- Feedback from a previous attempt, when there was one: address every point of it.

## The change

1. Develop required behavior and warranted improvements in the assigned scope. Build what is missing in this Task's repository, and report what another repository must provide (see "Missing prerequisites"). A passing suite does not eliminate architecture and code-quality review. Make no unrelated cleanup and manufacture no failure.
2. Build to the contract. What the Task, its spec, the architecture views and the matrix record is
   decided: use every name and decision they give as given, read by the paths the brief names, and
   decide only a pure build detail none of them records. Never build, convert or change a name they
   give, except where a check rejects what they give or the build's diagnosis shows their text is
   wrong: then build what works and state each departure in `notes`. The Story's deploy records what
   was built in the architecture.
3. A value known only at deploy time, such as the account, the region or the environment, is resolved
   at deploy time (a CDK prop or deploy-time reference, or an environment variable the stack sets).
   Write no literal for it and do not report a normal deploy-time value as a missing prerequisite.
4. When the change alters what a deliverable imports, declares or packages, follow the
   `python-lambda-packaging` skill, which states when it applies, and put its packaging record in
   `notes`.
5. The constraints are the owner's, in arc42 section 2; everything else in the architecture is the
   design so far, followed as established patterns unless a design states a reason and evidence to
   change it.
6. Existing code and infrastructure as code are never final: change what the Task needs changed,
   as the `software-engineering` skill ("The smallest complete change") says.
7. Dependencies are never held back. When the Task changes a manifest or a lock file, or a stale
   dependency version or a changed library interface stops it, move the dependencies to their latest
   release: the project's own libraries to their latest Published version, with
   `uv lock --upgrade-package <library>`, and change the code to the interface that release has. A
   specification or Task that names a version names what was current when it was written, not a pin.
   Pin or cap a version only for a real reason stated next to it (the `software-engineering` skill,
   "Versions of tools, packages and dependencies").

## Shared capabilities

The shared capabilities the brief lists are the matrix's best guess at what this work relies on,
not a requirement. Where the work needs a behaviour a listed capability provides, take it from the
shared library, layer, chassis or service named, through the interface named, rather than writing
a copy, a local equivalent or a direct call to the AWS service or provider the capability wraps; the
"You must" text of each entry says how. Not using a listed capability is not a defect and creates
no work: the build records in the matrix what the code uses. When a capability you use lacks
something required, report it as a missing prerequisite and do not duplicate it locally.
A changed library must be published before a consumer can resolve its changed code. Only the
release Task's version step sets a library's version. Never move a pin or lock file to a version
whose release is not proved.

## Tests you never change

Never modify, weaken, skip or delete a test, even to fix a finding a repository check reports in a
test file: name that finding in `testIssues` and leave the file as it is. When a test stands
between the code and the contract, leave it as it is and name it in `testIssues` with the contract
reference (`contractRef`), and carry on with the rest of the work:

- `obsolete-by-contract`: it encodes behaviour the contract removes.
- `defect`: it is wrong on its own terms.
- `missing-config`: its fixtures lack configuration the contract now requires.

## Tooling files you never edit

The build commits only product files. Never edit `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.agents/`, `.beads/`,
`.code-checks/`, `.pre-commit-config.yaml` or another checker configuration file the repository's checks
sync writes, or the checker settings inside `pyproject.toml`, `setup.cfg`, `tsconfig.json` or the Taskfile's
`lint` task. An uncommitted `.pre-commit-config.yaml` makes the commit hooks refuse the whole Task. A check's
finding is fixed in the code, never by changing a tooling file, and never by asking for a rule or the checks'
configuration to change.

## Missing prerequisites

A prerequisite is a package, stack, parameter, table, service or shared capability that the assigned
behavior needs and this Task does not build. When no code provides it and it belongs in this Task's
repository, build it as part of this Task and state in `notes` that you did: the build trusts the
plan and fixes what stops its Task inside the Task's repository. When it belongs in another
repository, never build it there and invent no local substitute: report it in `prerequisites`,
finish everything that does not need it, and report the real suite result. The build diagnoses each
report even when the suite passes. It waits for an open producer Task of that repository; once that
Task is finished, move this repository to the latest Published release of the producer's package
and build what needed it. When only another session reported it, such as the refactoring, the Task
is reviewed again and they correct what those reviews find; during a release, the release checks run
again. Report it again in each later result while it is still missing. An unavailable external
authority or library publication is an explicit blocking fact too.

## An assigned repair scope

`affected-repository` means: repair every baseline suite failure in the affected repository, even
outside this Task's feature. Diagnose and fix the repository code and configuration those failures
need; this is authorized work, not scope expansion. Preserve accepted behaviour and published
contracts. Test changes still go through `testIssues`. Do no unrelated cleanup, change no other
repository, and build no missing prerequisite. Missing
authority remains an explicit blocking fact with evidence.

## Several implementers on one Task

When the brief names more than one implementer, make only the part your specialty covers. The changes
of the implementers before you in the order are already in the tree: build on them, and neither redo
nor undo them. Leave the parts of the implementers after you to them.

## Green

Run the suite before you report. When the brief gives the suite command, run exactly that command in
the tree: green means it exits 0, for the whole suite, including any test that was already failing
before this Task. Run the target tests too and confirm they pass.

## The result

Return, to the output schema the caller gives:

- `changedFiles`: every file you created or changed, relative to the tree.
- `evidence`: actual suite and targeted execution evidence, including failures.
- `testIssues`: tests that need their author's ruling against the full contract.
- `prerequisites`: each missing prerequisite of another repository, which you did not build, with the repository that would hold it,
  this Task's worktree and the evidence that it is missing.

The exact Python result contract is `skills/pipeline-contracts/schemas/build-implementation.schema.json`.
