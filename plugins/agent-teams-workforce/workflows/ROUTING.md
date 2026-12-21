# Pipeline routing

The control repository's SDLC process routes by bead type: each lane's candidate query names the
types it takes (blueprint `design/pipelines-driver.md`, section 2). A Task must have its Story and
Epic ancestry and repository context before the build. Infrastructure Tasks use the same Python
build and add concrete infrastructure intent. Bugs are reporting records and are not directly
implemented by a separate bug pipeline.

The owner starts `sdlc.py`; its lanes start the Python composites through `orchestrator/run.py`.
Epic elaboration is `prd-to-spec`; Task build is `task-to-deploy`; a Story's deploy is
`story-deploy` (`orchestrator/flows/story_deploy/`), which runs the Python `deploy-mechanism`,
`story-deploy-fix` and `built-version` leaves as its own steps.

Routing, subprocess execution, artifact acceptance, exit-code handling and arithmetic require
no model session. Real specialist reasoning remains agent work. The composite vocabulary and
phase names live in `skills/pipeline-contracts/schemas/composites.json`; step keys, ordering and
artifacts live in its `pipeline-steps.json`.

The supported owner commands `dependency-assessment` and `wsjf-scoring` use `bin/atw-portfolio`.
They are separate from the SDLC process's lanes. The independent adversarial and gate judgment
workflows are not called by the Python build/deploy pipelines.
