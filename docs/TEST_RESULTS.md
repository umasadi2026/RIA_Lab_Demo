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

## WP03A — 2026-12-25

The sandbox blocked the Python version probe. The approved external run of `.venv\Scripts\python.exe -B -m unittest discover -s tests/unit -v` passed 13/13 with zero failures, errors or skips. Eleven independent fixture tests covered retrieval, provenance, nullable references, invalid and absent IDs, injection, denied paths, simulated junctions, missing files, corruption and write protection. Two smoke tests resolved the frozen paths and checked one claim identity and source key. All nine SHA-256 values matched the WP02 baseline before and after testing. No API calls or spend. Detailed local record in runtime/reports/WP03A_Validation.md.

### WP03A owner acceptance

Owner reported three manual passes for get_claim. CLM-002 retrieved successfully, CLM-999 returned not_found and INVALID returned invalid_input. WP03A approved.

## WP03B — 2026-12-25

The sandbox denied access to the base interpreter before test discovery. The authorized external retry ran the same unittest command as WP03A. All 24 tests passed (13 regressions, 10 new fixture tests and one read-only smoke test covering all five new tools). Zero failures, errors or skips. Fixtures covered primary-key ordering, per-row provenance, NULL preservation, conflicting candidates, correspondence filtering, invalid and missing IDs, injection and source failures. All nine SHA-256 hashes matched the baseline before and after. API spend $0.00. Local report in runtime/reports/WP03_B_ImplementationValidation_V1.0.md.

### WP03B owner acceptance

The owner confirmed successful manual checks of get_patient, get_encounter, get_remittance, get_authorization and find_documents and approved WP03B after 24 automated passes.

## WP03C — 2026-12-25

The restricted interpreter probe failed before discovery. The approved external interpreter ran 41 tests successfully with no failures, errors or skips. The 24 regressions and 17 new tests covered page order, blank pages, document identity, controlled errors, registry fidelity and exact integer cents. Encryption detection used a synthetic marker and access denial was simulated. Xpdf 4.06 extracted all five frozen PDFs. All nine source hashes matched before and after. No API calls or costs. Local report in runtime/reports/WP03_C_ImplementationValidation_V1.0.md.

### WP03 owner acceptance

Owner approved WP03A–C and reported 12/12 successful manual invocations in total. The earlier claim and structured checks are recorded above. The remaining checks covered PDF extraction, BR05 retrieval, exposure calculation and missing financial input handling.

## WP03D — 2026-12-25

Sandbox interpreter startup failed before discovery. The approved external retry passed all 41 tests in 0.517 seconds with no failures, errors or skips. A separate read-only comparison verified all ten claim chains, eight authorization rows, four correspondence rows, five original pages and nine registered rules. All ten exposure calculations matched the registry formula. Nulls, empty lookups and opposing statuses survived retrieval. All nine baseline hashes matched before and after. No API usage or spend.

