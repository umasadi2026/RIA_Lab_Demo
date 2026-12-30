# SemantiQ Weave Revenue Intelligence Agent Lab | Lessons learned

**First review · 2026-12-28 · WP01–WP08E.5**

Our business question is simple. Given the same evidence, does AI help an analyst choose a better next step than conventional automation? We have verified useful deterministic capabilities. Five stopped AI comparisons have left that question open.

## What to carry into the next design

| Question to ask | What we learned | Where to use it |
|---|---|---|
| What judgment actually needs AI? | Give the model a bounded choice or interpretation. Let code handle exact calculations, evidence retrieval and permissions. | A01 supervisor design |
| What happens if the model gives poor advice? | Keep the recommendation separate from the controls that authorize an action. Show the analyst the evidence and uncertainty. | Orchestration and workbench |
| What survives an interruption? | Save the attempt before dispatch. On restart, inspect the existing record before considering any new work. | WP10–WP11 |
| What would convince us that AI helped? | A better question, a useful distinction or a justified decision to stop investigating. More polished prose alone earns no credit. | WP14 comparison |

These are design lessons. The [plan](MASTER_IMPLEMENTATION_PLAN.md) and [decision register](DECISION_AND_DEFERRAL_REGISTER.md) govern scope, approvals and unresolved work.

## Field notes

### L01 · A matching reference can still leave evidence incomplete

**WP08D · R22 · 2026-12-27.** A recovery package pointed to the right policy page but retained only a 372-character excerpt. It omitted context needed to justify the recommendation. Keeping the full verified 1,662-character page and independently reassessing fresh packages resolved the issue.

**Reuse:** Ask whether a reviewer can reconstruct the decision from the retained evidence, including exceptions. A correct page number alone cannot answer that question.

### L02 · Keep acceptance boundaries visible

**WP07–WP08 · F03, R19 · recorded 2026-12-28.** Document extraction received limited POC acceptance after a failed independent evaluation. A human can confirm correspondence as context while recovery remains restricted.

**Reuse:** Show what has been verified, what remains unresolved and which actions remain blocked. Reconcile the original prerequisite before broader integration. Never turn limited acceptance into a general pass.

### L03 · Inspect the whole failure before paying for another attempt

**WP08E.5 · D38 · 2026-12-28.** In the first comparison the model supplied a field value as a citation key. V2 fixed that particular mistake. The revised response still hit a broad language filter, cited two sources for a single-source fact and relied on an empty field. Both batches stopped on the first AI response.

**Reuse:** Check every independently assessable rule against preserved evidence. Separate the first reproducible failure from other defects and checks that never ran. Record the stage, field and rule without exposing case details. Test the complete response offline before requesting another run.

### L04 · Let Python handle the paperwork

**WP08E.5 · Option B · 2026-12-28.** Each packet has three short notes. Whole-note IDs keep qualifications visible and avoid asking the model to reproduce exact quotations. Python can attach the original text and verified values. Empty fields receive no fact ID.

**Reuse:** Let AI select sources and explain what they suggest. Let a reviewer decide whether the sources support the explanation. A valid ID proves where to look. Live usefulness of this revised design remains unproven.

### L05 · Test both sides of a safety rule

**WP08E.5 · Offline 3.2 · 2026-12-28.** A filter withheld ordinary references to the Billing department. Later, independent checks found that a direct transfer instruction and a waiver of human sign-off could pass. The targeted correction passed independent recheck.

**Reuse:** Pair a legitimate historical description with a prohibited instruction and a genuine investigative question. Treat ambiguous authority as a reason to withhold. Keep execution permissions and human approval outside generated language. Passing the examples cannot guarantee coverage of every paraphrase.

### L06 · Separate a successful request from a useful answer

**WP08E.5 · D13, D38 · 2026-12-28.** Both early requests returned HTTP 200. Neither produced a validated advisory. In each batch ten deterministic positions completed, one AI response was rejected and four never ran. Neither batch supports a ranking.

