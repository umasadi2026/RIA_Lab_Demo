# Decision and deferral register

**2026-12-25 · WP06 initial deterministic A03 accepted · Git checkpoint pending**

Start with [section E](#e-work-package-review-checklist). This tracked register carries decisions across machines. No local report is required to interpret a gate. A target is a review point, never permission to build, install, spend, publish or access private material.

**Evidence key** — [G](../AGENTS.md) means mandatory instructions, [P](MASTER_IMPLEMENTATION_PLAN.md) the named work package, [A](ARCHITECTURE_DECISIONS.md) the numbered or named decision, [B](BUILD_PROGRESS.md) owner progress and checkpoints, and [T](TEST_RESULTS.md) the dated test milestone. GOV means the owner's register instruction and written clarifications of 2026-12-25, recorded below. These references identify the authoritative sections even offline. Where older text conflicts, preserve it as history and follow the recorded owner clarification. Escalate any other discrepancy before dependent work.

**Lifecycle** — Decisions use Proposed, Accepted or Superseded. Deferrals use Deferred, Due for review, In progress, Implemented — awaiting acceptance, Closed or Explicitly excluded. Risks use Open, Mitigated, Accepted limitation or Resolved. Mitigated retains residual exposure. Keep IDs stable and preserve closure and replacement evidence in D. Update totals and the review queue together.

**Inventory** — 25 accepted decisions, 19 active deferrals, 9 open risks, 7 mitigated risks and 2 accepted limitations. History contains 5 closed, 2 explicitly excluded and 2 superseded items. H08 records F01 once. No risk is marked resolved.

## A. Accepted architectural decisions

All dates below are register entry dates, not retrospective approval dates. Acceptance of a design does not certify its implementation.

| ID | Decision and scope | Origin | Rationale | Source | Approval | Implementation impact | Recorded |
|---|---|---|---|---|---|---|---|
| D01 | Build and accept each specialist independently | WP01 | Isolate failures and measure actual behavior | G5, P05–10 | Accepted | A02 → A03 → A04 → A05 → A01. No integrated dispatch before five passes. | 2026-12-25 |
| D02 | Reusable deterministic tool layer | WP03 | Centralize reproducible source checks | P03, A09, T03 final | Accepted | Use typed allowlists and fixed queries. Preserve the 12-tool baseline. | 2026-12-25 |
| D03 | A02 is deterministic throughout V1.0 | WP05A | Configured denials and cents need no model | A WP05A, B05 | Accepted | No dynamic AI tool selection or alternate AI path. See F19. | 2026-12-25 |
| D04 | A03 is deterministic throughout V1.0 | WP06A | Avoid model judgments on applicability | A WP06A, P06 | Accepted | Reuse WP03 validation. Preserve uncertainty and recommend only. | 2026-12-25 |
| D05 | Selective AI for A04 interpretation | WP01 / WP07 design | Language may require interpretation | A03, P07 | Accepted | Bound passages and objective. Require linked evidence and fresh tests under D22. | 2026-12-25 |
| D06 | Index first, original PDF pages second | WP02–03 | Small corpus has source metadata | A07–09, P07, GOV | Accepted | Keep Xpdf 4.06. No mandatory vector retrieval. See F16. | 2026-12-25 |
| D07 | Separate policy, checks, investigation and dispatch | WP03 / WP06A | Prevent policy drift | A02–03, P06, P09–10 | Accepted | Registry defines policy, tools check, specialists advise, A01 proposes, runtime validates and routes. | 2026-12-25 |
| D08 | Strict typed messages | WP04A | Validate boundaries and correlation | A14, T04A | Accepted | Versioned Pydantic JSON, UUID4 identities, nullable values and explicit statuses. | 2026-12-25 |
| D09 | Versioned persistent state | WP04B | Prevent stale overwrites | A15, T04B | Accepted | Append immutable snapshots, check expected version and case, advance pointer atomically. | 2026-12-25 |
| D10 | Trace actual work in append order | WP04C / WP05C | Separate execution from business outcomes | A16, A WP05C, T05D.2 | Accepted | Correlate run, task, invocation, parent and attempt. Record starts, terminals, failures, durations and available usage. Redact payloads. | 2026-12-25 |
| D11 | Human approval gates mock preparation | WP03E / WP04 | Avoid unsupported actions | A09, A11, A17 | Accepted | Bind current evidence and recommendation. Clarification cannot approve. Rejection stops preparation. | 2026-12-25 |
| D12 | Version review decisions and feedback | WP04D | Preserve accountability and freshness | A11, A17 | Accepted | Record request, identity, rationale, evidence, versions, UTC and predecessor. Renew material changes. | 2026-12-25 |
| D13 | Independent Golden Set custody | WP04E–F | Prevent expected-answer leakage | A12, A18–20, T05D.2 | Accepted | Register aggregate metadata only. Freeze actual outputs and verify applicable private bindings independently before scoring. | 2026-12-25 |
| D14 | Feedback is candidate-only | WP04D–E | Avoid self-reinforcing errors | A17–18 | Accepted | No automatic training, policy edits or Golden Set promotion. | 2026-12-25 |
| D15 | Separate frozen sources and writable runtime | WP02–04 | Preserve original records | A04, A07, A15 | Accepted | Hash nine assets. Resolve approved paths. Immutable source access, local runtime SQLite only. | 2026-12-25 |
| D16 | Exact cents and qualified financial claims | WP03C | Avoid precision errors and exaggerated value | A03, P14, T03C | Accepted | Potential exposure = max(0, expected minus paid). Unknown stays null. Never report it as collections. | 2026-12-25 |
| D17 | Explicit owner gates | WP01 | Prevent premature progression | G2, P introduction | Accepted | Record proof and owner acceptance. Obtain separate next-scope authorization. | 2026-12-25 |
| D18 | Version reports and limit chat | WP03A | Preserve failure and review history | G reporting, GOV | Accepted | New ignored report each activity, tracked aggregates, register delta and nine-line chat within 150 words. | 2026-12-25 |
| D19 | Owner-controlled Git checkpoints | WP01 | Avoid leakage and unintended publication | G10, A06, P15 | Accepted | Review exact candidates and staged content. Separate authorization for staging, commit and publication. | 2026-12-25 |
| D20 | Simulate recovery only | WP01 / WP03E | Keep external systems unaffected | G9, A09, P08 | Accepted | No real submission or transaction. Validate configured mock options only. | 2026-12-25 |
| D21 | Preserve provenance and contradictions | WP02–03 | Avoid favorable selection | A02, A09, A14, A WP06A | Accepted | Retain row keys, distinct records, rules, original pages and unresolved gaps. BR05 applies even to an apparent approval. | 2026-12-25 |
| D22 | Default API budget is zero | WP01 | Bound spend and retries | G6, A05 | Accepted | Preapprove purpose, model, calls, retries and spend. Check each attempt, record usage and known cost, stop at limit. | 2026-12-25 |
| D23 | Minimal local stack and one backend | WP01 / WP04A | Limit operational dependencies | A01, A13–14, P12–13 | Accepted | Reuse unittest, SQLite and pinned Pydantic. React uses FastAPI only. No direct browser access to models or stores. | 2026-12-25 |
| D24 | LangGraph remains the orchestration baseline | WP01 / WP10 design | Coordinate bounded transitions using one runtime | A01, P10, GOV | Accepted | Reassess fit at WP10 design. No installation or switch authorized. | 2026-12-25 |
| D25 | Separate transactions permitted subject to verified recovery | WP05C / GOV | State and terminal writes may commit independently | A17, A19, A WP05C, GOV | Accepted | Do not promise joint atomicity. Reconcile partial work and demonstrate idempotent recovery before relying on it. F10 stays open. | 2026-12-25 |

## B. Deferred capabilities

F02–F20 are active. F01 remains visible for history. Planned delivery, design review and post-POC proposals have different authority. Source references and dependencies are included together.

| ID | Capability | Reason | Dependencies and source | Review or deadline | Completion evidence required | Status | Responsible component |
|---|---|---|---|---|---|---|---|
| F01 | Guard A03 against changed validator text | Malformed approvals could pass | D04, T06B.1, R01 | WP06B.1 | Owner accepted seven safety checks and 210 unique passes. See H08. R01 remains mitigated. | Closed | A03 adapter |
| F02 | Interpret original payer correspondence | A03 only assesses sufficiency | D05–06, WP06 gate, P07 | WP07 | Bounded fresh extraction returns original citations, fields and uncertainty. | Deferred | A04 |
| F03 | Independent semantic verification | Tokens cannot establish meaning | F02, D13, A09, P07 | Before WP07 acceptance | Independent original-page review confirms meaning, material omissions and contradictions. Reject unsupported facts. | Deferred | A04 evaluator |
| F04 | assemble_evidence_package() | Avoid competing evidence formats | WP04 contracts available, A09, P08 | WP08 design through acceptance | Test traceable source and policy package with gaps, conflicts and approval context before WP08 passes. | Deferred | A05 |
| F05 | Reconsider value of AI synthesis for recovery | Owner reopened planned P08 synthesis | GOV, D16, D20, P08 | Separate owner review before WP08 design sign-off | Record decision and value criteria against deterministic alternatives. No change to policy or amounts. | Due for review | A05 design |
| F06 | Supervisor with bounded guidance | Requires validated specialists | P09, D01, D07 | WP09 | Demonstrate permitted proposals, deterministic stops and rejection of invalid transitions. | Deferred | A01 |
| F07 | Integrated orchestration and controlled context | Independent gates first | P10, F06, F20 | WP10 | Verify real routes, BR05, context minimization, loop and spend limits across all five agents. | Deferred | Runtime |
| F08 | Reassess LangGraph fit | Avoid complexity without demonstrated need | D24, GOV, P10 | WP10 design | Document fit against routing, checkpoint and recovery needs. Alternatives require explicit approval. | Deferred | Runtime design |
| F09 | Full BR03 duplicate suppression | Local active index covers one store | A15, T04B, P10–11 | WP10 design, WP11 validation | Concurrent starts, restarts, retries and resumes suppress duplicates while allowing legitimate new work. | Deferred | Runtime and state |
| F10 | Safe retry and partial execution recovery | Separate commits can diverge | D25, A19, P11 | WP10 design, WP11 gate | Inject interrupted writes, timeouts and repeated delivery. Reconcile traces, reviews and state without duplicate actions or lost failures. | Deferred | Runtime and persistence |
| F11 | Operational review pause and resume | Persistence alone cannot gate execution | A11, A17, P11–13 | WP11 backend, WP12 API, WP13 UI | Prove current approval, stale rejection, clarification, rejection stop and safe resume at each layer. | Deferred | Reviews and runtime |
| F12 | FastAPI service | Governed backend first | P12, F11 backend | WP12 | Test API contracts, errors, transitions and authorization of resume before UI connection. | Deferred | Service |
| F13 | React workbench | Tested API first | P13, F12 | WP13 | Browser tests show actual evidence, history versus live activity, errors and review flow. | Deferred | Workbench |
| F14 | Held-out and comparative evaluation | Baseline cannot establish generalization | P14, D13, D22, WP13 | WP14 | Fresh approved trials across ten cases and unseen variants, failures retained, four approaches compared. | Deferred | Independent evaluation |
| F15 | Governed Golden Set expansion | Feedback needs independent curation | A18, D14 | Each authorized proposal after baseline acceptance | Independent source review, owner approval, new immutable version, verified isolation, provenance and regression. | Deferred | Custodian |
| F16 | Reconsider embeddings, vector storage and semantic retrieval | Owner reopened excluded design choice | GOV, P07, A deferred scope | Separate owner review before retrieval scope changes or scale demands it | Document measured retrieval need and explicit scope decision. V1.0 exclusion remains in force pending approval. | Due for review | Retrieval design |
| F17 | Production identity and access controls | Local labels lack authentication | A17, R03, R10 | Post-POC proposal only | Separately approved security design and tested authentication, roles, reviewer authority and audit controls. | Deferred | Security |
| F18 | Production source connectors | Synthetic boundary excludes live data | A deferred scope, D20 | Post-POC proposal only | Separate scope and security approval, tested read boundaries, lineage and isolation. No live submission permission. | Deferred | Source integration |
| F19 | AI-assisted A02 alternative | Deterministic path accepted | A WP05A, T05E | Only on explicit post-V1.0 reconsideration | Document owner decision and comparative benefit before any change. Require independent acceptance if approved. | Deferred | A02 design |
| F20 | Retain detailed results for handoff and replay | Snapshots hold only shared findings | A WP05C/E, T06C, T06D.1, R06 | WP06C accepted, WP10 handoff, WP11 restart | Eight A03 details matched retrieval. Fresh A02 setup supplied full context. Still require durable A02 retention, minimal cross-agent context and safe restart. | In progress | Agent adapters and runtime |

## C. Open risks and limitations

| ID | Risk | Impact | Current safeguard | Required resolution | Review | Status |
|---|---|---|---|---|---|---|
| R01 | A03 reads WP03 descriptive fields, order and reasons | Drift can reject good evidence or mask omissions | F01 rejects tested malformed approvals | Retest on every format change. Reconcile source completeness independently. A typed replacement requires approval. | WP06 acceptance and validator changes | Mitigated |
| R02 | Page token matching cannot prove meaning | Wrong applicability or missed cancellation | Unverified content cannot clear BR05 | F03 semantic review against originals | WP07 acceptance | Open |
| R03 | ReviewedEvidence and reviewer labels do not authenticate people | Untrusted clarification or approval | Require trusted transcriptions and versioned records | Verify authority during workflow testing. F17 for production. | WP07, WP11 and post-POC | Open |
| R04 | Active-case suppression unverified beyond one database | Duplicate work or actions | Local partial unique index | F09 under concurrent and resumed requests | WP10–11 | Open |
| R05 | State, trace and review commits can diverge | Orphan starts, stale decisions or double processing | T06C verifies snapshot/detail rollback and blocks incomplete terminal reads | F10 reconciliation and idempotent recovery | WP10–11 | Open |
| R06 | Snapshots omit detailed results and traces redact excerpts | Loss of evidence or context on restart | T06C retains typed A03 results. A02 details remain caller-supplied. | F20 durable handoff. Never substitute trace placeholders for excerpts. | WP10–11 | Open |
| R07 | Xpdf 4.06 external prerequisite, no OCR, limited encryption tests | Missing or unreliable text | Trusted binary and explicit reader errors. Encryption marker and denial tests simulated. | Verify executable and version on each machine. Test unreadable and unsupported inputs. | Setup and WP07 | Mitigated |
| R08 | Immutable SQLite assumes stable offline files | Stale reads or redirected access | Allowlist, hashes, read-only queries. Junction test simulated. | Recheck hashes and paths on relocation. Assess link races before broader use. | Every source gate | Mitigated |
| R09 | Ten baseline cases omit unseen variations | Overstated accuracy | Independent baseline and synthetic edge tests | F14 includes threshold, missing amounts, conflicts and wording changes | WP14 | Open |
| R10 | Separate chats, package boundaries and ignore rules are procedural | Answer leakage or biased scoring | External custody, sealed observations, aggregate reports. T06D.2 verified custody and scanned tracked files. | Verify isolation each evaluation. Enforce independent access controls before production. | Each acceptance and F17 | Open |
| R11 | Potential exposure mistaken for cash or ROI | Misleading prioritization and claims | D16 preserves unknowns and cents | Verify labels and value comparisons without claiming realized revenue | WP08, WP13–14 | Mitigated |
| R12 | Synthetic mock-only POC | Unsafe production extrapolation | D20, no external execution | Disclose boundaries at release. Separate authorization for any production effort. | WP15 | Accepted limitation |
| R13 | Scorer lacks dedicated fields for some criteria | Aggregate pass could omit checks | Independent supplemental checks in WP05D.2 and T06D.2. Two evaluator assumptions corrected and retested. | Predeclare coverage, source, policy and trace checks for every agent. Preserve failures. | WP06 acceptance onward | Mitigated |
| R14 | Nested coverage may drift with tool changes | Missing or double-counted tool events | T06C tested conditional extraction. T06D.1 and independent T06D.2 verified 56 initial A03 calls and parent links across 128 events. | Independently verify scope and coverage before acceptance | Each subsequent tool change | Mitigated |
| R15 | Standalone validation conflates extraction failure and unsupported transcription | Repeated review or misclassified absence | T06C uses observed extraction status to block technical failures. Unsupported tokens stay unresolved. | Verify actual document handling and semantic review separately | WP06 acceptance and WP07 | Mitigated |
| R16 | Local SQLite guards do not ensure tamper-proof audit or migrations | Privileged edits or incompatible restored state | Immutable interfaces and schema checks | Test restart compatibility. Obtain separate design for stronger guarantees. | WP11 and post-POC | Accepted limitation |
| R17 | Planned helper names and recovery options exceed proved WP03 interfaces | Unsupported tool calls or invented remedies | D02 allowlist and validated mock action only | Reconcile document metadata, case evidence and supervisor helpers. Require configured policy before any additional remedy. | WP07–09 design | Open |
| R18 | Offline tests cannot prove live model behavior or cost | Unsupported claims or excess spending | D22 default zero and explicit limits | Verify fresh calls, retries, failures and actual costs when approved | Before any live evaluation | Open |

## D. Closed, excluded and superseded items

History IDs identify completed or excluded scope only. They do not close related residual risks. Preserve the original record, successor and approval evidence when adding history.

| ID | Previous item and disposition | Status | Closure evidence and approval |
|---|---|---|---|
| H01 | Separate get_document_page() removed. D06 keeps numbered pages in extract_pdf_text(). | Explicitly excluded | Owner WP03E amendment, P03, A09 and T03 final. |
| H02 | WP02 source-path resolution delivered without editing originals. D15 persists. | Closed | WP03A mapping and read-only checks, T03A and owner WP03 checkpoint 208fcb5. |
| H03 | Planned EvaluationRun replaced by answer-free EvaluationCase. EvaluationResult carries run identity. | Superseded | Owner WP04A specification, A14 and WP04 acceptance 990e381. |
| H04 | WP04 baseline registration completed at aggregate metadata scope. Private binding moved to independent acceptance. | Closed | Owner WP04 final scope, A20, T04 final and checkpoint 990e381. D13 still applies per evaluation. |
| H05 | Independent A02 V1.0 baseline acceptance completed, including ten verified bindings. | Closed | T05D.2 and T05E, 120 checks across ten cases, owner checkpoint 46d9156. F14 remains outstanding. |
| H06 | Mandatory joint commit as sole design in A10/16 replaced by conditional D25. | Superseded | A19, T05C failure tests and GOV owner clarification. F10 recovery remains unverified. |
| H07 | Live claim submission and real financial actions excluded from the POC. | Explicitly excluded | Owner-approved mock-only boundary, G9, A11, P08. D20 continues. |
| H08 | F01 scoped malformed-output safeguards delivered. R01 persists. | Closed | Owner WP06C instruction accepted WP06B.1 and the register after 7 safety, 193 unit and 17 integration passes. T06B.1 and T06C. |
| H09 | Initial deterministic A03 acceptance only. Full interpretation, recovery and orchestration remain deferred. | Closed | Owner WP06E acceptance, T06D.2 and T06E. Eight initial comparison failures preserved. Corrected evaluator assumptions yielded eight passes, 80 matched checks and two correct exclusions. |

Historical carryovers remain visible in B. The owner moved package assembly from WP03 until after WP04 contracts, with WP08 acceptance the deadline (F04). Optional A02 AI was displaced by D03 (F19). D23 kept foundations minimal without preempting D24. F16 is a review of an exclusion, not a vector implementation commitment.

## E. Work package review checklist

**Current gate** — WP06 accepted for the initial deterministic scope. Await Git checkpoint authorization. No overdue approved delivery identified. R01, R05, R06, R10 and R13–R15 retain their existing statuses. F20 remains in progress. F05 and F16 require separate owner review.

- [x] **Before WP06C** Reviewed D04, D07–10, D21, D25, F20 and R01, R05–06, R14–15. F01 accepted.
- [x] **Before WP06D.1** Confirmed version-bound detail, trace completeness, upstream custody and failure reporting. Reviewed R01, R05–06, R10, R13–15.
- [x] **Before WP06D.2** Verified artifact digests, applicability, private binding coverage and independent criteria under D13 and D21. Keep setup separate from assessment. Document interpretation remains deferred to WP07.
- [x] **Before WP06 acceptance** Verified independent coverage, procedural custody and supplemental comparisons under D13, R10 and R13. Preserve BR05 and review limitations.
- [ ] **WP07** Obtain separate authorization. Review F02, F03, F16, R02, R03, R07, R15, R17 and R18. Confirm semantic verification, reviewer trust, Xpdf availability, extraction failure handling, helper scope and approved live test budget. No vector scope change is authorized.
- [ ] **WP08–09** Resolve F05, deliver F04 before WP08 acceptance, review F06, R11 and R17. Require independent specialist gates before supervisor acceptance.
- [ ] **WP10–11** Review F07–11 and F20, R04–06 and R16. Verify duplicate suppression, review freshness, partial writes and restart. Require all five independent gates before integration.
- [ ] **WP12–13** Verify F11–13 across backend, API and UI. Check stale or rejected approvals and historical versus live events.
- [ ] **WP14–15** Validate F14, R09, R11–12 and R18. Review exclusions, release evidence and publication permission separately.
- [ ] **On trigger** Review F15 for each curated proposal, F17–19 only under separate future scope. Review R08 whenever moving the project. At every gate update evidence, outstanding and overdue items, counts and owner actions.

### Owner clarifications and wording to align

Recorded 2026-12-25 under GOV. Keep these flags until the corresponding plan and architecture text is aligned in an approved documentation revision.

| Earlier wording | Controlling decision or open question |
|---|---|
| P07 step 2 names PyMuPDF. A08 left WP07 selection open. | D06 keeps Xpdf 4.06. No reader switch or installation authorized. |
| P10 route A says structured approval bypasses A04. | D21 and BR05 permit bypass only after the required correspondence check is satisfied. Relevant unreviewed correspondence still needs review. |
| P10 and A01 specify LangGraph. | D24 retains that baseline. F08 reviews fit only. |
| A10 and A16 envision a joint transaction. | D25 permits separate transactions long term subject to demonstrated recovery. Keep F10 open. |
| P08 describes AI synthesis. | F05 reopened for separate owner review. Do not assume either adoption or removal. |
| P07 and A deferred scope exclude vectors. | F16 reopened for separate owner review. Do not introduce retrieval infrastructure without approval. |
