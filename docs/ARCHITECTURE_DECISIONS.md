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

## Deferred and open decisions

Exclude enterprise ontology discovery, Neo4j, embeddings, vector databases, general enterprise Q&A, external agent messaging, live EHR/RCM/payer connections, autonomous submission and real transactions. Model choice, budgets, tool signatures and persistence schema require later review. Reconcile the WP06 case-evidence and WP07 metadata helpers with the WP03 tool list before implementation. Record future changes with date, owner authorization, rationale and affected gates.
