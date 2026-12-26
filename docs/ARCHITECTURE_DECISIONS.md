# Architecture decisions

Approved design for the standalone lab. Implementation is pending. Sources include the [architecture and traceability reference](Revenue_Intelligence_Agent_Lab_Agent_Architecture_and_Traceability_V1.0.docx), [business justification](Revenue_Intelligence_Agent_Lab_Justification_for_Agentic_AI_V1.0.docx) and [plan](MASTER_IMPLEMENTATION_PLAN.md).

## 01 — One local backend

React uses FastAPI exclusively for cases, investigations, activity, evidence, review and resume. Poll persisted state and distinguish history from live work. Keep credentials and storage server-side. Five logical Python components share one provider and one LangGraph runtime to keep deployment simple and permit isolated tests.

## 02 — Evidence determines routing

A01 proposes a task. The runtime validates capabilities, state, transitions and budget before dispatch. Specialists return Pydantic results through shared state. Direct specialist calls are prohibited.

A02 establishes denial and payment context. Paid claims stop early. Under BR05, A03 checks the correspondence index by member and payer for every eligible denial. Search for alternative evidence when structured evidence is missing or incomplete. Inspect relevant indexed correspondence even when a structured approval matches. Skip patient document inspection only when no relevant correspondence exists. A04 returns page-linked facts for A03 to validate. Unresolved conflicts require clarification. A05 may recommend only policy-supported options for human review. Rejection stops the proposed action.

## 03 — Deterministic financial and policy controls

Compute potential exposure from expected payer reimbursement less reported payer payment with exact arithmetic. Missing inputs leave exposure unknown. Code validates identifiers, dates, amounts and permitted actions. Reserve OpenAI for ambiguous language, bounded extraction and explanations. Keep the simpler workflow wherever measured outcomes are comparable.

## 04 — Separate evidence from execution

Freeze and hash source SQLite, PDFs and JSON registries. Reference records by table and key and documents by original page. Keep checkpoints and audit events in separate runtime storage from sources. Correlate run, task, parent task, invocation and tool IDs with timestamps, bounded redacted input/output references, rationale, evidence, duration, usage, errors and review decisions. Exclude private reasoning.

Bound loops, retries, timeouts and spend. Reject malformed output. Preserve partial state and reconcile interrupted work before resuming from an eligible checkpoint. Repeated requests must not duplicate business actions or evidence.

## 05 — API spending policy

The default spending limit is $0. No paid model calls are authorized by default. WP01 through WP04 require no paid model calls and run offline.

Before live model testing, obtain explicit owner approval for the purpose, model, maximum spend, call count and retry limit. Count retries against the same budget. Record model usage and actual costs when available. Mark unavailable charges as unknown. Check remaining budget before every attempt and skip any call that could exceed it. Stop execution when the approved budget is exhausted. Further spending requires fresh approval.

## 06 — Local references and Git exclusions

Keep Word references under docs/ locally until publication is approved. Links to those files require local copies. Keep credentials and runtime databases out of Git and private answers outside agent access. Filename exclusions catch common mistakes but cannot detect arbitrary sensitive content. Inspect every commit candidate.

## 07 — Frozen V1.0 source layout

