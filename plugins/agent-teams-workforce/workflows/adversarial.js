export const meta = {
  name: 'adversarial',
  description:
    'Shared-tail mini — Adversarial Validation. Attack lanes run concurrently against the designated test environment and with the test identities the caller names (testEnvironment, testIdentities): the caller\'s trimmedScope when given, otherwise lanes derived from the declared surfaces plus a data-exposure and dependency-CVE baseline conditioned on the changed files, otherwise every lane. An attacker that cannot run (no designated test environment or test identity it needs) says so in `blocked`, and the script returns those lanes as blockedLanes with ok false. Attackers report findings without severity; one adversarial-critique-adjudicator rules each confirmed finding real or not, its severity and whether it is constitutive or competitive, with a rationale (skipped when there are no findings), given the caller\'s priorRulings when supplied; a ruling that changes a prior ruling without a reversalCitation is replaced by the prior ruling. The script returns the count of open constitutive findings as `constitutiveOpen`; a finding the adjudicator did not rule on counts as open and constitutive. A lane or the adjudicator returning nothing reports dispatchFailed. When no lane applies the phase reports alreadySatisfied.',
  phases: [
    { title: 'Attack', detail: 'access-control + data-integrity and infra + exposure lanes (concurrent)' },
    { title: 'Adjudicate', detail: 'rule real, severity and constitutive vs competitive' },
  ],
}
// ===== SHARED BLOCK fable — BEGIN (canonical: scripts/shared-blocks/fable.js; filled from skills/pipeline-contracts/schemas/driver-surface.schema.json and agents/*.md; edit there, then: node scripts/shared-blocks.mjs --write) =====
// skills/pipeline-contracts/schemas/driver-surface.schema.json, inlined by shared-blocks.mjs. DRIVER_SURFACE maps
// each x-constant of $defs.DriverEnvironment to its environment variable name and each x-values entry of
// $defs.RateLimitInfo to its wire value, so no workflow names a driver environment variable or a rate-limit value itself.
const DRIVER_SURFACE_SCHEMA = {"$schema":"https://json-schema.org/draft/2020-12/schema","$id":"agent-teams-workforce/skills/pipeline-contracts/schemas/driver-surface.schema.json","title":"Driver module surface","description":"The one definition of the driver (ops/sdlc-automation in the control repository) surface the plugin orchestrator imports, the ATW_* environment the SDLC process hands every item process, the environment each agent session adds, and the Claude CLI rate-limit event the driver's quota readers take. scripts/generate_types.py renders scripts/driver_surface_types.py from this file; scripts/check_generated.py fails when that module is stale.","x-driver":{"dirParts":["ops","sdlc-automation"],"dirDoc":"Path parts of the driver directory under ATW_CONTROL_REPO.","modules":[{"module":"storydeploy","constant":"STORYDEPLOY_MODULE","protocol":"StoryDeploy","doc":"Driver storydeploy module surface consumed by the build's SSM check.","members":[{"name":"build_parameter_wait","kind":"method","params":[["tree","Path"],["repository","str"],["assembly","Path | None"],["commands","list[str]"]],"returns":"Mapping[str, object] | None","doc":"Name the SSM parameters a Task's build waits for, or None when it waits for none."}]}]},"$defs":{"DriverEnvironment":{"description":"The ATW_* environment the SDLC process sets for every item process, read through atw.env.","type":"object","x-python":{"typeddict":"DriverEnvironment"},"properties":{"ATW_CONTROL_REPO":{"type":"string","minLength":1,"description":"Absolute path of the control repository, where the beads database is.","x-constant":"CONTROL_REPO_ENV"},"ATW_PROJECT_ROOT":{"type":"string","minLength":1,"description":"Absolute path of the project root: the folder bead metadata records file paths relative to.","x-constant":"PROJECT_ROOT_ENV"},"ATW_ARCH_PATH":{"type":"string","minLength":1,"description":"The architecture root in the vault.","x-constant":"ARCH_PATH_ENV"},"ATW_DOCS_ROOT":{"type":"string","minLength":1,"description":"The vault root: the folder the PRD files and the architecture are under.","x-constant":"DOCS_ROOT_ENV"},"ATW_WORK_ROOT":{"type":"string","minLength":1,"description":"The folder of every Epic's work directory, one folder per Epic.","x-constant":"WORK_ROOT_ENV"},"ATW_STATE_DIR":{"type":"string","minLength":1,"description":"The folder of the plugin's file locks and the state the item process keeps between runs.","x-constant":"STATE_DIR_ENV"},"ATW_MATRIX":{"type":"string","minLength":1,"description":"The matrix data file, read and written only through atw-matrix.","x-constant":"MATRIX_ENV"},"ATW_LOG_DIR":{"type":"string","minLength":1,"description":"The run's log folder, where agent session streams go.","x-constant":"LOG_DIR_ENV"},"ATW_EXECUTION_START":{"type":"string","minLength":1,"description":"The run's Execution Start, an ISO 8601 time.","x-constant":"EXECUTION_START_ENV"},"ATW_LANE":{"type":"string","minLength":1,"description":"The lane the item process runs in: elaboration, build or deploy.","x-constant":"LANE_ENV"},"ATW_REPOS_ROOT":{"type":"string","minLength":1,"description":"The folder the fleet's repository checkouts are under.","x-constant":"REPOS_ROOT_ENV"},"ATW_AWS_PROFILE":{"type":"string","description":"The AWS profile every AWS and CDK command names; empty when the SDLC process has none, and the deploy lane does not start then.","x-constant":"AWS_PROFILE_ENV"},"ATW_DEPLOY_ENV":{"type":"string","minLength":1,"description":"The environment every CDK command of a deploy targets (synth, deploy, diff, destroy and any other), passed to the CDK app as `--context env=<name>`; the name is also the AWS profile every such command names as `--profile <name>`; the driver sets it from its own configuration and defaults it nowhere. Absent means the driver names no environment, and no CDK command runs.","x-constant":"DEPLOY_ENV_ENV"},"ATW_PR_COMMAND":{"type":"string","minLength":1,"description":"The executable that opens a pull request.","x-constant":"PR_COMMAND_ENV"},"ATW_NAMING_COMMAND":{"type":"string","minLength":1,"description":"The project's naming command, which builds, converts and checks every resource name.","x-constant":"NAMING_COMMAND_ENV"},"ATW_DOCS_INDEX_COMMAND":{"type":"string","minLength":1,"description":"The executable that re-indexes the project's graph index of its architecture documents, run with no arguments by the architecture's index step once per pass, after the documents are written; optional: absent means the project keeps no such index.","x-constant":"DOCS_INDEX_ENV"},"ATW_DESIGN_PACKAGES_DIR":{"type":"string","minLength":1,"description":"The owner's cds design packages directory; optional.","x-constant":"DESIGN_PACKAGES_ENV"},"ATW_ORCH_SESSIONS":{"type":"string","pattern":"^[1-9][0-9]*$","default":"4","description":"How many agent sessions one item process runs at once: a positive integer.","x-constant":"ORCH_SESSIONS_ENV","x-default-constant":"ORCH_SESSIONS_DEFAULT"},"ATW_BD_TIMEOUT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"180","description":"Time limit of one bd call. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"BD_TIMEOUT_ENV","x-default-constant":"BD_TIMEOUT_DEFAULT"},"ATW_SESSION_IDLE":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"1800","description":"Agent session idle limit in seconds: a session that writes no stream line for this long is ended with cause timeout. A positive finite float; a non-finite or non-positive value is a ValueError.","x-constant":"SESSION_IDLE_ENV","x-default-constant":"SESSION_IDLE_DEFAULT"},"ATW_SESSION_LIMIT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"7200","description":"Agent session hard limit in seconds for an agent whose definition states no x-sessionLimit: a session running this long is ended with cause timeout. A positive finite float; a non-finite or non-positive value is a ValueError.","x-constant":"SESSION_LIMIT_ENV","x-default-constant":"SESSION_LIMIT_DEFAULT"},"ATW_SUBAGENT_IDLE":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"300","description":"Subagent stall limit in seconds: while an Agent call of a session is open, a subagent transcript that has written nothing for this long ends the session with cause timeout. A positive finite float; a non-finite or non-positive value is a ValueError.","x-constant":"SUBAGENT_IDLE_ENV","x-default-constant":"SUBAGENT_IDLE_DEFAULT"},"ATW_HEARTBEAT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"60","description":"Seconds between the heartbeats a running agent session announces. A positive finite float; a non-finite or non-positive value is a ValueError.","x-constant":"HEARTBEAT_ENV","x-default-constant":"HEARTBEAT_DEFAULT"},"ATW_SUITE_TIMEOUT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"1800","description":"Configurable deadline in seconds for one repository suite command; positive and finite.","x-constant":"SUITE_TIMEOUT_ENV","x-default-constant":"SUITE_TIMEOUT_DEFAULT"},"ATW_GIT_TIMEOUT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"120","description":"Time limit of one git, gh or aws command. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"GIT_TIMEOUT_ENV","x-default-constant":"GIT_TIMEOUT_DEFAULT"},"ATW_GIT_COMMIT_TIMEOUT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"600","description":"Time limit of one git commit, whose hooks may run checks. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"GIT_COMMIT_TIMEOUT_ENV","x-default-constant":"GIT_COMMIT_TIMEOUT_DEFAULT"},"ATW_REPO_CREATE_TIMEOUT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"3600","description":"Time limit of creating one repository (polyrepo create's own environment setup alone may take 1800 s); the repository-creation lock waits twice as long. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"REPO_CREATE_TIMEOUT_ENV","x-default-constant":"REPO_CREATE_TIMEOUT_DEFAULT"},"ATW_ARCH_LOCK_WAIT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"120","description":"Longest wait for the matrix write lock and the architecture constraints guard. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"ARCH_LOCK_WAIT_ENV","x-default-constant":"ARCH_LOCK_WAIT_DEFAULT"},"ATW_GIT_LOCK_WAIT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"120","description":"Longest wait for the vault's git lock. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"GIT_LOCK_WAIT_ENV","x-default-constant":"GIT_LOCK_WAIT_DEFAULT"},"ATW_BUILT_VERSION_LOCK_WAIT":{"type":"string","pattern":"^[0-9]+(\\.[0-9]+)?$","default":"3600","description":"Longest wait for the built-version lock of one Story's architecture correction. A positive finite number of seconds; a non-finite or non-positive value is refused.","x-constant":"BUILT_VERSION_LOCK_WAIT_ENV","x-default-constant":"BUILT_VERSION_LOCK_WAIT_DEFAULT"},"ATW_MATRIX_ROLE":{"type":"string","minLength":1,"description":"The role atw-matrix writes with; the SDLC process sets the operator role.","x-constant":"MATRIX_ROLE_ENV"}},"required":["ATW_CONTROL_REPO"],"additionalProperties":{"type":"string"}},"SessionEnvironment":{"description":"What session_environment(scratch) sets on the item process environment for each agent session.","type":"object","x-python":{"typeddict":"SessionEnvironment"},"properties":{"PATH":{"type":"string","minLength":1,"description":"The controller runtime's bin directory first, de-duplicated.","x-constant":"PATH_ENV"},"TMPDIR":{"type":"string","minLength":1,"description":"The dispatch scratch directory.","x-constant":"TMPDIR_ENV","x-group":"SCRATCH_ENV_KEYS"},"TMP":{"type":"string","minLength":1,"description":"The dispatch scratch directory.","x-constant":"TMP_ENV","x-group":"SCRATCH_ENV_KEYS"},"TEMP":{"type":"string","minLength":1,"description":"The dispatch scratch directory.","x-constant":"TEMP_ENV","x-group":"SCRATCH_ENV_KEYS"},"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS":{"type":"string","const":"0","description":"Disables the Claude CLI print-mode background wait.","x-constant":"BACKGROUND_WAIT_KEY","x-const-mapping":"BACKGROUND_WAIT_ENV"}},"required":["PATH","TMPDIR","TMP","TEMP","CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"]},"DeniedTool":{"description":"A tool every headless build and deploy Workflow session the driver dispatches is denied. DENIED_TOOLS keeps this order.","type":"string","enum":["WebFetch","WebSearch","Artifact","SendMessage","EndConversation","CronCreate","CronDelete","CronList","mcp__claude_ai_Gmail__send_message","mcp__claude_ai_Gmail__reply","mcp__claude_ai_Gmail__forward","mcp__claude_ai_Gmail__create_draft","mcp__claude_ai_Google_Drive__share_file","mcp__claude_ai_Google_Drive__create_file","mcp__plugin_slack_slack__slack_send_message","mcp__plugin_slack_slack__slack_send_message_draft","mcp__plugin_slack_slack__slack_schedule_message"],"x-python":{"literal":"DeniedTool","tuple":"DENIED_TOOLS"}},"TerminateGrace":{"description":"Seconds a terminated child process is given before it is killed.","type":"number","const":10,"x-python":{"constant":"TERMINATE_GRACE","type":"float"}},"ExhaustedUtilization":{"description":"A usage window whose utilization is at or above this value is exhausted.","type":"number","const":1,"x-python":{"constant":"EXHAUSTED_UTILIZATION","type":"float"}},"RateLimitStatus":{"description":"RateLimitInfo.status. A rejected status is the account wall only while purchased usage credits do not serve the request (overageStatus not one of OVERAGE_SERVING_STATUSES and isUsingOverage not true); account_blocked decides.","type":"string","enum":["allowed","allowed_warning","rejected"],"x-python":{"literal":"RateLimitStatus","tuple":"RATE_LIMIT_STATUSES","constants":{"rejected":"REJECTED_STATUS"}}},"OverageServingStatus":{"description":"The overageStatus values with which purchased usage credits serve a request whose plan window is rejected.","type":"string","enum":["allowed","allowed_warning"],"x-python":{"literal":"OverageServingStatus","frozenset":"OVERAGE_SERVING_STATUSES"}},"UsageWindowName":{"description":"The account-wide usage windows. Any other window name is model-specific.","type":"string","enum":["five_hour","seven_day"],"x-python":{"literal":"UsageWindowName","frozenset":"ACCOUNT_WINDOWS"}},"UsageWindow":{"description":"One usage window of a RateLimitInfo.","type":"object","x-python":{"typeddict":"UsageWindow"},"properties":{"utilization":{"type":"number","description":"Exhausted when at or above EXHAUSTED_UTILIZATION."},"resetsAt":{"type":"number","description":"Reset time in epoch seconds."}},"required":["utilization"]},"RateLimitInfo":{"description":"The rate_limit_info of a rate_limit_event: the info argument of the quota readers.","type":"object","x-python":{"typeddict":"RateLimitInfo"},"properties":{"status":{"$ref":"#/$defs/RateLimitStatus"},"unifiedWindows":{"type":"object","additionalProperties":{"$ref":"#/$defs/UsageWindow"},"description":"Window name -> usage window."},"resetsAt":{"type":"number","description":"Top-level reset time in epoch seconds."},"rateLimitType":{"type":"string","description":"The value with meaning here is MODEL_OVERAGE_TYPE.","x-values":{"MODEL_OVERAGE_TYPE":"seven_day_overage_included"}},"overageDisabledReason":{"type":"string","description":"The value with meaning here is OUT_OF_CREDITS_REASON.","x-values":{"OUT_OF_CREDITS_REASON":"out_of_credits"}},"overageStatus":{"type":"string","description":"Status of the purchased usage credits; one of OVERAGE_SERVING_STATUSES means they serve the request."},"overageResetsAt":{"type":"number","description":"Reset time of the usage credits window in epoch seconds."},"isUsingOverage":{"type":"boolean","description":"Whether the request is billed to purchased usage credits; true means they serve it."},"errorCode":{"type":"string","description":"The value with meaning here is CREDITS_REQUIRED_ERROR: the account is blocked until credits are added.","x-values":{"CREDITS_REQUIRED_ERROR":"credits_required"}}},"required":["status"]},"RateLimitEvent":{"description":"One Claude CLI stream-json rate-limit event.","type":"object","x-python":{"typeddict":"RateLimitEvent"},"properties":{"type":{"type":"string","const":"rate_limit_event","x-value-constant":"RATE_LIMIT_EVENT_TYPE"},"rate_limit_info":{"$ref":"#/$defs/RateLimitInfo","x-key-constant":"RATE_LIMIT_INFO_KEY"}},"required":["type","rate_limit_info"]},"WallProbeCommand":{"description":"Path of the account-wall probe command, relative to the plugin root with '/' between its parts. The driver runs it with its own Python interpreter and the argument --stream <file> while a quota hold stands: the command runs one tool-less haiku prompt, saves what the prompt printed to that file, and prints one WallProbeResult as JSON.","type":"string","const":"orchestrator/wall_probe.py","x-python":{"constant":"WALL_PROBE_COMMAND","type":"str"}},"WallProbeTimeout":{"description":"Seconds the account-wall probe's prompt may take before the probe reports unavailable.","type":"number","const":120,"x-python":{"constant":"WALL_PROBE_TIMEOUT","type":"float"}},"WallProbeStatus":{"description":"WallProbeResult.status: allowed when the account served the prompt (its latest rate-limit event is allowed or allowed_warning, or it printed a successful result and no rate-limit event); rejected when its latest rate-limit event is rejected; unavailable when the probe cannot tell (the CLI could not run, ran out of time, or printed neither).","type":"string","enum":["allowed","rejected","unavailable"],"x-python":{"literal":"WallProbeStatus","tuple":"WALL_PROBE_STATUSES","constants":{"allowed":"WALL_PROBE_ALLOWED","rejected":"WALL_PROBE_REJECTED","unavailable":"WALL_PROBE_UNAVAILABLE"}}},"WallProbeResult":{"description":"The one JSON object the account-wall probe command prints.","type":"object","x-python":{"typeddict":"WallProbeResult"},"properties":{"status":{"$ref":"#/$defs/WallProbeStatus"},"rateLimitInfo":{"$ref":"#/$defs/RateLimitInfo","description":"The latest rate_limit_info the prompt printed; absent when it printed none."},"resetsAt":{"type":"number","description":"The top-level resetsAt of rateLimitInfo, in epoch seconds; absent when it states none."},"rateLimitType":{"type":"string","description":"The rateLimitType of rateLimitInfo; absent when it states none."},"detail":{"type":"string","description":"One plain sentence saying what the probe saw."}},"required":["status","detail"]}}}
const DRIVER_SURFACE = (() => {
  const defs = (DRIVER_SURFACE_SCHEMA && DRIVER_SURFACE_SCHEMA.$defs) || {}
  const env = defs.DriverEnvironment && defs.DriverEnvironment.properties
  const info = defs.RateLimitInfo && defs.RateLimitInfo.properties
  if (!env || !info) throw new Error('shared block fable: DRIVER_SURFACE_SCHEMA was not filled from skills/pipeline-contracts/schemas/driver-surface.schema.json (run node scripts/shared-blocks.mjs --write)')
  const named = {}
  for (const [key, spec] of Object.entries(env)) if (spec && typeof spec['x-constant'] === 'string') named[spec['x-constant']] = key
  for (const spec of Object.values(info)) if (spec && spec['x-values'] && typeof spec['x-values'] === 'object') Object.assign(named, spec['x-values'])
  return Object.freeze(named)
})()
const driverSurfaceRe = (value) => String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const FABLE_EXHAUSTED = new RegExp(`out of (?:usage )?credits|${driverSurfaceRe(DRIVER_SURFACE.MODEL_OVERAGE_TYPE)}|${driverSurfaceRe(DRIVER_SURFACE.OUT_OF_CREDITS_REASON)}|fable.{0,40}(?:limit|allowance)`, 'i')
// The model allowance: the driver names the agent types that run on the allowance-limited model
// (fableAgentTypes). When that model refused a call of an earlier dispatch, the driver passes
// fableFallback true and every such agent runs on the fallback model for this dispatch.
const fableInput = (typeof args === 'string' ? JSON.parse(args) : args) || {}
const fableTypes = new Set((Array.isArray(fableInput.fableAgentTypes) ? fableInput.fableAgentTypes : []).map((name) => String(name).replace(/^agent-teams-workforce:/, '')))
const fablePath = fableInput.fableInvocationPath || 'root'
const fableFallback = fableInput.fableFallback === true
let fableChildOrdinal = 0
// The last call the model allowance refused in this script: { agentType, label, message }, or null.
let fableRefusal = null
// The Workflow runtime compiles agent({schema}) with Ajv's default (draft-07) class in strict mode:
// it has no draft 2020-12 meta-schema, so `$schema` naming 2020-12 is refused, an unknown keyword
// such as an `x-` annotation is refused, and `prefixItems` is unknown. runtimeSchema returns the
// contract with `$schema` and every `x-` annotation removed and `prefixItems` written as draft-07
// `items` (with a sibling `items` as `additionalItems`), walking only subschema positions so a
// property named `$schema` or `x-...` is kept. `$ref` into `$defs` compiles as it is.
const SCHEMA_MAP_KEYWORDS = new Set(['properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas'])
const SCHEMA_LIST_KEYWORDS = new Set(['allOf', 'anyOf', 'oneOf', 'prefixItems'])
const SCHEMA_ONE_KEYWORDS = new Set(['items', 'additionalItems', 'additionalProperties', 'not', 'if', 'then', 'else', 'contains', 'propertyNames', 'unevaluatedProperties', 'unevaluatedItems'])
function runtimeSchema(schema) {
  if (!schema || typeof schema !== 'object' || Array.isArray(schema)) return schema
  const out = {}
  for (const [key, value] of Object.entries(schema)) {
    if (key === '$schema' || key.startsWith('x-')) continue
    if (SCHEMA_MAP_KEYWORDS.has(key) && value && typeof value === 'object' && !Array.isArray(value)) out[key] = Object.fromEntries(Object.entries(value).map(([name, sub]) => [name, runtimeSchema(sub)]))
    else if ((SCHEMA_LIST_KEYWORDS.has(key) || key === 'items') && Array.isArray(value)) out[key] = value.map(runtimeSchema)
    else if (SCHEMA_ONE_KEYWORDS.has(key)) out[key] = runtimeSchema(value)
    else out[key] = value
  }
  if (Array.isArray(out.prefixItems)) {
    if (out.items !== undefined) out.additionalItems = out.items
    out.items = out.prefixItems
    delete out.prefixItems
  }
  return out
}
// Claude Code loads an agent's definition and preloads the skills its front matter lists, so
// nothing here reads or passes on an agent's or a skill's text.
async function fableAgent(prompt, options) {
  const schema = options && options.schema
  const artifactSchema = schema && schema.type === 'object' && Array.isArray(schema.required) && schema.required.length === 1 && schema.required[0] === 'artifactPath' && schema.properties && schema.properties.artifactPath && schema.properties.artifactPath.type === 'string'
  const outputMode = ['artifact', 'inline', 'machine'].includes(options && options.outputMode) ? options.outputMode : artifactSchema ? 'artifact' : 'inline'
  const { outputMode: _mode, ...runtimeOptions } = options || {}
  options = runtimeOptions
  const agentType = (options && options.agentType) || null
  const isFable = fableTypes.has(String(agentType || '').replace(/^agent-teams-workforce:/, ''))
  const resolved = schema ? { ...options, schema: runtimeSchema(schema) } : options
  const call = isFable && fableFallback ? { ...resolved, model: 'opus' } : resolved
  try {
    return await agent(`OUTPUT_MODE: ${outputMode}\n\n${prompt}`, call)
  } catch (error) {
    const message = String((error && error.message) || error)
    if (!isFable || !FABLE_EXHAUSTED.test(message)) throw error
    fableRefusal = { agentType, label: (options && options.label) || null, message }
    log(`${fableRefusal.label || agentType}: the model allowance refused this call: ${message.slice(0, 300)}`)
    return null
  }
}
async function fableWorkflow(name, input) {
  const invocationPath = `${fablePath}/${fableChildOrdinal++}:${name}`
  return await workflow(name, {
    ...input,
    fableAgentTypes: fableInput.fableAgentTypes || [],
    fableInvocationPath: invocationPath,
    ...(fableInput.relayExecutionId ? { relayExecutionId: fableInput.relayExecutionId } : {}),
    ...(fableInput.relayRequestDir ? { relayRequestDir: fableInput.relayRequestDir } : {}),
    ...(fableInput.relayCaptureScript ? { relayCaptureScript: fableInput.relayCaptureScript } : {}),
    ...(fableFallback ? { fableFallback } : {}),
  })
}
// ===== SHARED BLOCK fable — END =====

// BEGIN bounded dispatch policy — identical in workflow consumers (no runtime imports).
let dispatchInterruption = null
function dispatchOutcome(result) {
  if (!dispatchInterruption) return result
  const out = result && typeof result === 'object' ? result : {}
  return { ...out, ok: false, dispatchFailed: true, paused: true, resumable: true,
    stage: dispatchInterruption.stage, reason: dispatchInterruption.message, headline: dispatchInterruption.message,
    ...(typeof out.passed === 'boolean' ? { passed: false } : {}),
    ...(out.ledger ? { ledger: { ...out.ledger, ok: false } } : {}), dispatchInterruption }
}
function dispatchPolicy(options) {
  const input = (typeof args === 'string' ? JSON.parse(args) : args) || {}
  const policy = (options && options.retryPolicy) || input.retryPolicy || {}
  return { maxAttempts: Number.isInteger(policy.maxAttempts) && policy.maxAttempts > 0 ? policy.maxAttempts : 3,
    maxWaitMs: Number.isFinite(policy.maxWaitMs) && policy.maxWaitMs >= 0 ? policy.maxWaitMs : 300000 }
}
function dispatchFailureCause(err) {
  const e = err && typeof err === 'object' ? err : {}
  const text = [e.message || err || '', e.type, e.code, e.error && e.error.type].join(' ')
  if (/structured ?output|schema|validation|does not match|required property|additionalproperties|unsatisfiable|invalid argument/i.test(text)) return 'deterministic'
  if (/insufficient_quota|quota|usage[ _-]?limit|spend[ _-]?limit|session[ _-]?limit|credit balance|out of credits|hit your limit|token limit|account.quota.exhausted/i.test(text)) return 'exhausted'
  const status = [e.status, e.statusCode, e.code, e.response && e.response.status]
    .map((value) => Number(value)).find((value) => Number.isFinite(value) && value >= 100 && value < 600)
  return [408, 425, 429, 500, 502, 503, 504, 529].includes(status) || /overload|rate[ _-]?limit|too many requests|capacity|throttl|timed? ?out|timeout|econnreset|econnrefused|etimedout|eai_again|socket hang up|network|temporarily unavailable|service unavailable|upstream connect|bad gateway/i.test(text) ? 'transient' : 'deterministic'
}
function dispatchRetry(err, name, attempt, waitedMs, policy, canWait) {
  const cause = dispatchFailureCause(err)
  if (cause === 'deterministic') return { retry: false, cause }
  const e = err && typeof err === 'object' ? err : {}
  const headers = e.headers || (e.response && e.response.headers) || {}
  const rawRetryAfter = e.retryAfter !== undefined ? e.retryAfter : headers['retry-after']
  const retryAfter = e.retryAfterMs !== undefined ? Number(e.retryAfterMs) : Number(rawRetryAfter) * 1000
  // An HTTP-date without a supplied clock cannot be safely shortened to our backoff.
  const unknownRetryDate = rawRetryAfter !== undefined && !Number.isFinite(retryAfter)
  let hash = 2166136261
  for (const ch of `${name}#${attempt}`) hash = Math.imul(hash ^ ch.charCodeAt(0), 16777619)
  const scheduled = Math.round(Math.min(300000, 5000 * Math.pow(3, attempt - 1)) * (0.5 + 0.5 * ((hash >>> 0) / 4294967296)))
  const wait = Math.max(scheduled, Number.isFinite(retryAfter) && retryAfter >= 0 ? retryAfter : 0)
  if (cause === 'transient' && !unknownRetryDate && canWait && attempt < policy.maxAttempts && waitedMs + wait <= policy.maxWaitMs) return { retry: true, cause, wait }
  const stage = cause === 'exhausted' ? 'account-quota-exhausted' : 'api-unavailable'
  return { retry: false, cause, interruption: { stage, message: `${stage}: ${name}: ${String(e.message || err || cause)}`, attempt,
    retryAfterMs: Number.isFinite(retryAfter) && retryAfter >= 0 ? retryAfter : null, retryAfter: rawRetryAfter || null } }
}
async function settleWorkflow(name, input) {
  if (dispatchInterruption) return dispatchOutcome({})
  const source = (typeof args === 'string' ? JSON.parse(args) : args) || {}
  try {
    const out = await fableWorkflow(name, { ...input, ...(source.retryPolicy && !(input && input.retryPolicy) ? { retryPolicy: source.retryPolicy } : {}) })
    if (out && out.paused && out.resumable && out.dispatchInterruption) dispatchInterruption = out.dispatchInterruption
    return out
  } catch (err) {
    const plan = dispatchRetry(err, name, 1, 0, dispatchPolicy(null), false)
    if (!plan.interruption) throw err
    dispatchInterruption = plan.interruption
    return dispatchOutcome({})
  }
}
// END bounded dispatch policy

const dispatchFailures = []
// Returns the recorded dispatch failures of the named phases, or all of them when none is named.
function dispatchDeaths(...phases) {
  const named = phases.filter(Boolean)
  if (!named.length) return dispatchFailures.slice()
  const set = new Set(named)
  return dispatchFailures.filter((f) => set.has(f.phase))
}
function failureCause(err) { return dispatchFailureCause(err) }
async function settleAgent(prompt, opts) {
  if (dispatchInterruption) return null
  const o = opts && typeof opts === 'object' ? opts : {}
  const call = { ...o }
  delete call.retryPolicy
  delete call.schemaName
  delete call.rethrow
  const name = o.label || o.agentType || 'agent'
  const policy = dispatchPolicy(o)
  const mine = []
  let waitedMs = 0
  for (let attempt = 1; ; attempt++) {
    if (dispatchInterruption) return null
    try {
      const out = await fableAgent(prompt, call)
      if (out) {
        for (const entry of mine) { const at = dispatchFailures.indexOf(entry); if (at >= 0) dispatchFailures.splice(at, 1) }
        return out
      }
      dispatchFailures.push({ agentType: o.agentType || null, label: o.label || null, phase: o.phase || null, outcome: 'skipped', cause: 'deterministic', attempt, message: null, note: name + ': returned nothing' })
      log(name + ': returned nothing')
      return null
    } catch (err) {
      const plan = dispatchRetry(err, name, attempt, waitedMs, policy, typeof setTimeout === 'function')
      const message = String((err && err.message) || err)
      const entry = { agentType: o.agentType || null, label: o.label || null, phase: o.phase || null, outcome: 'threw', cause: plan.cause, attempt, message: message.slice(0, 300), note: name + ': ' + message.slice(0, 160) }
      dispatchFailures.push(entry)
      mine.push(entry)
      if (!plan.retry) {
        if (plan.interruption) dispatchInterruption = plan.interruption
        log(name + ': stopped (' + plan.cause + ') — ' + message)
        if (o.rethrow && !plan.interruption) throw err
        return null
      }
      waitedMs += plan.wait
      log(name + ': transient failure; retry ' + (attempt + 1) + '/' + policy.maxAttempts + ' in ' + Math.round(plan.wait / 1000) + 's — ' + message.slice(0, 160))
      await new Promise((resolve) => setTimeout(resolve, plan.wait))
    }
  }
}

// args: { contract, green, trimmedScope?, feedback?, priorRulings?, testEnvironment?, testIdentities? }
const a = (typeof args === 'string' ? JSON.parse(args) : args) || {}
const c = a.contract || {}
const green = a.green || {}
const feedback = a.feedback ? `\nPrior gate feedback:\n${a.feedback}` : ''
const repo = String(c.repoPath || (c.bead && c.bead.repoPath) || '').trim() || '(repo path not provided)'
const named = (v) => (v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length) ? 'none named' : JSON.stringify(v))
const target = `Change under attack: ${c.bead ? `${c.bead.id} ${c.bead.title}` : 'feature'}. Changed files: ${(green.changedFiles || []).join(', ') || 'n/a'}. Repository: ${repo}
Designated test environment: ${named(a.testEnvironment)}
Test identities: ${named(a.testIdentities)}`
const priorRulings = Array.isArray(a.priorRulings) ? a.priorRulings.filter((r) => r && typeof r.findingId === 'string') : []