Xpdf 4.06 was available. Encryption-marker and junction checks used simulations. See [setup](../README.md#pdf-runtime-and-tool-checks) and local runtime/reports/WP03_D_FinalValidation_V1.0.md. Results cover only the nine owner-specified tools.

## WP03E — 2026-12-25

Sandbox Python startup was denied before discovery. The authorized retry passed 54/54. After adding mixed-candidate safeguards and a test for competing references, 55/55 passed (41 prior tests and 14 WP03E fixtures). No failures, errors or skips. Read-only checks on all ten claims verified result states and mandatory approval without private comparisons. All nine source hashes matched before and after. Active-case suppression cannot be verified from these inputs. No API calls or cost. See runtime/reports/WP03_E_ImplementationValidation_V1.0.md locally.

## WP03 final acceptance — 2026-12-25

The owner confirmed five WP03E manual passes, bringing the total to 17/17 including the earlier 12.

| Owner check | Observed result |
|---|---|
| Authorization without reviewed evidence | incomplete |
| AUTHORIZATION denial definition | BR01 retrieved |
| Recovery without reviewed evidence | clarification_required |
| Authorization with manually reviewed evidence | valid |
| Recovery with reviewed evidence | supported, human approval required |

The sandbox blocked interpreter startup before discovery. The approved external retry ran all 55 tests in 0.560 seconds with zero failures, errors or skips. All nine SHA-256 values matched the WP02 manifest before and after. Xpdf 4.06 was available. API spend was $0.00.

Duplicate-investigation suppression remains unverified because active-case state is unavailable. Transcription checks cannot establish semantic correctness or authenticate reviewers. Validate interpretation against original pages during A04 acceptance in WP07. Evidence package assembly is deferred until after WP04 and required before WP08 acceptance. Human approval remains mandatory for mock corrections.

## WP04 planning review — 2026-12-25

Verified WP03 checkpoint `208fcb5` on main. The sandbox denied Python startup. An authorized read-only retry confirmed Python 3.14.11, SQLite 3.50.4 and unittest. Pydantic and pytest were absent. No WP04 implementation tests or Golden Set runs were performed. The WP03 counts above are historical. No project API usage or cost.

## WP04A — 2026-12-25

Sandbox startup failed before pip could run. The authorized external retry verified the project .venv, Python 3.14.11 and compatible Windows wheels. Pydantic 2.14.4 imported from .venv and pip check passed. All 16 independent synthetic contract tests passed. Repeated discovery patterns selected only the 13 claim tests in the first regression invocation. The remaining three modules passed 42/42 separately. Total 55/55 regressions, zero failures, errors or skips. Nine frozen SHA-256 hashes matched before and after. No model calls or spend. Owner manual results pending. See runtime/reports/WP04_A_ImplementationValidation_V1.0.md locally.

### WP04A owner acceptance

Owner confirmed Pydantic 2.14.4 and all nine contract imports, 16/16 independent contract tests and 71/71 full tests. WP04A accepted.

## WP04B — 2026-12-25

The sandbox denied interpreter startup before discovery. Using the authorized project interpreter, 15/15 temporary-store tests passed independently, then 71/71 existing tests passed. Combined rerun passed 86/86 with no failures, errors or skips. A forced insert failure rolled back the pointer and active flag. Concurrent writers produced one committed update and one stale rejection. Two simultaneous local starts for one claim produced one row. This does not establish workflow-wide duplicate suppression.

The ignored runtime database initialized twice and contained zero investigations. All nine source hashes matched the frozen baseline before and after. No project API calls or cost. Owner acceptance pending. See runtime/reports/WP04_B_ImplementationValidation_V1.0.md locally.

### WP04B owner acceptance

Owner confirmed investigation creation and retrieval, state revision and history, and 86/86 regression passes. WP04B accepted.

## WP04C — 2026-12-25

Restricted Python startup was denied before discovery. The authorized interpreter passed 16 initial tests, then 18/18 after expanding reference and malformed-provenance checks. All 86 existing tests passed independently. The combined suite passed 104/104, with zero failures, errors or skips. Separate manual command rehearsals passed for correlated success and not_found. Owner WP04C verification remains pending.

Temporary databases preserved ordered history across connection closure and reinitialization. Injected failures blocked execution before a start commit or left an incomplete start and raised a recording error after execution. Reinitializing the working trace schema preserved WP04B compatibility. All nine frozen hashes matched before and after. No API calls or cost. See runtime/reports/WP04_C_ImplementationValidation_V1.0.md locally.

### WP04C owner acceptance

Owner confirmed parent-child invocation tracking, not-found business outcome traceability and 104/104 regression passes. WP04C accepted.

## WP04D — 2026-12-25

The sandbox denied Python startup before discovery. The approved external interpreter passed 17 initial tests, then 19/19 after adding rule-version and foreign-trace checks. All 104 prior tests passed independently. The combined run passed 123/123 with zero errors, failures or skips. Both focused owner commands passed in rehearsal. Manual acceptance remains pending.

Temporary SQLite tests used synthetic evidence, rule fixtures and controlled deterministic validation responses. The store rejected unsupported approvals and stale or mismatched reviews, retained prior decisions and conflicting snapshots, and isolated feedback. Forced failures after inserts rolled back decision and feedback writes. Trace links were checked against existing events. Joint trace writes were not tested or implemented. All nine frozen hashes matched before and after. No API usage or cost. See runtime/reports/WP04_D_ImplementationValidation_V1.0.md.

### WP04D owner acceptance

Owner confirmed human decision persistence and version binding, stale decision detection and history preservation, and 123/123 regression passes. WP04D accepted.

## WP04E — 2026-12-25

The sandbox denied interpreter startup before discovery. The authorized project interpreter passed the isolated synthetic evaluation suite 17/17 and then the 123 existing regressions. Both focused verification commands passed in rehearsal. The combined suite passed 140/140 with no failures, errors or skips. These are test counts, not agent accuracy. The critical approval fixture correctly returned FAIL for both absent and denied approval.

The registration uses only aggregate WP02 records. No private comparison, Golden Set execution, model calls or spending occurred. All nine source hashes matched the frozen manifest before and after. See runtime/reports/WP04_E_ImplementationValidation_V1.0.md locally.

### WP04E owner acceptance

Owner confirmed correct synthetic output evaluation, critical approval failure detection and 140/140 regression passes. WP04E accepted.

## WP04F — 2026-12-25

The sandbox denied interpreter startup during the environment check. The authorized external retry confirmed all five exact pins, Pydantic 2.14.4 and a clean pip check. Unit discovery passed 140/140 in 1.641 seconds. Independent integration discovery passed 5/5 in 0.383 seconds. 145 unique tests, zero failures, errors, skips or pending automated tests. Both focused verification commands and the combined command passed in rehearsal.

Four synthetic tests exercised all twelve tools across temporary stores, including review freshness, retained conflicts, technical failure and retry, isolated histories, feedback and deterministic grading. The expected governance FAIL was correctly detected. One separate read-only smoke test checked frozen locators. Reinitializing populated stores retained their histories. Nine SHA-256 hashes matched before and after. No live accuracy measurement, private comparison or API spending. Manual acceptance pending. See runtime/reports/WP04_F_IntegratedValidation_V1.0.md.

## WP04 final acceptance — 2026-12-25

Owner accepted WP04A–F and confirmed the supported and negative governance pathways, 140/140 unit tests and 5/5 integration tests. Final independent rerun passed 140 in 1.675 seconds and five in 0.367 seconds. Total 145 unique passes, zero failures, errors, skips or pending WP04 tests. The sandbox denied startup before pip check. The authorized project interpreter verified all five pins and dependency consistency. All nine source SHA-256 hashes matched.

Aggregate-only Golden Set V1.0 registration was accepted. No private cases were accessed or scored. Actual agent accuracy remains untested. API spending $0.00. Technical acceptance is complete and the Git checkpoint awaits authorization. See runtime/reports/WP04_Final_Closure_V1.0.md.

## WP05A · 2026-12-25

Sandbox interpreter probe denied before testing. Authorized project interpreter ran 7/7 synthetic A02 tests and then 147/147 unit tests (including those seven) plus 5/5 integration tests. 152 unique passes, zero failures or skips. Round trips, correlation, strict inputs, provenance, conflicts, unknown amounts and exact cents passed. Frozen hashes matched 9/9 before and after. No agent accuracy assessment. Owner review pending.

## WP05B · 2026-12-25

Owner accepted WP05A after manual verification of 7/7 contract tests, 147/147 unit and 5/5 integration tests (152 unique).

Sandbox denied the interpreter probe. Authorized project interpreter succeeded. Initial WP05B run passed 12 focused, 159 unit and 5 integration tests. After adding malformed-source and contradictory paid-status coverage, 14/14 focused, 161/161 unit and 5/5 integration passed (166 unique, no failures or skips). Two selected manual checks also passed. One frozen claim smoke check passed on both runs. All nine hashes matched before and after. No private comparison or independent acceptance. Active-case suppression remains unverified.

## WP05C · 2026-12-25

Owner accepted WP05B. Successful synthetic investigation, conflicting evidence handling and standalone CLM-002 demonstration passed alongside 161/161 unit and 5/5 integration tests (166 unique).

WP05C initially passed 10 focused tests, 161 unit and 15 integration. Expanded suite passed 11/12 focused and 16/17 integration with the same incorrect test expectation. Claim lookup handles OSError as technical_failure. Corrected the fixture to also exercise an uncaught RuntimeError as tool_exception. Final 12/12 focused, 161/161 unit and 17/17 integration (178 unique). Temporary demonstration verified eight correlated calls and two versions. Frozen SHA-256 matched 9/9 before and after. Independent acceptance pending.

## WP05D.1 · 2026-12-25

Owner accepted WP05C after runtime and trace demonstration, 161/161 unit and 17/17 integration passes (178 unique). WP05D.1 executed the ten frozen claims once each in disposable storage. All ten observations validated structurally with version 2 saved, 76 tool calls and 172 trace events. Zero technical failures or blocked executions. Nine source hashes matched before and after. Both observation artifact hashes rechecked. No scoring or private comparison.

## WP05D.2 · 2026-12-25

Environment probe failed. Python was absent from PATH and the sandbox denied the virtual environment access to base Python. No cases scored during the probe.

Authorized interpreter retry succeeded. Independent deterministic evaluation of the sealed WP05D.1 batch verified 10/10 private bindings, 2/2 observation hashes and 9/9 frozen source hashes. Rubric 1.0 returned 10 PASS, 0 PARTIAL, 0 FAIL, 0 NOT_RUN. All 120 criteria matched. Supplemental source and trace checks found no discrepancies. No agent reruns, model calls or API cost. Active-case suppression remains outside scope. Owner decision pending. Sanitized report in runtime/reports/WP05_D2_IndependentAcceptance_V1.0.md.

## WP05E · 2026-12-25

Owner accepted deterministic V1.0 A02. The sanitized independent report verified ten private bindings, 10 PASS, 0 PARTIAL, 0 FAIL and 0 NOT_RUN. All 120 applicable checks matched across ten observations with 76 tool invocations and 172 events. No private comparison was repeated at closure.

Final rerun passed 161/161 unit and 17/17 integration tests. All nine frozen source hashes, both artifact digests and 19 backend file hashes matched. API spending remained $0.00.

The evaluator checked identity, billing, lifecycle, threshold, advice, rule references and trace relationships outside dedicated scorer fields. The roster did not independently exercise the exact threshold, missing amounts or materially conflicting A02 inputs. Held-out evaluation remains pending.

## WP06A · 2026-12-25

Initial 10 focused, 171 unit and 17 integration checks passed. Added JSON origin and unexamined correspondence safeguards. Final 11/11 synthetic contract tests, 172/172 unit including those 11, and 17/17 integration passed (189 unique). No failures or skips. Verified all nine frozen hashes before and after. No A03 investigation or accuracy assessment. Owner verification pending.

## WP06B · 2026-12-25

Owner verified WP06A contracts 11/11, unit 172/172 and integration 17/17 (189 unique). Initial WP06B run passed 12 focused, 184 unit and 17 integration. After expanding upstream and early failure coverage, 14/14 focused, 186/186 unit and 17/17 integration passed (203 unique). Zero failures or skips. One standalone frozen-source demonstration completed without state writes or downstream execution. All nine frozen hashes matched before and after. No independent acceptance comparison.

## WP06B.1 · 2026-12-25

Owner verified WP06B (14 focused, 186 unit and 17 integration) and the standalone demonstration with correct provenance. Before correction, five synthetic safety tests recorded 24 failed subtests and two errors, including premature A05 advice and uncaught malformed responses. After A03-only checks, all five passed. Expanded verification passed 7/7 safety, 21/21 investigator, 193/193 unit and 17/17 integration (210 unique). No final failures or skips. Nine source hashes matched before and after. WP03 unchanged.

## WP06C · 2026-12-25

Owner accepted the register and WP06B.1 after 7/7 focused, 193/193 unit and 17/17 integration checks (210 unique). WP06C initially passed 15 focused checks. Added a concurrent writer test and strengthened correlation. Final 16/16 focused, 193/193 unit and 33/33 integration passed (226 unique, zero failures or skips). Disposable demo retrieved an identical typed result after reopening. Snapshot and detail rolled back together on an injected detail failure. A missing terminal trace prevented completed retrieval. Extraction tests used a synthetic reader boundary. All nine hashes matched before and after. Independent A03 acceptance pending.

## WP06D.1 · 2026-12-25

Owner accepted WP06C after 16/16 focused, 193/193 unit and 33/33 integration passes (226 unique) and identical result retrieval after reopening. WP06D.1 reconciled ten unique claims against frozen A02 outputs. Two paid claims required no new calls. Eight fresh A02 setups matched their frozen findings (64 calls, 144 events). Eight initial A03 executions succeeded once each (56 calls, 128 events). All eight saved results matched retrieval. No technical failures, incomplete executions or retries. Both observation digests verified and all nine frozen source hashes unchanged. Business sufficiency and semantic correctness were not scored.

## WP06E · 2026-12-25

Owner accepted initial deterministic A03 only. Preserved the WP06D.2 failure and corrected comparison above. The sanitized evaluator report confirms unchanged sealed criteria. Closure independently verified the ordered cumulative evidence in all eight version-3 snapshots, A02 agent parenting and 40 nested A03 validator calls. No private criteria were opened and no observations were rescored.

Final regression passed 193/193 unit and 33/33 integration tests (226 unique). Both original observation hashes, 22/22 backend implementation digests and 9/9 frozen source hashes matched. No critical discrepancies or API spending. Held-out performance and document interpretation remain unverified.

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

## WP06D.2 · 2026-12-25

Sandbox interpreter probe denied. Authorized retry succeeded. Verified 10 private bindings, both batch artifacts, 22 implementation files and 9 frozen sources. First evaluator pass flagged all eight applicable cases because it expected standalone version 3 evidence and immediate parent nesting for the A02 rules lookup. Preserved the failures externally. Retested against the documented cumulative snapshot and agent parent for setup, retaining validator nesting for A03. Same frozen criteria and observations, unchanged scorer. Final 8 PASS, 0 PARTIAL, 0 FAIL, 0 NOT_RUN, 80/80 criteria matched. Two correct paid exclusions, zero incorrect. Verified 56 A03 calls across 128 events separately from 64 setup calls across 144 events. No agent reruns or API spend. Initial investigation only. Owner closure pending.
