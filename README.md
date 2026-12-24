# Revenue Intelligence Agent Lab

SemantiQ Weave’s standalone proof of concept helps revenue cycle analysts investigate MRI claims denied for authorization reasons. It will link claims to original evidence, quantify potential exposure and recommend a next step for human review.

The business question is whether selective AI improves evidence completeness, accuracy or analyst effort enough to justify its cost. Compare manual review, fixed automation, automation with document extraction and coordinated agents on identical inputs. Exposure does not establish collections or ROI.

## Scope

The planned synthetic set covers ten patients, encounters, claims and remittances each, eight structured authorization records, five PDFs and two registries for mappings and fictional rules. Cases cover structured approvals (3), PDF-only evidence (3), conflicts (2) and paid claims (2). Validation is pending. No live integrations, transactions or autonomous submissions are in scope.

## Local setup at WP01

Open PowerShell in the existing RIA_Lab_Demo root. Verify the local tools without activating the environment.

```powershell
git status -sb
.\.venv\Scripts\python.exe --version
node --version
npm.cmd --version
git --version
```

For a fresh checkout, recreate the ignored environment with `python -m venv .venv` using Python 3.14.11. Empty directories may be absent from Git. Leave the tracked template blank. No credentials, dependency installation or application startup are needed at this stage.

## Planned stack

- **backend/** — Python, FastAPI, Pydantic, LangGraph and selective OpenAI calls.
- **frontend/** — React, TypeScript, Vite, Tailwind CSS and shadcn/ui.
- **data/** — read-only SQLite, PDFs via PyMuPDF and JSON registries.
- **runtime/** — separate local SQLite checkpoints and activity history.
- **tests/** — pytest for tools, independent agents and integration.

Read [agent instructions](AGENTS.md), [plan](docs/MASTER_IMPLEMENTATION_PLAN.md), [progress](docs/BUILD_PROGRESS.md), [decisions](docs/ARCHITECTURE_DECISIONS.md) and [results](docs/TEST_RESULTS.md) before contributing.
