# Revenue Intelligence Agent Lab

SemantiQ Weave’s standalone proof of concept helps revenue cycle analysts investigate MRI claims denied for authorization reasons. It will link claims to original evidence, quantify potential exposure and recommend a next step for human review.

## Explore the demo

- [Watch the narrated demo](https://raw.githubusercontent.com/umasadi2026/RIA_Lab_Demo/main/docs/project%20reports/SemantiQ_07_Claims_Demo_Narrated_V1.5.mp4) (MP4, 3 min 27 sec) — Follow a denied claim from investigation through human review.
- [Read the final project report](docs/project%20reports/SemantiQ_10_Project_Report_V1.0.pdf) (PDF, 9 pages) — Explore the synthetic data, agent workflow, development decisions and test results.
- [View the sample corrected claim](docs/project%20reports/SemantiQ_08_CLM-001_Simulated_Correction.pdf) (PDF, 1 page) — Compare the original claim with the simulated correction. Nothing was submitted to a payer.

## Business question

The business question is whether selective AI improves evidence completeness, accuracy or analyst effort enough to justify its cost. Compare manual review, fixed automation, automation with document extraction and coordinated agents on identical inputs. Exposure does not establish collections or ROI.

## Scope

The frozen V1.0 synthetic set covers ten patients, encounters, claims and remittances each, eight structured authorization records, five PDFs and two registries for mappings and fictional rules. Cases cover structured approvals (3), PDF-only evidence (3), conflicts (2) and paid claims (2). No live integrations, transactions or autonomous submissions are in scope.

## Lessons learned

Consult [Lessons learned](docs/LESSONS_LEARNED.md) when planning the next milestone. During routine documentation updates, append any new reusable lesson from a decision, failure or retest. No separate review or entry is needed when nothing new was learned.

## Run the synthetic demo on another Windows computer

The repository includes the nine frozen V1.0 inputs. The names, dates of birth, membership identifiers and payer letters are fictional. Never substitute real patient records. Each launch creates a new local session. Previous investigations, private evaluation material and credentials are intentionally excluded. No API key is required.

Use Windows x64 with Python 3.14.11, Git for Windows, Xpdf 4.06 and Node.js with npm (tested toolchain Node 26.15.1 and npm 11.21.3). From the parent folder in PowerShell, run the following commands, stopping if any command fails.

```powershell
git clone https://github.com/umasadi2026/RIA_Lab_Demo.git
Set-Location RIA_Lab_Demo
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements-win-amd64-py314.lock
New-Item -ItemType Directory -Force runtime | Out-Null
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -B -c "from backend.agents.a05_runtime import _pins; _pins(); print('All nine source hashes verified')"
.\.venv\Scripts\python.exe -B -m frontend.demo
```

Open [the local workbench](http://127.0.0.1:8130/) after the server starts. Expect eight unstarted and two already-paid cases. Press Ctrl+C in PowerShell to stop. Document-dependent cases may pause for human review. The demo does not run live AI extraction, send claims or make payments.

## Environment and source checks

Open PowerShell in the existing RIA_Lab_Demo root. Verify the local tools without activating the environment.

```powershell
git status -sb
.\.venv\Scripts\python.exe --version
node --version
npm.cmd --version
git --version
```

Leave the tracked environment template blank. The checks below help diagnose a missing PDF reader or a source mismatch.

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

The [original manifest](docs/TEST_RESULTS.md#wp02-baseline) lists the nine included files and their SHA-256 hashes. If a hash differs, stop and check a fresh clone. Do not edit or regenerate the sources.

## Planned stack

- **backend/** — Python, FastAPI, Pydantic, LangGraph and selective OpenAI calls.
- **frontend/** — React, TypeScript, Vite, Tailwind CSS and shadcn/ui.
- **data/** — read-only SQLite, PDFs via Xpdf 4.06 in WP03 and JSON registries.
- **runtime/** — separate local SQLite checkpoints and activity history.
- **tests/** — pytest for tools, independent agents and integration.

Read [agent instructions](AGENTS.md), [plan](docs/MASTER_IMPLEMENTATION_PLAN.md), [progress](docs/BUILD_PROGRESS.md), [decisions](docs/ARCHITECTURE_DECISIONS.md) and [results](docs/TEST_RESULTS.md) before contributing.
