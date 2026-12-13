# Development and testing

[Development and contribution](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/contributing/development.md)

Audux Lite serves the React UI and FastAPI from a single local process. Keep API schemas,
shared TypeScript types, implementation and tests in sync across both layers.

## Repository layers

| Path | Responsibility |
| --- | --- |
| `frontend/src/` | React UI, hooks, shared types, and HTTP through `api.ts` |
| `frontend/tests/visual/` | Playwright workflows, accessibility, and screenshots |
| `backend/app/routes/` | Thin HTTP request/response layer |
| `backend/app/modules/` | Transcription admission, scoped retrieval, and transactional search indexing |
| `backend/app/services/` | Reusable business logic and security boundaries |
| `backend/app/worker_supervisor.py` and `task_runtime.py` | Worker lifecycle, conditional state transitions and blocking calls |
| `backend/app/tasks.py`, `agent_tasks.py` and `organization_tasks.py` | AI and transcription jobs, Agent runs and organization stages |
| `backend/app/provider_runtime.py` | Model adapters, endpoint consent, capabilities and cancellation |
| `backend/tests/` | pytest unit and API integration tests |
| `backend/run_browser_lite.py` | Loopback listener, browser launch, shutdown and MCP |
| `backend/build_browser_lite.py` | Lite executable and ZIP packaging |

## Background work and large libraries

Keep model calls outside database transactions. Each blocking batch owns its session. Before
publishing output, check that the job is still running and its input revision is current.
Commit the result, index changes and final state together. Keep cancellation requests intact
until the worker acknowledges them. A canceled transcription retry can leave an earlier
revision available. Use `has_current_transcript()` for content filters and task status for progress.

Join ranked search results in SQL before counting, sorting or paging. Move a playlist member
with `PATCH /playlists/{playlist_id}/items/{item_id}/position` using a direction or a single
anchor item. The full reorder endpoint still accepts a complete permutation.

Poll `/agent/runs/{id}/status` and `/organization-runs/{id}/status` for progress. Request
`?overview=true` for an organization summary with failed targets and the first 50 proposals.
Fetch subsequent pages from `/organization-runs/{id}/proposals` with `limit` and `offset`.
The default detail response retains the full audit. The scale drill below checks the SQL
call count for 10,000 targets and a search matching all 50,000 synthetic items.

## Install dependencies

```bash
# Repository root: backend and test dependencies
uv sync --locked --group test

# Frontend
cd frontend
npm ci
```

Set `UV_CACHE_DIR=/tmp/audux-uv-cache` for uv commands in a managed environment with a read-only
default cache. Do not install the larger PyInstaller environments for unrelated changes.

## Development servers

```bash
# Backend; defaults to 127.0.0.1:8765
AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173 \
  uv run --locked python backend/run.py

# Frontend; defaults to 127.0.0.1:5173
cd frontend
npm run dev
```

Use separate terminals for Vite and FastAPI. The development client expects port 8765.
For API-only tests, set `AUDUX_API_PORT=0` to select a free port and print the address.
Only allow the exact Vite origin in `AUDUX_ALLOWED_ORIGINS`. For the packaged workflow,
run `npm run build` and `npm run preview` from `frontend/`. Lite uses the page origin in
`src/api.ts` and needs no CORS override.

After changing FastAPI request models, responses, or audio list parameters, run
`uv run --locked python backend/generate_api_types.py` at the repository root and commit
`frontend/src/api/generated.ts`. The UI refines these contracts in `frontend/src/types.ts`.
CI checks the generated file against the local OpenAPI document.

## Backend validation

Run from `backend/`:

