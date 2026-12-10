---
name: acceptance-criteria
description: How to write acceptance criteria and Definition of Done statements a test can be derived from without interpretation, and how to judge them - one observable outcome per criterion, every item proved by a straightforward automated test or check the build runs, with checks that need a person's judgment, a real-world condition or special infrastructure left out, concrete inputs and values, Given/When/Then or a boolean assertion, the boundary and failure cases each requirement needs, criteria of one requirement that cannot contradict each other, measurable non-functional criteria, Definition of Done as true-or-false statements about the finished work, and the falsifiability test a reviewer applies. Use when writing, revising or reviewing acceptance criteria or a Definition of Done, in a PRD or in a specification's criteria document.
user-invocable: false
---

# Testable acceptance criteria

An acceptance criterion is testable when a test author can build one passing case and one failing
case from its text alone, without asking what was meant. Everything below serves that test. Where
the criteria sit in a document, and what that document's contract adds (a PRD's P0 rule and its
WHAT-not-HOW boundary in the `prd-writer` skill; a criteria document's sources and schema in the
brief and the artifact-handoff contract), is the document's own rule. The structure a
specification's criteria document is checked against is stated once, below, under "A criteria
document's structure".

## One criterion

1. **One observable outcome.** A criterion states one result a test can observe: a response, a
   stored value, a message shown, an event published, a state reached. Two outcomes joined by
   "and" are two criteria unless they cannot occur apart.
2. **A precondition, a trigger, an outcome.** Write `Given <state> When <action> Then <outcome>`,
   or a boolean assertion ("A request without a session token receives 401") when the trigger is
   obvious. The `Given` names the state the outcome depends on; a criterion with no state assumes
   none.