// Returns `<lane>#<normalized prefix>-<FNV-1a hash>` of a finding's reproduction.
function findingIdFor(lane, finding) {
  const norm = String((finding && finding.reproduction) || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
  if (!norm) return `${lane}#unspecified`
  let h = 2166136261
  for (let i = 0; i < norm.length; i++) h = Math.imul(h ^ norm.charCodeAt(i), 16777619)
  return `${lane}#${norm.slice(0, 40)}-${(h >>> 0).toString(16).padStart(8, '0')}`
}

const FINDINGS_SCHEMA = {
  type: 'object',
  additionalProperties: false,
  required: ['findings', 'coverage'],
  properties: {
    findings: {
      type: 'array',
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['title', 'reproduction'],
        properties: {
          title: { type: 'string' },
          reproduction: { type: 'string' },
        },
      },
    },
    coverage: {
      type: 'array',
      items: {
        type: 'object',
        additionalProperties: false,
        required: ['surface', 'outcome'],
        properties: {
          surface: { type: 'string' },
          outcome: { type: 'string', enum: ['finding', 'clean', 'inconclusive', 'not-run'] },
        },
      },
    },
    blocked: { type: 'string' },
    observations: { type: 'array', items: { type: 'string' } },
  },
}

const accessLane = [
  'injection-attack-tester',
  'auth-bypass-tester',
  'permission-escalation-tester',
  'race-condition-tester',
  'contract-violation-tester',
]
const infraLane = [
  'dependency-cve-auditor',
  'dos-resilience-tester',
  'data-exposure-scanner',
  'infrastructure-security-scanner',
]
const allAttackers = [...accessLane, ...infraLane]
const requested = Array.isArray(a.trimmedScope) ? allAttackers.filter((n) => a.trimmedScope.includes(n)) : []

