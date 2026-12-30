# Minimal Business Context
Version 1.0

## Business scope
The lab investigates initial authorization-related denials for synthetic outpatient MRI claims. One fictional health system, payer (PAY-001), plan (PLAN-001), facility (FAC-001) and procedure (MRI-BRAIN-WO) are in scope. The procedure identifier is synthetic, not a clinical billing code. The exercise is not medical advice or a production reimbursement process.

## Claim lifecycle
Patient registration establishes identity and coverage context. The encounter records the performed service. Billing submits an original claim, and the payer adjudicates it. A remittance records the initial decision and payment. A denial means an adverse adjudication, not merely a front-end rejection. No claim is closed or paid again in this initial fixture.

## Authorization and evidence
Prior authorization records or payer correspondence may support an approval. A missing structured record does not prove absence of authorization. Identify relevant patient correspondence through member and payer; inspect its content when needed, including possible conflicting notices. Validate the member, payer, plan, procedure, facility and inclusive date validity. Preserve conflicting evidence and uncertainty. Authorization alone does not guarantee payment.

## Financial interpretation
All amounts are integer USD cents. Exposure = max(0, expected payer payment minus actual initial payment). Gross charge is not recoverable revenue. Expected payment is a synthetic estimate, not a final allowed amount or guarantee. No patient cost share is assumed in this fixture. Paid claims require no investigation.

## Investigation controls
Use BR01–BR09 from the business rule registry and the fictional payer policy POL-001. Investigate eligible unresolved authorization-related denials with exposure of at least 50000 cents. Do not duplicate existing active cases. If sufficient verified evidence supports omission of an authorization reference, recommend mock correction subject to review. Unresolved conflicts or missing material fields require clarification.

## Evidence and state
Every material finding should include source table and primary key, or document ID, one-based page number and exact excerpt. Never invent authorization values or alter source data. Investigation state, tasks, A2A messages and tool results belong in a separate writable store, not the source database. Only prepare a mock corrected claim after authorized human approval. Do not submit externally.

## Runtime boundary
The agent-facing materials are restricted to runtime/structured, runtime/unstructured, runtime/configuration and this context. Do not expose private test truth, scenario master, generation scripts, validation reports or owner documentation. No scenario labels are present in the source database. Tools should use read-only queries, an allowlisted local PDF repository and the minimum evidence needed.
