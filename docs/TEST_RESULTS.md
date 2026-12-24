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

## WP02 baseline

2026-12-24 · V1.0 · local Python standard library and PowerShell · $0 spent, zero API calls. The sandbox denied Python startup. The approved external interpreter retry succeeded. Used immutable read-only SQLite connections and an in-memory schema comparison.

The original ZIP matched SHA-256 `3345D6DF079C87C3EB73C206AC75A5177352B39624867A6A0E710CE73F985385`. Within Revenue_Intelligence_Agent_Lab_Data_Foundation_V1.0, reviewed documentation/Data_Dictionary.csv, documentation/schema.sql and all runtime configuration. No private answers appeared in the three configuration files. No CSV exports, documentation, testing assets or tools were imported.

All nine runtime files matched unique ZIP entries before copying. Exclusive copies matched the original hashes after import. Preserve these bytes unchanged.

| Runtime file | SHA-256 |
|---|---|
| business_rules.json | `11E894444E6155DD0E0EE70846C74AB73C3D2F7E5A9A1BE33EF0C24B14F3FBB8` |
| minimal_business_context.md | `594A123F8FA805402A16701EEAACF2A16FB1C042C8CA3F8B13509B0DB10E33BC` |
| semantic_mappings.json | `3798EF596498842316790E2DE91EDBA9197529D09B9F9DB0ACCFD520D3BC03CF` |
| healthcare_sources.db | `82FC639EDDCF9F2B8FB05BD747B7F49DB20FEB178B492708A00D8FE6796A4735` |
| DOC-001.pdf | `F2EED15CF86BF1874ECE60272084B1D294A9DC9E3A61C838B64515D54FCFCB45` |
| DOC-002.pdf | `8B3766184437C57D367383F30FFE8F4C95FF924B1AF88882C0BD547EA96831FC` |
| DOC-003.pdf | `99F1683316E0829C98B5E0C3604EE593A9986293BFE73E80F0E4A91104B89198` |
| DOC-004.pdf | `3020E612D4DA4D01A216E4A3011C7C64502D15A54B74C83CEFE038A888A2D05E` |
| DOC-005.pdf | `48B102C6F024E52C7597EF0D72872B0A2603FDAFF9F8E1634AB89913D1BE9F93` |

### Results

| Check | Observation |
|---|---|
| Counts, expected and actual | Patients 10/10, encounters 10/10, claims 10/10, remittances 10/10, authorization records 8/8, index rows 5/5, PDFs 5/5 |
| SQLite | integrity_check returned ok. Zero foreign key violations. Schema and indexes matched SQL. All 57 dictionary fields matched names, types and nullability. |
| Keys | All six mapped primary keys matched. No missing required values, duplicate rows or repeated full non-key payloads. |
| Relationships | All ten patient–encounter–claim–remittance chains matched identity, payer, service, facility and chronology. Both populated claim authorization references resolved. All eight authorization rows matched context and inclusive dates. |
| Evidence gaps | Three patients have no structured authorization row. Seven distinct authorization IDs span eight records. One ID has opposing statuses at the same timestamp. Preserve both by auth_record_id. Do not infer absence or select a winner. |
| Finance | All ten reconciled against dictionary amounts, adjudication, denial category and zero patient responsibility. Use integer USD cents and floor expected less paid at zero. |
| Registries | Reviewed BR01–BR09 and REL01–REL08 against the schema and context. Threshold is 50,000 cents. Four correspondence entries matched member and payer. The policy pointer resolved to the payer-wide entry. BR05 requires checking relevant indexed correspondence even with structured evidence. |
| PDFs | All five file paths matched document IDs, original bytes, PDF headers and EOF markers. Content and policy interpretation remain pending. |

### Path resolution and remaining scope

Preserve the original runtime-relative paths. Resolve semantic_mappings.json source_database from structured/healthcare_sources.db to data/sources/healthcare_sources.db. Resolve document_path_base (runtime) plus unstructured/DOC-001.pdf through DOC-005.pdf under data/documents/ by exact indexed filename. Read configuration from data/registries/ instead of runtime/configuration/. Keep application runtime/ for writable execution state only. No resolver or source edits were made.

The baseline does not establish individual outcomes. Original-page evidence review, private independent comparison and freeze approval remain pending. No additional dependency was needed for this baseline.

## WP02 Part A — independent source review

2026-12-24 · Reviewed all 10 claims against the imported database, three registries and five original single-page PDFs. Read SQLite in immutable mode and decoded the PDF page streams locally. Reconciled $12,000 billed, $8,000 expected and $1,600 paid to $6,400 potential exposure. Seven claims had structured records, four had correspondence and two conflicts require clarification. Applied BR05 even with structured matches. Claim-level evidence remains in ignored runtime storage. No private comparison, agent tests or API calls. Spend was $0. Final freeze remains pending.

## WP02 Part B

2026-12-24 · Recorded the Part A SHA-256 before comparison. WP02-B1 used a separate local evaluator to compare all six requested dimensions. 10 passed, 0 partial, 0 failed. WP02-B2 repeated the comparison with additional checks on finding categories, financial completeness and review flags. Same result. All five external testing files matched the verified original archive. All nine imported source hashes matched the WP02 baseline. No critical discrepancies. No retries, project API calls or model usage. Spend was $0.

Active-investigation state was unavailable, so duplicate suppression remains unverified. Runtime enforcement was outside this baseline review. Detailed evidence stays in ignored runtime/reports/WP02_Part_B.md.

## WP02 approved freeze — 2026-12-24

The owner approved V1.0 following the independent review. The approved aggregate was 10/10 passed, 0 partial, 0 failed, both intentional conflicts preserved and no critical discrepancies. No private answers were consulted during closure. All nine imported SHA-256 hashes matched the WP02 baseline again. That manifest defines the frozen bytes. Earlier pending review and freeze entries describe their respective stages. Duplicate suppression still requires active-investigation records. API spend was $0.00.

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