const changedFiles = Array.isArray(green.changedFiles) && green.changedFiles.length ? green.changedFiles : null
const DEP_MANIFEST_RE = /(^|\/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|pyproject\.toml|requirements[^/]*\.txt|uv\.lock|poetry\.lock|Pipfile|Pipfile\.lock|go\.mod|go\.sum|Cargo\.toml|Cargo\.lock|Gemfile|Gemfile\.lock|pom\.xml|build\.gradle(\.kts)?)$/
const NON_SOURCE_DIR_RE = /(^|\/)(tests?|spec|__tests__|__mocks__|docs?|\.github|fixtures)\//i
const NON_SOURCE_EXT_RE = /\.(md|mdx|rst|txt|ya?ml|json|toml|ini|cfg|lock|snap|csv)$/i
const depsChanged = changedFiles === null || changedFiles.some((f) => DEP_MANIFEST_RE.test(f))
const sourceChanged = changedFiles === null || changedFiles.some((f) => !NON_SOURCE_DIR_RE.test(f) && !NON_SOURCE_EXT_RE.test(f))
const BASELINE_ATTACKERS = [sourceChanged ? 'data-exposure-scanner' : null, depsChanged ? 'dependency-cve-auditor' : null].filter(Boolean)
const SURFACE_ATTACKERS = {
  auth: ['auth-bypass-tester', 'permission-escalation-tester'],
  'api-contract': ['injection-attack-tester', 'contract-violation-tester'],
  'event-chain': ['race-condition-tester', 'contract-violation-tester'],
  'web-ui': ['injection-attack-tester'],
  performance: ['dos-resilience-tester'],
  'data-pipeline': ['race-condition-tester'],
}
const declaredSurfaces = Array.isArray(c.surfaces) ? c.surfaces : null