```bash
uv audit --locked --preview-features audit-command
uv run --locked --group test ruff check app tests *.py
uv run --locked python generate_api_types.py --check
uv run --locked python evals/v0_6/run_proposal_eval.py
uv run --locked python evals/v0_7/run_retrieval_eval.py
uv run --locked python evals/v0_7/scale_drill.py

uv run --locked --group test mypy \
  app/worker_supervisor.py app/task_runtime.py app/provider_runtime.py app/db.py app/modules

uv run --locked --group test python -m pytest tests

uv run --locked --group test python -m pytest tests \
  --cov=app --cov-branch \
  --cov-report=term-missing:skip-covered --cov-report=xml \
  --cov-fail-under=70

uv run --locked --group test coverage report --include='app/task_handlers.py' --fail-under=70
uv run --locked --group test coverage report --include='app/provider_runtime.py' --fail-under=70
uv run --locked --group test coverage report --include='app/task_heartbeat.py' --fail-under=60
uv run --locked --group test coverage report --include='app/tasks.py' --fail-under=60
uv run --locked --group test coverage report --include='app/agent_tasks.py' --fail-under=65
uv run --locked --group test coverage report --include='app/organization_tasks.py' --fail-under=55
uv run --locked --group test coverage report --include='app/worker_supervisor.py' --fail-under=90
```

The focused coverage gate protects task execution, heartbeat, supervision, and long-running
organization/agent workflows from being hidden by the repository-wide average.

Test infrastructure sets `AUDUX_DATA_DIR` to a process-wide temporary directory before collection.
API tests reuse `tests.api_test_support` and must not bypass temporary database, media-root, cover,
log, or token isolation. Application imports only resolve runtime paths; directory creation occurs
during application startup.

## Frontend validation

Run from `frontend/`:

```bash
npm audit
npm test
npm run test:coverage
npm run typecheck
npm run build
```

Deterministic logic tests are colocated `*.test.ts(x)` Vitest files. Significant UI, responsive
layout, keyboard focus, or accessibility changes also require:

```bash
npx playwright install --only-shell chromium
npm run test:visual
```

Visual tests mock the local API by default. Failure artifacts must not contain real tokens, API
keys, user media, or databases.

## Validation by change type

| Change | Minimum validation |
| --- | --- |
| Backend | Focused pytest, then complete backend branch coverage |
| Frontend logic | Focused Vitest, `npm test`, typecheck, and build |
| Frontend styles | Typecheck and build; Playwright for significant layout |
| API contract | Backend tests plus frontend Vitest, typecheck, and build |
| Database, tasks, security, paths, or tokens | Focused regression plus complete backend coverage |
| Packaging and releases | [Build Lite](building.md) on each target system and validate the ZIP |

Run `git diff --check`. Keep `frontend/node_modules/`, `frontend/dist-lite/` and PyInstaller
`build/` and `dist/` outputs out of commits.

## Submit a change

1. Fetch `origin`, fast-forward `main`, and create a short-lived branch for one change.
   Keep commits focused and review `git diff --cached` and `git diff --cached --check`.
2. Run the relevant checks above with temporary data. From the root run
   `uv run --locked --group test python -m pytest scripts` and, after staging,
   `python3 scripts/check_private_keys.py`. CI checks indexed filenames and PEM private key
   headers. Review the diff for other secrets. Run the [documentation tests](../../../backend/tests/test_documentation.py)
   with `uv run --locked --group test python -m pytest backend/tests/test_documentation.py`.
3. Open a PR targeting `main`. Describe the change, tests, skipped platforms, risks, and recovery
   plan. Keep credentials, local paths and library data out of logs and screenshots.
4. Keep the branch up to date and resolve all review threads. The five required GitHub Actions
   checks cover backend tests and retrieval, frontend checks and build, Chromium visual and
   accessibility tests, and Lite tests on Windows and macOS. Fix failures on the PR branch.
5. GitHub permits **Squash only**, including auto-merge. A PR is required. The current single-maintainer
   policy requires zero approving reviews. Required checks, resolved threads, linear history and
   the ban on force pushes and branch deletion also apply to admins. GitHub deletes merged
   head branches automatically. After merging, fast-forward local `main`.
   Run `python scripts/clean_local_branches.py` to preview branches with a verified merged PR.
   Use `--delete` only for branches you intend to remove.

For a new version, follow the [release checklist](release-checklist.md). Merging a PR does
not publish a release. After Squash, run both manual builds and record three-platform
acceptance on the same `main` commit before tagging. Topic builds cannot qualify.