3. **Concrete values.** Name the input, the limit and the expected result as values or as a value
   the referenced source defines ("more than the 20 items the page size defines", not "too many
   items"). A number the sources do not give is not invented: the criterion cites where the value
   comes from. In a PRD the missing value is reported; in a specification's criteria document,
   where no source gives one, the criterion leaves the number out and records no gap.
4. **No judgement words.** "Fast", "user-friendly", "appropriate", "correctly", "gracefully",
   "as expected", "etc." and "should" make a criterion untestable. Replace each with the
   observable fact it stands for, or report the requirement as ambiguous.
5. **Observable from outside.** The outcome is something the system under test exposes at the
   boundary the criterion is written for; a PRD criterion names user-observable behaviour, a
   specification criterion may name the API response, the stored item or the published event the
   specification defines. Never an internal step ("the handler calls the validator").
6. **Traceable.** Each criterion names the requirement or specification section it proves. A
   criterion that proves no stated requirement adds scope and is removed.

## The set for one requirement

- **The success case, every boundary, every failure.** For each requirement: the main success
  case; each boundary the sources define (the limit, one under, one over; empty; the first and
  last allowed value); each rejection or failure the sources define (invalid input, missing
  permission, missing or duplicate resource, downstream failure the requirement names), with the
  outcome the user or caller observes. A failure the sources do not define is reported, not
  invented.
- **Mutually consistent.** No two criteria of one requirement may both apply to the same input
  and demand opposite outcomes. The usual cause is a success criterion whose `Given` names only
  some of the conditions its sibling criteria treat as decisive, so a rejected input also
  satisfies the success case. **Every success criterion's `Given` restates every condition a
  sibling criterion treats as grounds for rejection.** One such pair halted a pipeline for a day:
  one criterion rejected an out-of-range value, and another said "Given a settings write
  containing no unknown fields … then the write succeeds"; a write with a known field holding an
  out-of-range value satisfied both. The repair closed the second `Given`: "… no unknown fields
  **and no field value outside its defined type or range** …". Close an under-specified `Given`;
  never reword it into vagueness or delete the criterion that exposed the conflict.
- **Independent.** Each criterion is checkable on its own, in any order, without the state another
  criterion's test leaves behind.
- **Non-functional criteria are measured.** A performance, availability, capacity or security
  criterion names the metric, the threshold, the load or condition it holds under and how it is
  measured ("p95 latency under 300 ms at 50 requests per second, measured at the API Gateway
  stage"). Without them it is a quality intent, not a criterion.
- **Assigned when a unit test cannot check it.** A criterion only an integration, end-to-end,
  load, deployed smoke or synthesis assertion test can check names that test; it is not dropped
  for being hard to unit test, and it is never assigned to a person ("Only what an easy automated
  check proves", below).

## Only what an easy automated check proves

**A build Task's criteria document holds only items that a straightforward, standard automated
test or check the build runs proves true or false.** No acceptance criterion and no Definition of
Done statement may require a person to perform, observe, review, approve, sign off or record
anything. The pipeline asks the owner for nothing, so an item that needs a person makes its Task's
build fail or leaves it carrying a finding nobody can close.

The tests and checks that prove an item are:

- a unit, contract, integration or end-to-end test assertion;
- a CDK synthesis assertion test on the template;
- a smoke test against the deployed stack: a single request and its observable answer, with no
  generated load and no induced failure;
- an assertion that a text equals its catalogue entry or the template the sources define;
- the `cds` design-system audit of the changed UI with zero violations;
- an axe-core scan with zero violations, where the requirement itself is "no WCAG 2.2 A or AA
  violations the scanner finds";
- a scripted cost estimate at the stated usage compared with a stated ceiling.

An item names the one that proves it when a unit test cannot.

**Worded as a person's task, proved by an easy check.** Some items are worded as something a
person does, but an easy automated check proves exactly the same fact. Rewrite each as that check:

| What the item asked a person to do | The item the build verifies instead |
|---|---|
| Inspect the synthesised stack for a resource, property or policy | A CDK synthesis assertion test on the template (the resource, the property, the policy statement, or the absence of a resource) |
| Inspect or try the deployed stack | A smoke or integration test against the deployed stack that asserts the observable result |
| Operate a screen by keyboard | An end-to-end test that drives the keys and asserts focus and the outcome |
| Check that a message is the defined text | An assertion that the text equals the catalogue entry or template the sources define, or a check of a mechanical rule the sources state (for example, no status code in the text) |
| Compare cost at the stated usage with a ceiling | A scripted cost estimate at the stated usage whose total is at or below the stated ceiling |

**Left out of the build criteria.** A check that needs a person's judgment or a real-world
condition is not build work, and neither is a check that could only be automated with special
infrastructure, emulation or an elaborate harness. Write no item for it: it is left out of the
criteria document. Do not replace it with an automated stand-in that proves something weaker, and
do not record it as a blocker or a finding. Such checks include:

- sign-off, approval, or recording a result, an outcome or a review;
- review of tone or copy that is a matter of judgment;
- design review beyond the `cds` audit;
- the experience of using a real screen reader (VoiceOver, TalkBack, NVDA);
- real devices and platform authenticators;
- outcomes measured after release;
- cost review beyond a scripted estimate.

Wording that mentions a person only as a product feature ("a manual edit", "written by hand", a
human-in-the-loop confirmation the product offers) is a requirement like any other and is
unaffected.

**Load and induced failures are asserted as configuration.** A behaviour a deployed test could
only show by generating load or inducing a failure is no criterion as worded. Write in its place
the criterion that asserts the configuration (throttle, alarm threshold and evaluation periods,
maxReceiveCount, integration timeout) with a CDK synthesis assertion on the template. The check
refuses the load or failure wording (rule 6 of "A criteria document's structure"):

- Throttling or rate limits that need generated load: assert the stage, method or usage plan
  throttle.
- An alarm reaching ALARM after real breaches: assert the alarm's metric, threshold and
  evaluation periods.
- Redelivery or a dead-letter queue (DLQ) after N receives: assert the queue's redrive policy and
  its maxReceiveCount.
- Integration timeouts that need a slow backend: assert the integration's timeout.

## A criteria document's structure

A specification's criteria document (`spec-<slug>.criteria.md`) is checked by
`spec_authoring.criteria_document` before Tasks cite it, against exactly these rules:

1. **Each item is a list item that opens with its id.** An acceptance criterion opens with
   `AC-<n>`, a Definition of Done statement with `DOD-<n>` (`- AC-3: Given …`). The document
   holds at least one of each.
2. **An item runs to the next item or heading.** Every line after the id line, up to the next list
   item that opens with an `AC-` or `DOD-` id or the next heading, belongs to the item, so a
   statement may wrap over as many lines as it needs.
3. **Every id once, every id followed by its statement.**
4. **A criterion that opens with `Given` states its `When` and `Then`.** The keywords are matched
   as words anywhere in the whole item, wrapped lines included, in any letter case. A criterion
   that does not open with `Given` (a boolean assertion) needs neither.
5. **No item names a person's part in verifying it.** Wording such as "(human)", "human test",
   "human review", "manual test", "VoiceOver", "TalkBack", "sign-off" or "by a person" fails the
   item; its correction is set out under "Only what an easy automated check proves" above. The
   list is narrow, so product wording ("a manual edit", "written by hand") passes; a reviewer
   judges the rest.
6. **No item needs generated load or an induced failure.** Wording such as "exceeds 100 requests
   per second", "after 5 receives" or "the alarm fires" (or "goes to ALARM") fails the item; its
   correction is the configuration check "Load and induced failures are asserted as
   configuration" states above.

Each problem the check reports names the lines of the item, its id and what it lacks.

## Definition of Done

A Definition of Done statement is a true-or-false statement about the finished work ("Every route
in the API specification returns the error body the error contract defines"), never a checklist
step ("Write the error handling") and never a process activity ("Code reviewed"). Each one is
independently verifiable by a test or check the build runs, and traces to the requirement or
design decision it comes from. A statement that a result, review or test outcome "is recorded",
or that an item "is assigned to" a kind of testing, is a process activity: state instead the fact
about the finished work that the test proves.

## Reviewing criteria

Apply the falsifiability test to each criterion on its own: could a test author build a failing
and a passing case from this text alone? A criterion fails, with the reason, when it is
untestable (no observable outcome, a judgement word, a value nobody defines), person-verified
(a person must perform, observe, review, approve, sign off or record anything to show it true,
or the item is a stand-in of the kind "Left out of the build criteria" rules out; correct it as
"Only what an easy automated check proves" says), incomplete (a boundary or failure case the
sources define has no criterion; a check the "Left out of the build criteria" list names is not a
missing case) or ambiguous (two incompatible readings, or a conflict with a sibling criterion). A set passes only when every criterion was
judged individually. Wording that does not affect testability is not a finding.
