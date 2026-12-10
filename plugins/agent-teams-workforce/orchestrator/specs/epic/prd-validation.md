# `prd-validation` and the Epic pipeline

Failure handling: bounded transient retries and quota pauses remain. No check stops an item: after its bounded correction attempts the item continues and the problem is recorded as a finding (`core/findings.py`); only a Task's failing tests fail it. An item failure is recorded, and the driver backs the item off and dispatches it again, resuming at the failed step with every earlier output kept; other eligible items continue. Setup, code, schema, and runtime type defects preserve the original diagnostic and cost only their item; the plugin never requests the run-wide stop (`ATW_STOP_FILE`), and the driver stops a lane only for a known lane-wide cause (the flow fails to load, a handback states `LANE_WIDE_CAUSE`, `bd` cannot be executed, git or GitHub authentication fails, a required tool is missing). Named within-step corrective passes remain bounded content work; failed runs do not dispatch repair or diagnosis agents.

## What it is

`workflows/prd-validation.js` is a leaf workflow in which one read-only specialist per lens
inspects a PRD, in parallel: `requirement-classifier` (requirement class), `ambiguity-detector`,
`completeness-checker`, `requirements-conflict-detector`, `constraint-extractor`,
`domain-boundary-validator` and `requirements-clarifier`, with `brd-traceability-auditor` for an
informational BRD traceability mapping when `args.brdPath` names a BRD file. Each specialist's
method is in its own definition. The PRD (`args.prd.path`), the BRD and the boundary notes
(`args.contextPath`) are handed by path, and each specialist writes its result to its `$defs`
entry of `skills/artifact-handoff/schemas/prd-validation-analysis.schema.json`. The script merges
the results into one analysis file, fails the PRD only on a blocker finding, and treats a
technical requirement as a major finding. It runs on its own, when a person dispatches it.

## The Epic pipeline does not run it

No step of an Epic's journal runs `prd-validation` or starts its lens specialists.
`prd-validation-lead` is manual-only by its own definition, and nothing starts it. The driver
names the workflow in no module.

Elaboration assumes the PRD is validated. The PRD gate the Epic pipeline relies on is the Epic's
elaboration state: the driver selects an Epic only when that state is ready, or in progress with
no live run owning it (`<driver>/elabstate.py` `candidacy`; see
`<orch>/specs/epic/driver-contract.md` §2). `prd-to-spec` makes no PRD check of its own beyond
reading the file (CONTEXT 7.17).

It therefore has no inputs, outputs, steps, checks or failure causes in the Epic pipeline.

## Requirements that apply

CONTEXT 7.17: validating an Epic and its PRD is not part of elaboration. CONTEXT 7.18: the only
entry into the pipeline is `keeper.py`.

## Open items

See QUESTIONS.md