let attackers
let laneMode
if (requested.length) {
  const baselineLane = { 'dependency-cve-auditor': depsChanged, 'data-exposure-scanner': sourceChanged }
  attackers = requested.filter((n) => baselineLane[n] !== false)
  laneMode = 'trimmed-by-caller'
} else if (declaredSurfaces) {
  attackers = [...new Set([...BASELINE_ATTACKERS, ...declaredSurfaces.flatMap((s) => SURFACE_ATTACKERS[s] || [])])].filter((n) =>
    allAttackers.includes(n)
  )
  laneMode = 'derived-from-surfaces'
} else {
  attackers = allAttackers
  laneMode = 'all-lanes'
}
log(`Adversarial lanes (${laneMode}): ${attackers.join(', ') || 'none'}`)

const emptyResult = (extra) => ({
  findings: [],
  adjudication: { rulings: [], constitutiveOpen: 0 },
  constitutiveOpen: 0,
  attackers,
  laneMode,
  surfaces: declaredSurfaces,
  ...extra,
})

if (!attackers.length) {
  return dispatchOutcome(emptyResult({
    laneMode: 'no-applicable-lane',
    passed: true,
    alreadySatisfied: true,
    reason: 'no attackable surface is declared and the change touches neither source nor dependency manifests',
    ledger: { phase: 'adversarial', beadId: (c.bead && c.bead.id) || null, chosen: [], mode: 'no-applicable-lane', ok: true },
  }))
}

