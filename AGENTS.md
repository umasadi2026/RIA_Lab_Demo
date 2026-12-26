# Mandatory instructions for all coding agents

These rules apply throughout this repository.

1. Read README.md and the plan, progress, architecture and results in docs/ before edits. Consult relevant approved Word references without modifying them. Identify the authorized package, step, deliverables and exit criteria. Resolve conflicts with the owner before dependent work.
2. Implement only the explicitly authorized scope. Review the simplest design and tests with the owner first. A passed gate never authorizes the next package. Obtain explicit approval before proceeding.
3. Validate and freeze existing sources before implementation. Never regenerate, repair or write to source records, original PDFs or frozen registries. Verify hashes and retain source keys, original page numbers and applicable rule references. Preserve gaps and contradictions.
4. Build and test typed deterministic tools first. Use exact arithmetic and configured rules. Never guess missing values. Restrict each agent to approved tools and typed inputs and outputs.
5. Test A02, A03, A04, A05 and A01 separately with controlled inputs and inspectable traces. Require independent source-based acceptance for every agent before any integration. Use fresh approved model tests for AI behavior. Stubs alone cannot pass those gates.
6. Use LLMs only for bounded ambiguity, extraction or explanation. No model calls in WP01–WP04. Before paid API calls obtain explicit owner approval for purpose, model, maximum calls, spend and retries. Default budget is zero. Count retries and stop at limits.
7. Never expose private acceptance answers to coding or runtime agents. Keep keys outside the workspace and agent access. Only a separate evaluator may compare results. Never copy keys into prompts, fixtures, logs, Git or reports. Git ignore rules do not restrict file reads.
8. Persist every execution attempt, including failures, retries, tool and model activity, evidence links, usage and human decisions. Redact secrets and omit private reasoning. Record actual failures and retests separately in docs/TEST_RESULTS.md. Update docs/BUILD_PROGRESS.md and record approved design changes in docs/ARCHITECTURE_DECISIONS.md.
9. Require human review for consequential recommendations. Never perform live claims or financial actions. Do not fabricate traces, success or business value.
10. Keep credentials in ignored local configuration and execution artifacts under runtime/. Check untracked and staged paths and review staged content before each authorized checkpoint. Never force-add exclusions. Obtain explicit permission for commits and publication. Stop after reporting results, limitations and gate status.

## Permanent decision and deferral register

Before starting each package or phase, read [the register](docs/DECISION_AND_DEFERRAL_REGISTER.md) alongside the authoritative plan, architecture, progress and test records. Review section E, applicable decision IDs, due and overdue deferrals, risks and unresolved dependencies. Report blockers and scope conflicts before dependent work. Ask the owner to reconcile discrepancies. A review date or planned capability grants no implementation authority.

During work, record approved decisions and amendments, new risks and limitations, and deliberate deferrals with a named trigger or milestone. Use the register's fields and lifecycle labels. Keep IDs stable, never reuse or delete them, and link each change to dated scope, implementation or validation evidence. Keep the tracked record useful without local reports. Never include private answers, detailed case evidence or sensitive runtime content.

At each acceptance gate, reconcile sections A–E, counts, approvals, closures, outstanding and overdue work, and risks carried into later packages. Preserve historical entries and supersession links in D. Require evidence and owner approval to close, exclude or resolve an item. Record the old target, rationale and new trigger for every postponement. Never silently drop, repeatedly defer without explanation or revive excluded work. Keep the master plan and architecture decisions consistent with approved register changes. Leave proposed changes visibly pending until authorized.

## Permanent execution reporting standard

Apply this standard to WP03A and every subsequent work package. At the end of each implementation, validation or troubleshooting activity, including failed or blocked attempts, save a complete Markdown report under `runtime/reports/` before responding.

Use `WP{number}_{phase}_{activity}_V{version}.md`, for example `WP03_A_ImplementationValidation_V1.0.md`. Choose an unused version for every new report or revision. Never overwrite, rename or delete earlier reports. Verify the report is ignored by Git and untracked. Keep secrets and private acceptance answers out of reports.

Each report must cover all of the following. Mark unavailable evidence or inapplicable items explicitly.

- Objective and scope
- Implementation details
- Files created and modified
- Tests executed, passed, failed and pending, including failures and retries
- Evidence and validation results
- Architectural decisions and rationale
- Discrepancies and limitations
- Governance and source integrity checks
- API usage and cost
- Recommended next steps and approval needed
- A concise register update listing new or amended decision IDs, new or amended deferral IDs, new, changed or resolved risk IDs, outstanding items due before the next package and required owner decisions. State “none” for empty categories.

Keep docs/BUILD_PROGRESS.md and docs/TEST_RESULTS.md current with concise, approved milestone summaries. Preserve failure and retest history. Keep detailed execution reports out of Git.

### Final chat response

Use at most 150 words. Follow the nine lines below in order, replace placeholders with actual results and link the saved report using a clickable workspace-relative Markdown link. Do not repeat the report.

- **Work package:** {number and phase}
- **Status:** {outcome}
- **Tests passed / failed / pending:** {counts}
- **Critical findings:** {summary}
- **Files changed:** {paths}
- **API spending:** {actual cost}
- **Ready for next step:** Yes / No
- **Detailed report:** [Execution report](runtime/reports/WP{number}_{phase}_{activity}_V{version}.md)
- **Approval required:** {decision needed}