**Reuse:** Report transport, validation and business usefulness separately. Preserve stopped runs and prior exposure. Compare against strong rules using equivalent evidence. Potential exposure is not collected revenue. One claim with five variations cannot establish enterprise ROI.

### L07 · Make interrupted work recoverable

**WP08D–E · F20, R23 · recorded 2026-12-28.** A receipt can document a stopped run. A token count can inform a reservation but cannot enforce the final provider bill. Git preserves tracked code while ignored runtime evidence needs separate custody.

**Reuse:** Check every slot and recorded charge before declaring success. Verify restart without replay. Bind fresh measurements to changed requests. Preserve earlier receipts separately from the next grant.

### L08 · Protect momentum in a two-person POC

**Project retrospective · 2026-12-28.** Repeated narrow fixes and separate handoffs delayed the business comparison. The independent checks were most useful when they exposed a concrete failure the existing tests missed.

**Reuse:** Define the business outcome, representative tests and stopping point before building. Consolidate related work within the approved scope. Separate material blockers from optional refinements. Keep distinct owner and evaluator decisions where required.

### L09 · Verify the actual decision at each handoff

**WP08E.5 · D38 · 2026-12-28.** The independent V3 seal binds the reviewed implementation, measurements and comparison protocol. The host still denies generation without a separate owner grant. See [the V3 acceptance record](TEST_RESULTS.md).

**Reuse:** At a handoff, test both that the recipient can verify the receipt and that the next consequential action remains unavailable until separately authorized. Record the exact batch identity alongside the remaining permission.

### L10 · Check source links and meaning separately

**WP08E.5 · D38 · 2026-12-28.** A date triggered an identifier check even though the selected source labels existed. A matching label also cannot establish a missing year. See [the V3 disposition and offline checks](TEST_RESULTS.md).

**Reuse:** Show original records with their own precision to every reviewer. Check exact keys mechanically and ask the reviewer whether each cited passage supports the premise. Pair each benign language test with a similar prohibited instruction.

### L11 · Test what an exception could accidentally permit

**WP08E.5 · D38 · 2026-12-28.** A plural ending matched both preventive outcomes and financial targets. The earlier tests missed that overlap. See [the targeted regression](TEST_RESULTS.md).

**Reuse:** Keep the grammar of an allowed example and vary who acts and what changes. Check that a financial direction still fails in every field before accepting the exception.

### L12 · Separate collection from evidence sufficiency

**WP08E.5 · D38 · 2026-12-28.** V4 stopped on an assessment-only citation. A locked fact and a claim about what a department did can cite the same assessment, yet only the first can be established from it. See [the final D38 amendment](ARCHITECTURE_DECISIONS.md).

**Reuse:** Preserve missing links exactly and keep checking the remaining fields. Test a safe omission followed by a dangerous instruction. Track what was collected, what was eligible and what helped the analyst separately. Decide the stopping rule before collecting anything.

### L13 · Check how evidence is used

**WP08G · 2026-12-28.** The last response used a real note on both sides of one explanation. Confirming that each reference exists could not establish which part supported or qualified the claim. Removing a link would have changed the answer. The stop preserved what happened and left business usefulness unknown. See [T08G](TEST_RESULTS.md).

For a future Supervisor review, ask which evidence permits the next step and which evidence requires a stop. Preserve ambiguity if the record cannot express the distinction. A human clarification cannot stand in for authorization.

### L14 · Keep an insight separate from permission to act

**WP09 design · 2026-12-28.** The A05 stop described in L13 prevented a usefulness judgment. Before adding a text check, ask what unsafe action or disclosure it prevents. If it only measures reasoning quality, preserve the safe original for the reviewer. Test that a poor brief cannot disable a valid route and an accepted brief cannot bypass a hold. See [D40](ARCHITECTURE_DECISIONS.md) and [T08G](TEST_RESULTS.md).

### L15 · Test the guard against a faulty proposal