phase('Attack')
const results = await parallel(
  attackers.map((name) => () =>
    settleAgent(`${target}${feedback}`, {
      label: `attack:${name}`,
      phase: 'Attack',
      agentType: name,
      schema: FINDINGS_SCHEMA,
    })
  )
)
const ledger = { phase: 'adversarial', beadId: (c.bead && c.bead.id) || null, chosen: attackers, mode: laneMode }

const deadLanes = attackers.filter((_, i) => !results[i])
if (deadLanes.length) {
  const reason = `attack lane(s) returned nothing: ${deadLanes.join(', ')}`
  log(`Adversarial: ${reason}`)
  return dispatchOutcome({ dispatchFailed: true, dispatchFailures: dispatchDeaths('Attack'), reason, attackers, laneMode, surfaces: declaredSurfaces, ledger: { ...ledger, ok: false } })
}

const blockedLanes = attackers
  .map((name, i) => ({ lane: name, reason: String((results[i] && results[i].blocked) || '').trim() }))
  .filter((b) => b.reason)
if (blockedLanes.length) log(`Adversarial: lane(s) could not run: ${blockedLanes.map((b) => `${b.lane} (${b.reason})`).join('; ')}`)
const coverage = attackers.map((name, i) => ({ lane: name, coverage: (results[i] && results[i].coverage) || [], observations: (results[i] && results[i].observations) || [] }))

