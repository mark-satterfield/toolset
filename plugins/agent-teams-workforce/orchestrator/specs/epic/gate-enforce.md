# `gate-enforce` and the Epic pipeline

Failure handling: bounded transient retries and quota pauses remain. No check stops an item: after its bounded correction attempts the item continues and the problem is recorded as a finding (`core/findings.py`); only a Task's failing tests fail it. An item failure is recorded, and the driver backs the item off and dispatches it again, resuming at the failed step with every earlier output kept; other eligible items continue. Setup, code, schema, and runtime type defects preserve the original diagnostic and cost only their item; the plugin never requests the run-wide stop (`ATW_STOP_FILE`), and the driver stops a lane only for a known lane-wide cause (the flow fails to load, a handback states `LANE_WIDE_CAUSE`, `bd` cannot be executed, git or GitHub authentication fails, a required tool is missing). Named within-step corrective passes remain bounded content work; failed runs do not dispatch repair or diagnosis agents.

## What it is

`workflows/gate-enforce.js` is a reusable phase gate for workflow scripts. It evaluates the
caller's deterministic checks against the artifact first and loops on a failed one with no model
turn; competitive criteria are recorded as flags; only constitutive criteria go to an independent
`phase-gate-enforcer`, which returns pass, loop or escalate. A gate with no constitutive criterion
passes on its checks alone. With `mode: 'exhaustion'` it asks the `exhausted-gate-ruler` to rule
proceed or one directed revision on a gate whose loops are spent.

## The Epic pipeline does not run it

No step of an Epic's journal runs `gate-enforce`, and no Epic step starts `phase-gate-enforcer`,
`exhausted-gate-ruler`, `advantage-evaluator` or `constitutional-agent`. The driver names it in no module, and it is not a
composite the driver dispatches.

Review and approval inside elaboration are steps of the Epic's journal: the solutions architect's
own review and approval, checked by the architecture check step, `architecture-team-lead` and
`architecture-decider` for what the architect could not settle
(`<orch>/specs/epic/architecture.md`), and the spec review with `review-dispute-decider`
(`<orch>/specs/epic/spec-authoring.md`).

It therefore has no inputs, outputs, steps, checks or failure causes in the Epic pipeline.

## Open items

See QUESTIONS.md