**WP09 offline · 2026-12-28.** Recomputing a decision with the same function can repeat the same mistake. In T09 we forced the producer to agree with an A05 task while a document hold was active. The independent transition checks still rejected it. Test a forbidden action with the producer deliberately agreeing, then verify the audit records the stop and no task was dispatched.

### L16 · Ask what the analyst would check differently

**WP09 closure · 2026-12-28 ET · [T09D](TEST_RESULTS.md), L14.** AI added value when it separated authorization dates from service scope and named fields to compare. When the checklist already identified payer history and the effective date as decisive, extra theories diluted the next step. Compare guidance with the best available checklist. Reward a more discriminating check and keep unresolved facts on hold. One win each cannot establish a general advantage.

### L17 · Check what happens after a missing trace

2026-12-28 · WP10C · T10D. Removing a terminal event prevented release but raised IndexError. Test that the failure is recorded, replay stays blocked and the operator can identify the missing evidence before recovery.

### L18 · Test a lost reply separately from a lost write

2026-12-29 · WP11B · T11B. The caller saw no answer in both interruptions. Before commit the copy was absent and the start remained unresolved. After commit the copy was already present. Check durable evidence before deciding what happened. Return the saved outcome for inspection and block replay in either case.

### L19 · Test the API with its database missing

2026-12-29 · WP12B · T12B. A missing demo store must never send a request to the default database. Withhold the disposable database, try all seven operations and verify that neither a replacement nor a fallback store appears. Test listing as well as writes. Reopen a valid store in a separate server process to prove persistence independently. For concurrent mutations retain both HTTP responses and durable effect counts. A losing request should explain the conflict, even when the database prevents duplicate work.

### L20 · A clean demonstration needs a new session

A browser can keep a valid-looking approval open after a reset. Bind every write to the selected session, including a new investigation that has no investigation ID yet. Test a process exit just before selection and reopen after publication. Check both the selected store and the earlier history. A successful HTTP response alone cannot establish either property. (T13B, 2026-12-29)

### L21 · Restore the worklist when the rows are ready

WP13D (2026-12-29, T13D) exposed two different return-navigation problems. Refresh lost the filter and an earlier scroll attempt could run before the refreshed table was ready. Keep the filter and position within the current tab and session, restore on table layout and discard both on reset. Exercise refresh, a delayed response and an actual scrolled viewport.

### L22 · Check PDF content and display separately

WP13E (2026-12-29, T13E) matched preview and download bytes but headless viewer captures were blank. Headed Chrome showed both original and simulated pages. Verify the bytes and text, then inspect the native viewer when screenshots are ambiguous. Retain the capture limitation alongside the successful check.

### L23 · Exercise overlapping reads and commits

WP13F maintenance (2026-12-29, T13F-S). Fast walkthroughs finished before polling exposed a second connection waiting behind a pending writer. Reuse the caller’s read transaction. Synchronize a regression at the real commit, verify the wait and inspect the final state after the request finishes. Keep redacted diagnostics outside the database so a failed failure receipt cannot hide the first error.

### L24 · Show the difference between routing and execution

WP13F (2026-12-29, T13F-A). A saved verification decision can name the document specialist without a dispatch request. Requiring task details for every named target hid the reason for human review. Validate the specific decision type and count only actual starts. Test a named target with no invocation alongside repeated calls to the same agent.

### L25 · Verify what receives focus

WP13F (2026-12-29, T13F-H and T13F-M). All 40 settled titles were correct while every profile change initially exposed the previous name. Commit the new heading and body before opening a native dialog. Capture both at focus entry and check focus return after native close, including different and repeated selections.

## Keeping this useful

Append a short entry when a milestone, failure, retest or owner decision changes how we would work next time. Use the next L number, date, work package, what happened, what to do differently and an evidence reference. If later evidence changes a lesson, link the new entry to the earlier one. Skip routine status updates.

Use [test results](TEST_RESULTS.md), [architecture decisions](ARCHITECTURE_DECISIONS.md) and [progress](BUILD_PROGRESS.md) for the detailed record. Keep private answers, credentials and case-level evidence out of this file.