const findings = []
const seenIds = new Set()
results.forEach((r, i) => {
  for (const f of (r && r.findings) || []) {
    const findingId = findingIdFor(attackers[i], f)
    if (seenIds.has(findingId)) continue
    seenIds.add(findingId)
    findings.push({ ...f, lane: attackers[i], findingId })
  }
})

if (!findings.length) {
  log(`Adversarial: ${attackers.length - blockedLanes.length} lane(s) ran and confirmed no finding`)
  return dispatchOutcome(emptyResult({ coverage, blockedLanes, ledger: { ...ledger, ok: blockedLanes.length === 0 } }))
}

phase('Adjudicate')
const adjudication = await settleAgent(
  `Findings (${findings.length}):
${JSON.stringify(findings, null, 2)}

Prior rulings (${priorRulings.length}):
${priorRulings.length ? JSON.stringify(priorRulings, null, 2) : 'none'}`,
  {
    label: 'adversarial:adjudicate',
    phase: 'Adjudicate',
    agentType: 'adversarial-critique-adjudicator',
    schema: {
      type: 'object',
      additionalProperties: false,
      required: ['rulings'],
      properties: {
        rulings: {
          type: 'array',
          items: {
            type: 'object',
            additionalProperties: false,
            required: ['findingId', 'title', 'severity', 'classification', 'real', 'rationale'],
            properties: {
              findingId: { type: 'string', enum: findings.map((f) => f.findingId) },
              title: { type: 'string' },
              severity: { type: 'string', enum: ['critical', 'high', 'medium', 'low', 'info'] },
              classification: { type: 'string', enum: ['constitutive', 'competitive'] },
              real: { type: 'boolean' },
              rationale: { type: 'string' },
              reversalCitation: { type: 'string' },
            },
          },
        },
      },
    },
  }
)