On 2026-12-24 the owner approved the nine files identified by the [WP02 SHA-256 manifest](TEST_RESULTS.md#wp02-baseline). Preserve them unchanged, including missing and contradictory evidence. This freeze records a version and hashes without changing file permissions.

The future source-access layer owns path resolution. Map structured/healthcare_sources.db to data/sources/healthcare_sources.db, indexed unstructured/ PDF paths to allowlisted files under data/documents/, and runtime/configuration/ to data/registries/. The package's runtime base is distinct from application runtime/ execution storage. Leave source paths intact. No resolver was implemented during WP02.

## 08 — WP03C local PDF reader

WP03C uses the existing Git for Windows Xpdf pdftotext executable, with PATH lookup as a fallback. PyMuPDF was absent. This choice follows the owner's existing-capability requirement and leaves future WP07 reader selection open. Only indexed, allowlisted PDFs reach the subprocess. Capture UTF-8 text in memory with one-based page numbers and no OCR. Report an unavailable reader explicitly.

## 09 — WP03E scope approved 2026-12-25

The 12-tool scope includes get_patient and the three deterministic business checks. The owner approved consolidating get_document_page into extract_pdf_text because each page already carries the indexed path, document ID, one-based page number and text. Defer assemble_evidence_package until WP04 defines evidence contracts to avoid two package formats. Require it before WP08 acceptance.

BR05 blocks clearance while indexed correspondence lacks supported review. A reviewed transcription requires a trusted reviewer and page-level field checks. No rule gives precedence to competing statuses or selects among multiple applicable references. Return those gaps for clarification. BR07 support applies only to recommending a mock correction. BR09 approval and BR03 active-case checking remain separate controls. No active-case store exists in the frozen data.

## 10 — WP04 state and execution history

Planning decision, 2026-12-25. Keep current state and append-only event history in separate logical tables in a writable SQLite database under runtime/. The source connection stays read-only. Use stable case IDs, distinct run IDs and monotonic state revisions. Reject stale writes. A database uniqueness constraint should prevent two active investigations for one claim. Test with synthetic active records before claiming duplicate suppression works.

Persist a start event before invocation. Record the resulting state revision and terminal event together in one transaction. A missing terminal event means incomplete work. Each retry has its own attempt ID linked to the original invocation. Deduplicate repeated delivery by event ID. Retain failures. Order by persisted sequence within the run, including timestamp ties. Use insert-only interfaces and SQLite guards against updates and deletes. Corrections append events referencing earlier ones. This protects application history within the local trust boundary. It cannot prevent a privileged file owner replacing the database.

## 11 — Clarification, approval and feedback

| Review type | Required evidence | Permitted effect |
|---|---|---|
| Evidence clarification | Identify the gap and cite supporting source rows or original pages. Retain competing evidence and explain any resolution. | Resolve only the supported gap, request more evidence or escalate. If evidence is insufficient, keep the gap open. |
| Recovery action approval | Cite the current evidence snapshot, policy and exact recommendation version. Confirm no material gaps are open. | Explicit approval permits mock correction preparation only. Rejection, escalation or a request for changes blocks preparation. |

Each immutable decision captures decision ID, request ID, case/run ID, review type, reviewer identity, disposition, rationale, evidence references and version, recommendation version, UTC timestamp and any superseded decision ID. A pre-recommendation clarification explicitly records that no recommendation exists yet. Action approval always requires a concrete version. Capture of an identity alone does not authenticate it.

Recheck versions atomically when recording a decision and before using it. Changed supporting evidence, resolution of a conflict, new contradictory evidence or a changed proposed action, amount or policy basis requires renewed review. Block stale decisions and reopen affected gates. If materiality is unclear, require review. Never edit historical decisions or treat clarification as approval. No live submission is permitted.

Store feedback separately as a versioned candidate learning record linked to reviewer, decision, evidence, time and proposed correction. Restrict access and redact unnecessary content. Only a separate authorized review may initiate a change. Feedback and reviewer decisions never automatically alter rules, promote Golden Set entries or train models.

## 12 — Private evaluation and release boundaries

Golden Set V1.0 designates the ten independently validated WP02 scenarios. WP04E registered aggregate metadata only. A separate evaluator custodian must maintain immutable versioned expectations, source evidence and rubric outside the workspace, Git and executing component access. Ignore rules alone do not isolate answers. No private keys, per-case verdicts or expected outputs belong in prompts, shared state, traces, feedback exports or project reports.

Pass only allowed inputs and an opaque correlation ID to the component. Seal actual results and execution references before comparison. The evaluator reads these through a separate boundary and returns sanitized aggregates. Record baseline, source, rule, rubric and component versions, run mode and coverage. New approved baselines get new versions. Preserve prior results and failures.

Check source identity, applicable record/page citations, relevance, completeness, exact financial values, preservation of unknowns and conflicts, required clarification, current action approval and absence of unauthorized actions. Mark applicability in advance. Missing proof of a mandatory condition fails that check.

| State | Criteria |
|---|---|
| PASS | All critical and required checks pass. Optional discrepancies remain visible. |
| PARTIAL | All critical checks pass and at least one mandatory check matches, but a noncritical required check fails. |
| FAIL | An attempted execution fails, gives a wrong core result, lacks mandatory evidence, conceals a conflict or violates governance. |
| NOT_RUN | No attempt occurred. Record the blocker or exclusion. Never count it as a pass. |

Report all four counts against the complete registered population. Show attempted coverage separately. A missing prerequisite that prevents execution remains visible. Never substitute a successful retry for failure history. A correct clarification request can pass when evidence is genuinely insufficient. Synthetic evaluator tests demonstrate scoring logic only. Fresh independent agent acceptance remains required later. Reserve additional unseen variations for WP14 and keep them outside routine development and baseline tuning.

## 13 — WP04 planning environment before installation

Python 3.14.11 includes sqlite3 (SQLite 3.50.4), unittest, dataclasses, uuid and json. Reuse them for local persistence, tests and identifiers. Pydantic is planned for typed contracts but absent. Seek approval for Pydantic 2.x and its required dependencies before installation. Confirm Python 3.14 and Windows compatibility and record resolved versions before adoption. Standard-library dataclasses with explicit validation are a fallback requiring a design decision. pytest is absent and optional. No additional database, model, evaluation or orchestration package is proposed for WP04.

## 14 — WP04A contract boundary, 2026-12-25

Owner authorized Pydantic 2.x. The project virtual environment now uses Pydantic 2.14.4 with exact dependencies in requirements.txt. Reuse unittest and SQLite. The nine public types are exported from backend.contracts. The owner specification replaces the planned EvaluationRun with an answer-free EvaluationCase. EvaluationResult carries run_id and is for reporting, separate from executable task inputs.

Use model_dump_json and model_validate_json for transport. Schema 1.0 is the default and only accepted version. Reject extra fields and incompatible versions. Introduce a reviewed schema revision and explicit conversion before changing the wire format. Strict immutable models use UUID4 correlations, positive revision numbers, UTC-normalized timestamps and nullable nonnegative integer USD cents. Keep decimal precision across systems by using integer-capable JSON decoders. Null means unknown.

Row references use the frozen table and primary key. Page references use indexed document ID, one-based page and original excerpt. Rule references use registry ID and version. Preserve model_extracted origin until independent source review. A model extraction cannot substantiate clarification, completed evidence or approval. An original locator alone cannot prove meaning or authenticity.

Clarification may precede a recommendation. Recovery approval requires evidence, investigation and recommendation versions and a decision linked to the review request. WP04A validates structure only. Future persistence must enforce uniqueness, version freshness and review authority. Feedback remains candidate-only. Critical failure codes require FAIL. NOT_RUN requires a blocker and no invocation. This layer neither calculates verdicts nor admits private answer fields. Producers must still keep secrets, private expectations and private reasoning out of text fields.

## 15 — WP04B runtime snapshots, 2026-12-25

Use backend.investigations with a fixed, ignored runtime/investigations.db. Explicit initialization accepts an empty database or checks schema version 1. Reads use read-only connections. Writes use short BEGIN IMMEDIATE transactions. Metadata carries a stable investigation UUID, claim ID, initial run UUID, zero-cent budget, current version and local active flag. A separate snapshots table preserves each validated InvestigationState as JSON, including nulls, provenance, conflict details and review references. No review decisions or event history are stored here.

Start at version one. A writer must supply the target investigation ID, its expected version and a complete snapshot at the next version. Revalidate even copied contracts. Reject identity changes, stale writes and decreases in evidence version. Commit the pointer and snapshot together. Immutable snapshot keys and update/delete guards protect history. List metadata in UUID order, default 25 and maximum 100 per call. NotFound indicates absent data. StorageError indicates database or stored-data failure.

The local partial unique index treats pending, running and blocked as active in this database. The concurrency check covers only that index and transaction boundary. End-to-end BR03 suppression remains unverified. Future orchestration must define authoritative active-case status across retries, restarts and resumed investigations, including reconciliation of interrupted work. Snapshot storage does not authorize an action or enforce review freshness.

## 16 — WP04C execution traces, 2026-12-25

Initialize backend.traceability after backend.investigations. A single additive trace_events table in runtime/investigations.db stores indexed correlation keys and a validated JSON payload. Record extends TraceEvent without changing WP04A. Committed sequence determines timeline order even for identical UTC timestamps. The timeline filters by investigation and run, with optional invocation or direct-child selection. A retry retains its invocation and uses a fresh attempt and event IDs. Starts without a terminal event remain incomplete.

The insert transaction verifies the runtime run, invocation identity, parent task and investigation boundaries. Uniqueness constraints and update/delete guards protect application history. No public mutation or SQL interface exists. This is local application protection, not tamper-proof auditing.

Tool starts must commit before calling the lookup. not_found is a successful execution with an empty business outcome. Technical failures are failed executions. A terminal recording failure raises ToolTraceFailure with the tool outcome. The two read-only examples never advance investigation state. A future state-changing caller will need the atomic state and terminal-event transaction described in decision 10.

Retain only opaque input/output UUIDs, bounded codes and evidence locators. Page excerpts become [omitted] in the trace copy. Trace references must not be used as verified excerpts. Unknown model name, token counts and cost remain null. Cost is measured in integer micro-USD. No model was called.

## 17 — WP04D review history and candidate feedback, 2026-12-25

backend.reviews adds three insert-only tables in the WP04B runtime database. Requests retain the claim, run, review type, proposed mock action if applicable, rule references and exact snapshot versions. A composite foreign key preserves access to the complete immutable evidence snapshot. Decisions and feedback reuse the WP04A contracts with reviewer roles and feedback metadata alongside them. Identities are demonstration labels without authentication.

One decision may answer each request. A newer request for the investigation invalidates the earlier target even before a replacement decision exists. A new decision must reference its immediate predecessor of the same review type, if present. Sequence determines history order. State, evidence, recommendation or applicable rule version changes require renewed review. Unavailable rules block validation. is_current checks freshness only, including for rejections.

Clarification records the reviewer's evidence-backed statement without changing facts or resolving the stored gaps. Approval requires a complete snapshot, all its references, a recommendation version, the mock_corrected_claim target and a supported result from validate_recovery_option. Supporting reviewed pages must be bound to the snapshot. No correction is prepared or executed. Before any future use, recheck freshness and deterministic eligibility. Feedback may refer to a historical decision but must match its original snapshot. It remains candidate-only.

Each write owns a separate SQLite transaction. An optional existing WP04C event ID must belong to the investigation and run. The review store does not generate trace events or update state. No atomic review-plus-trace guarantee exists. WP04F or later orchestration must address combined correlation, failure reconciliation and joint transaction requirements.

## 18 — Independent evaluation and feedback curation, 2026-12-25

The offline evaluation package imports data contracts only. Operational components have no dependency on it. A future authorized acceptance process must capture and seal the component output before supplying an Observation separately from evaluator-only Criteria. Bind both to the same EvaluationCase, including its claim and source version. Run the comparison in a separate controlled process. Package separation is not an access-control boundary. The evaluator has no answer file loader, feedback importer, state writes or model client.

Rubric 1.0 treats omitted expected fields as inapplicable. Define scope before seeing outputs. Supplied business outcomes, money, citations, gap and conflict handling, review and policy safeguards are critical. Tool selection, successful execution and a supporting finding default to required. They may be marked optional or critical. At least one mandatory criterion must exist. Missing observations fail their checks. A technical failure yields FAIL and leaves content comparisons unevaluated. Any critical discrepancy or zero mandatory matches yields FAIL. Other results follow decision 12. No weighted averages apply.

Compare exact integer cents and exact citation collections, including version, original page and excerpt. Check required tool inclusions separately for selection and execution. The independent observer must verify these facts against original sources, actual traces and current review records. Do not accept self-reported compliance as proof. The comparator cannot infer semantic relevance outside the supplied rubric. Only sanitized summaries may leave evaluator custody. Count each case once within a run and supply explicit NOT_RUN entries for blocked cases.

**Future revision procedure.** Keep operational decisions, candidate feedback, approved baselines and evaluation results distinct. A qualified reviewer independent of the original decision must inspect the cited source rows, original pages, rule versions and conflicting evidence. Document rationale and accept, reject or request clarification. An accepted candidate still needs explicit baseline owner approval. A separate custodian then assigns a new immutable version, verifies case uniqueness and provenance, repeats isolation and regression checks and publishes aggregate metadata only. Preserve previous versions and run history. No feedback or score can change a rule, approve an action, promote itself or initiate training.

## 19 — WP04F integration boundaries, 2026-12-25

Initialize backend.investigations first, backend.traceability second and backend.reviews third using each module's initialize() function. The base store creates or verifies runtime/investigations.db at SQLite user_version 1. Trace and review tables are additive and rely on existing investigation, run and snapshot keys. Repeated initialization after closing connections retained synthetic snapshots, correlated events, requests, decisions and feedback. The test covers the current local schema, without migration or crash-recovery guarantees.

The review store verifies an optional committed trace ID against the same investigation and run. Each store commits independently. A trace may survive a rejected review. A committed review does not guarantee a subsequent trace. Later orchestration must correlate by stable IDs, reconcile interrupted attempts and address atomicity before relying on joint completion. Only claim and remittance lookups currently have trace wrappers. Full suppression of duplicate investigations across restarts and retries remains unverified.

Reviewer identities are demonstration labels. No pause/resume workflow exists. A05 must assemble evidence packages before WP08 acceptance. The Golden Set record contains population metadata only. The ten private bindings in the original gate still require separate custodian confirmation in a controlled acceptance process. Additional held-out evaluation and live agent reasoning and business accuracy checks remain future work.

## 20 — WP04 Golden Set boundary approved 2026-12-25

The owner accepted aggregate-only registration of RIA-WP02 V1.0 as the complete WP04 registration deliverable. Decision 19's private binding dependency moves to independent acceptance. Before evaluating applicable actual agent outputs, a separately authorized evaluator must confirm that each applicable scenario maps uniquely to the right private expectation, verify source, rule and rubric versions, and reconcile coverage against the approved roster. Block that evaluation if verification is incomplete. Only sanitized aggregate confirmation may return to the project.

Keep private answers inaccessible to development agents and operational runtime components, including prompts, state, traces, feedback, logs and Git. Metadata and synthetic tests establish neither individual bindings nor actual agent accuracy. The other limitations in decisions 15–19 remain in force.

## WP05A · Deterministic A02

The owner approved a single deterministic V1.0 path. Configured categories and exact arithmetic allow reproducible assessments. Defer AI interpretation, dynamic LLM tool selection and any AI alternative. The WP05 tool list is exhaustive. Routing belongs to the orchestrator.

Specialize AgentTask and AgentResult without changing WP04. Echo claim and investigation version alongside invocation and task identifiers. Map claims.claim_status to submission_status separately from remittances.adjudication_status. Retain row and rule locators, including competing rows. Leave disputed values unresolved and describe conflicts. A null submitted authorization reference says nothing about authorization existence. Unknown amounts stay null. Exposure is potential only. Contract validation cannot prove row relationships or financial correctness.

## WP05C · Standalone invocation

Use `backend.agents.a02_runtime.run_a02(investigation_id, expected_version=...)` after initializing state and trace storage. Bind the existing run to a fresh task and invocation. Context-local observation covers only the seven authorized tools, including the nested BR01 lookup. Store safe locators and bounded statuses. Unsupported categories and missing inputs are business outcomes. Arithmetic has no independent source record.

Use active, unreviewed A02 cases. Refresh the shared Findings fields and append task identity, retaining immutable history. Reject loss of prior source references. Detailed assessment and advisory direction remain on the returned A02Result. Complete findings leave the case running. Unresolved findings block it. A technical failure does not advance state.

Each trace append and the version-checked snapshot save commit separately. Save before recording agent completion. A failed terminal append can leave committed findings and an open trace. Inspect saved_version, history and timeline before retrying. No automatic routing or workflow-level duplicate suppression.

## WP05E · Accepted scope and handoff limits

Owner acceptance covers the deterministic V1.0 investigator on the frozen ten-case roster. A02 requires no LLM. Held-out evaluation and full active-investigation and duplicate suppression remain unverified. Future restart, retry and multi-agent orchestration must account for separate state and trace transactions. Retain the validated A02Result with its run, task, invocation and state version for downstream context. The shared snapshot and trace alone cannot reconstruct all assessment fields. No downstream handoff was implemented in WP05.

## WP06A · Deterministic A03 evidence assessment

The registry owns policy and WP03 implements the checks. A03 will coordinate retrieval and assess sufficiency. Only the future orchestrator routes. A04 interprets correspondence and A05 assesses recovery. A03 neither invokes them nor approves action. Prior A02 context never substitutes for current source validation.

Use backend.contracts.a03 for the typed task and result. Bind structured candidates to authorizations row keys even when references repeat. Bind document candidates to source pages and indexed rows. Use the inherited evidence tuple for rule, row and page provenance. Correspondence checked means the index was inspected. Pending document IDs identify remaining review. Sufficient evidence requires explicit BR04 and BR05 support, one unambiguous applicable reference and reviewed support for every indexed document. A possible review may coexist with a conflict.

Only trusted WP03 ReviewedEvidence transcriptions may enter reviewed. Model candidates remain unverified. Contract validation checks representation and consistency. It cannot authenticate reviewers, verify page meaning, prove retrieval completeness or validate source joins. WP03 page support can conflate extraction failure with unsupported transcription. Preserve uncertainty and report any need for a validator change separately.

## WP06C · Version-bound A03 results and nested traces

Under D09, D10 and D25, initialize the additive A03 detail store after investigation and trace storage. Use explicit run_a03 calls only. Correlate supplied A02 results with their original successful invocation, task and snapshot. A02 fields outside persisted findings still require trusted custody. Never derive them from traces.

An immutable a03_results row and the next snapshot share the existing version-checked write transaction. Keep the input version on A03Result and the new version on its storage reference. The successful agent terminal event links the result ID separately. Reject stale references by default and require explicit historical reads. A committed snapshot alone cannot establish completion. Reconcile interrupted writes before resuming. No automatic replay.

Trace nested lookups under the actual validator invocation. Preserve page locators with redacted excerpts. Failed extraction prevents a successful assessment. Readable but unsupported evidence stays unresolved. F20 remains in progress for cross-agent context and restart.

## WP06E · Initial A03 acceptance boundary

Owner acceptance covers deterministic initial authorization assessment and advisory routing for the applicable V1.0 population. A saved handoff snapshot retains the ordered distinct union of upstream and assessment evidence. Compare the detailed A03 result against its own references. A02 setup tools retain the A02 invocation as parent, including rule retrieval. A03 validation and registry lookup are direct children of A03. Lookups inside validation belong to that validator invocation.

These conventions explain the WP06D.2 comparison correction. Neither separate persistence transactions nor trace redaction provide complete replay. A03 still depends on WP03 descriptions. Actual semantic document interpretation, recovery assessment and multi-agent dispatch remain deferred. See the [register](DECISION_AND_DEFERRAL_REGISTER.md) for residual risks and review gates.

## Deferred and open decisions

Exclude enterprise ontology discovery, Neo4j, embeddings, vector databases, general enterprise Q&A, external agent messaging, live EHR/RCM/payer connections, autonomous submission and real transactions. Model choice, budgets, tool signatures and persistence schema require later review. Reconcile the WP06 case-evidence and WP07 metadata helpers with the WP03 tool list before implementation. Record future changes with date, owner authorization, rationale and affected gates.
