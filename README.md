# Revenue Intelligence Agent Lab

SemantiQ Weave’s standalone proof of concept helps revenue cycle analysts investigate MRI claims denied for authorization reasons. It will link claims to original evidence, quantify potential exposure and recommend a next step for human review.

The business question is whether selective AI improves evidence completeness, accuracy or analyst effort enough to justify its cost. Compare manual review, fixed automation, automation with document extraction and coordinated agents on identical inputs. Exposure does not establish collections or ROI.

## Scope

The frozen V1.0 synthetic set covers ten patients, encounters, claims and remittances each, eight structured authorization records, five PDFs and two registries for mappings and fictional rules. Cases cover structured approvals (3), PDF-only evidence (3), conflicts (2) and paid claims (2). No live integrations, transactions or autonomous submissions are in scope.

## Lessons learned

Consult [Lessons learned](docs/LESSONS_LEARNED.md) when planning the next milestone. During routine documentation updates, append any new reusable lesson from a decision, failure or retest. No separate review or entry is needed when nothing new was learned.

## Local setup through WP03

Open PowerShell in the existing RIA_Lab_Demo root. Verify the local tools without activating the environment.

```powershell
git status -sb
.\.venv\Scripts\python.exe --version
node --version
npm.cmd --version
git --version
```

For a fresh checkout, recreate the ignored environment with `python -m venv .venv` using Python 3.14.11. Empty directories may be absent from Git. Leave the tracked template blank. No credentials, dependency installation or application startup are needed at this stage.

### PDF runtime and tool checks

WP03 requires the external Xpdf 4.06 `pdftotext.exe` for PDF extraction and the full test suite. It is separate from Python. Check the approved Git for Windows installation under `%ProgramFiles%\Git\ucrt64\bin` first, then `mingw64\bin` under the same Git directory. If neither copy exists, make an approved Xpdf 4.06 binary and its supporting files available via a trusted PATH directory and reopen PowerShell. Obtain approval before installing software. The tool selects the first available executable and does not enforce its version.

From the project root, verify the resolved path and version before testing. Expect Xpdf 4.06. A missing executable produces `reader_unavailable`. A missing PDF or index has a separate error.

```powershell
$reader = .\.venv\Scripts\python.exe -B -c "from backend.tools.documents import _reader; print(_reader() or '')"
if (-not $reader) { throw 'Xpdf pdftotext unavailable' }
$reader
& $reader -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests/unit -v
```

The smoke tests also require the nine local files from the [WP02 manifest](docs/TEST_RESULTS.md#wp02-baseline). Verify the approved copies under data/sources, data/documents and data/registries. Git excludes them.

## Planned stack

- **backend/** — Python, FastAPI, Pydantic, LangGraph and selective OpenAI calls.
- **frontend/** — React, TypeScript, Vite, Tailwind CSS and shadcn/ui.
- **data/** — read-only SQLite, PDFs via Xpdf 4.06 in WP03 and JSON registries.
- **runtime/** — separate local SQLite checkpoints and activity history.
- **tests/** — pytest for tools, independent agents and integration.

Read [agent instructions](AGENTS.md), [plan](docs/MASTER_IMPLEMENTATION_PLAN.md), [progress](docs/BUILD_PROGRESS.md), [decisions](docs/ARCHITECTURE_DECISIONS.md) and [results](docs/TEST_RESULTS.md) before contributing.