if (!adjudication) {
  const reason = `the adversarial-critique-adjudicator returned nothing — ${findings.length} confirmed finding(s) were not adjudicated`
  log(`Adversarial: ${reason}`)
  return dispatchOutcome({ dispatchFailed: true, dispatchFailures: dispatchDeaths('Adjudicate'), reason, findings, attackers, laneMode, surfaces: declaredSurfaces, ledger: { ...ledger, ok: false } })
}

const byId = {}
for (const r of Array.isArray(adjudication.rulings) ? adjudication.rulings : []) {
  if (r && r.findingId && !byId[r.findingId]) byId[r.findingId] = r
}
// A ruling that changes a prior ruling's `real` or `classification` without a citation is not a reversal: the prior ruling stands.
const priorById = {}
for (const p of priorRulings) if (!priorById[p.findingId]) priorById[p.findingId] = p
for (const id of Object.keys(byId)) {
  const prior = priorById[id]
  const r = byId[id]
  if (!prior || (prior.real === r.real && prior.classification === r.classification)) continue
  if (String(r.reversalCitation || '').trim()) continue
  log(`Adversarial: uncited reversal of ${id} discarded; the prior ruling stands`)
  byId[id] = { ...prior, reinstated: true }
}
// A finding the adjudicator did not rule on stays open and blocks: attackers carry no severity to fall back on.
for (const f of findings) {
  if (byId[f.findingId]) continue
  byId[f.findingId] = { findingId: f.findingId, title: f.title, severity: null, classification: 'constitutive', real: true, rationale: 'not adjudicated', unadjudicated: true }
}
const rulings = Object.keys(byId).map((k) => byId[k])
const constitutiveOpen = rulings.filter((r) => r.real === true && r.classification === 'constitutive').length

return dispatchOutcome({
  findings,
  adjudication: { rulings, constitutiveOpen },
  constitutiveOpen,
  coverage,
  blockedLanes,
  attackers,
  laneMode,
  surfaces: declaredSurfaces,
  ledger: { ...ledger, ok: constitutiveOpen === 0 && blockedLanes.length === 0 },
})
