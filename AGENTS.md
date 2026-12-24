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
