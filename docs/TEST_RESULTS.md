# Test results

## 2026-12-24 — WP01 local verification

PowerShell in RIA_Lab_Demo on main, before initial commit. No application tests, data validation or model evaluations executed. Project API calls and spend were zero.

| Check | Observation | Result |
|---|---|---|
| git rev-parse --show-toplevel and parent check | Workspace is repository root. Parent reported no Git repository. | Pass |
| .venv Windows Python version, restricted attempt | Access denied to base interpreter | Failed |
| Same version check outside sandbox | Python 3.14.11 | Pass on retry |
| node --version | v26.15.1 | Pass |
| npm.cmd --version | 11.21.3 | Pass |
| git --version | 2.56.1.windows.2 | Pass |
| git ls-files and status | Empty index, no commits. Template contains only empty OPENAI_API_KEY and OPENAI_MODEL fields. | Pass |

### Git exclusion checks

Used `git check-ignore -v` on representative paths without creating files. Verified .env, .env.local, .env.production, PEM and key files, .venv, Python and pytest caches, node_modules, dist, runtime databases, logs, private/, private_acceptance/, tests/private/, ground_truth/, data/sources/, data/documents/ and ZIP archives. The root .env.example is explicitly allowed.

**Initial failure** — `git check-ignore -- credentials.json local.sqlite3 private_answers.json` returned 1. Git initially allowed these hypothetical filenames and the three Word references.

**Checkpoint retest** — After updating .gitignore, all 38 representative paths were ignored, including the three local Word files. A preliminary PowerShell pipeline added carriage returns to path names, so the definitive check passed paths directly to Git. SHA-256 hashes of the Word files matched before and after preparation.

The index remained empty. The candidate review found only the blank template, ignore rules and six Markdown files. `git diff --check` passed. Individual no-index checks against an empty file found no whitespace errors in the untracked candidates. Git reported Windows line-ending conversion warnings. Inspect staged content again after staging is authorized.

## Future run record

Append one record per attempt. Link retests to the original failure and retain both. Use sanitized references only.

| Field | Required entry |
|---|---|
| Identity | Date, package, revision, test ID, run and parent task IDs |
| Scope | Tool, independent agent, workflow, API, browser or business comparison |
| Conditions | Environment, source hashes, input reference, model or stub, approved limits |
| Method | Reproduction steps, public criterion, separate evaluator reference |
| Observation | Actual result, row/page evidence, trace and checkpoint references |
| Cost | Duration, calls, tokens, retries and actual spend where available |
| Verdict | Pass, fail, blocked or skipped with reason and gate impact |
| Follow-up | Actual error, defect owner, correction, retest ID, limitations and reviewer decision |
