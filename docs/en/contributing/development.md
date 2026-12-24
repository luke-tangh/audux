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

Run Agent retrieval in a separate read snapshot. Signal active SQLite queries after cancellation
commits. Recheck status, scope and evidence before recording results and before sending them to
the provider. Retry a busy terminal write in a fresh transaction without repeating provider work.
The Agent search drill uses 100,000 recordings and one million synthetic segments. It measures
metadata and segment queries separately for a term present only in transcripts. Use
`--recordings 100` for a quick check.

Join ranked search results in SQL before counting, sorting or paging. Move a playlist member
with `PATCH /playlists/{playlist_id}/items/{item_id}/position` using a direction or a single
anchor item. The full reorder endpoint still accepts a complete permutation.

Poll `/agent/runs/{id}/status` and `/organization-runs/{id}/status` for progress. Request
`?overview=true` for an organization summary with failed targets and the first 50 proposals.
Fetch subsequent pages from `/organization-runs/{id}/proposals` with `limit` and `offset`.
The default detail response retains the full audit. The scale drill below checks the SQL
call count for 10,000 targets and a search matching all 50,000 synthetic items.

Use the same SQLite snapshot for a displayed scope or review page and its revision.
Check the revision again after taking the writer. The conversation endpoint uses
`before_message_id` to page backwards. Organization failures use `/failures` with
`limit` and `offset`. The scale drill checks the overview size for 10,000 targets on
successful, partially failed and failed runs.

Before deleting a conversation, an entire transcript, a tag or an organization run's history,
GET the target path with `/deletion-preview` appended. Supply its `revision` as `expected_revision`
in the DELETE body. Transcript deletion also requires the preview's `media_version` and
`expected_revision_id`. For `/tags/{tag_id}`, show the preview name and usage count. Even
`force=true` requires a current revision. For `/organization-runs/{run_id}`, show the attempt
number and the proposal and audit counts. Keep `confirm=true` on the DELETE request.
On 409, show the updated effects and ask the user to confirm again. Check files before taking
the writer for batch transcription and duplicate verification. Recheck database identities
in a short write transaction. Verify media and consent again before sending.

On `/library-health`, use `after_id` for missing recordings and `duplicate_offset` for duplicate
groups. Read `next_missing_id` and `next_duplicate_offset` from the response. Pass the returned
`missing_snapshot` on page changes to reuse file checks. Omit it on refresh. A missing item
with `needs_rescan` or a queue skip with reason `media_changed` requires a folder scan.
On `/library-health/tasks`, `limit` only limits history.

Send the full `confirmation` from the relink preview, including `expected_candidate_revision`,
with the selected path. Resolve aliases and verify file contents before taking the SQLite writer.
Recheck the source's absence and the destination's identity after reading. Under the writer,
check the database version and destination occupancy. Queue resolution must also finish all
file probes before updating availability.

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
uv run --locked python evals/index_writes.py
uv run --locked python evals/agent_search.py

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
not publish a release. After Squash, run the unsigned and attested builds on the same
`main` commit before tagging. The tag workflow checks both runs automatically. Topic
builds cannot qualify. Manual acceptance and endurance testing are optional.

## Working with the new storage and API contracts

Use a fresh temporary `AUDUX_DATA_DIR` for schema v11. Keep v6, v7, v8, v9 and v10 snapshots and
v1, v2, v3 and v4 archives with their original builds. The current portable export uses archive v5.

- The media version tracks content independently of location. Revision retirement, review
  updates and FTS refresh share a transaction. Claim the media version before loading the
  current revision for editing. Use `admission.py` to bind files at preview time. The worker
  hashes a private copy as it reads the original, then checks the original again before publishing.
- Read the endpoint, consent, model and credential together with `ProviderSettings.read`.
  Store the revision on the task. Keep credentials in memory and out of task and archive data.
- Use `modules/jobs/analysis.py` for input limits, metadata and revision identity. A change from
  no transcript to a new transcript also invalidates confirmation. Require a new preview.
- Search metadata once per audio. A timed citation needs all transcript terms in the same
  segment. The library list can match across segments. Run `evals/index_writes.py` to
  check the SQL count for a title hit on a recording with 10,000 segments.
- `GET /settings` returns preferences. `/settings/asr` and `/settings/llm` return
  `items` and `revision`. Send the last acknowledged `revision` as `expected_revision`
  on each save. On HTTP 409 keep the draft and reload explicitly. Credentials are write-only.
  Send `clear` or `replace` once, then use `keep`. When enabling remote access,
  confirm the exact `approved_endpoint`.
- Include `media_version` on metadata patches, position and count updates, and playback
  event creation. Metadata `changes` and `expected` must cover the same fields. Keep
  drafts on HTTP 409. A draft from a replaced recording cannot be applied to the new media.
- Include `media_version` in the JSON body when removing a recording. Creating or deleting
  a transcript requires both `media_version` and `expected_revision_id`. Send an explicit
  `null` when there is no current revision. Recheck these conditions under the writer lock.
- Accept published AI output at `POST /audio-items/{audio_id}/ai-suggestions/accept` using
  `media_version`, `task_id`, `attempt` and `kind`. Supply `expected_description` for a description
  or a subset of the suggested `tags`. The server resolves the published value again.
- Confirm `/organization-runs/preview` with `preview_fingerprint` on creation.
  Confirm the retry preview with the `fingerprint` query parameter. Retry binds the
  reviewed file, title and revision. Only the linked transcription attempt may supply a
  missing revision. Accept or apply proposals only in `awaiting_review`. A decision of
  `pending` withdraws an unapplied acceptance. Regeneration supersedes outstanding proposals
  and resets step counts. Full run details return previous suggestions in `superseded_proposals`.
  A canceled review resumes without regeneration.
- Use `POST /agent/scope-preview` with the selected scope before creating a conversation.
  Display the returned label and count. For explicit choices, compare the returned members
  with the media versions captured on selection. Send `scope_revision` as `expected_scope_revision`
  on creation. On scope changes, supply the current conversation revision as `expected_scope_revision`
  and the preview of the new scope as `next_scope_revision`. Use the displayed conversation
  revision for subsequent questions. When the conversation returns `scope_review_required=true`,
  send `confirm_scope_change=true` on run creation only after the user reviews and confirms that
  revision. On `agent.scope_changed`, keep the draft, refresh the scope and require confirmation
  again. This includes new conversations with an unchanged recording count. If the run fails
  with `agent.evidence_changed`, prompt the user to ask again.
- Execution rejects missing filter references. Pass `saved_view_id` when submitting filters from
  a saved view. In a plan, coalesce repeated requests for the same playlist membership.
  Bind existing tags to their IDs and names and check new tag names again before approval.
  Query only the cited run and audio ID pairs when verifying exported messages.
- Single analysis, organization creation and organization retry use separate 24-hour single-use
  confirmations. Obtain them with POST, including `/organization-runs/{run_id}/retry-preview`.
  Consume a confirmation in the admission transaction. For AI cancellation, send the displayed
  `retry_count` as `expected_attempt`. Respect `can_retry` on organization runs and activity rows.
- Cover writes take `media_version` and `expected_cover_revision` in the query. Send `media_version`
  in the body to add tags and in the query to remove a tag. Batch organization takes
  `media_versions` keyed by selected audio ID. Compare the versions under the writer lock.
- Chapter edits and deletions and issue updates take `expected_revision_id` and `expected_updated_at`.
  Merging requires the revision and a `chapter_versions` map of at least two distinct IDs to their
  displayed update times. Read audio ranges from the descriptor used for the identity check.
- Pass the preflight backup digest in `expected_sha256` when scheduling restore. Preserve the
  trusted manifest when validation detects a change. Safe relink passes `expected_mtime_ns`
  as a decimal string end to end.
- Read `GET /audio-items/{audio_id}/deletion-preview` or `GET /playlists/{playlist_id}/deletion-preview`
  before showing the deletion dialog. Send its `revision` as `expected_revision` in the DELETE
  body, plus `media_version` for recordings. A saved view DELETE requires `expected_name` and
  `expected_query_revision`. Tag merges require `target_tag_id`, `expected_source_name` and
  `expected_target_name`. On 409 refresh and ask for a new confirmation.
- Pass `next_missing_id` as `after_id` to `GET /library-health`. The health tab requests
  `/library-health/tasks?detail=panel` for hash results and `detail=status` for progress polling.
  Explicit checks perform duplicate discovery. The playback preference uses version 2 with
  a `media_versions` array aligned to `audio_ids`.
- For `PATCH /saved-views/{view_id}`, pair `name` with `expected_name` and `query` with
  `expected_query_revision`. Use the `query_revision` from the view the user applied.
  Move a view via `PATCH /saved-views/{view_id}/position` with `direction` (`up` or `down`)
  and `expected_neighbor_id`. On HTTP 409, refresh navigation and keep the local filters.
- Freeze Agent scope and media versions in one transaction. Verify evidence fields and
  transcript revisions before execution. A plan may edit each metadata field once per audio.
- Send `audio_id` and `media_version` to `POST /asr/preview` for a single transcription.
  Send only `task_id` for retries. Each fingerprint can be used once and expires after 24 hours.
  Include the `media_version` query parameter on `POST /audio-items/{audio_id}/analysis-preview`
  and `/audio-items/{audio_id}/file`, including range requests. Relocation also requires
  `expected_file_path` alongside `media_version` in the request body.
- Pass the displayed `review_revision` as `expected_review_revision` on proposal decisions
  and category applications. Use the new revision from a successful decision. A mismatch
  on any proposal page requires refreshing the review before another decision. If
  `title_changed` is true, allow undo and rejection but block acceptance and application.
- Send the displayed page's `result_revision` and the same filters, playlist or saved view
  to `/task-batches/preview`. The revision binds the effective filters, playlist ID and
  distinct recordings with their media versions across all matching pages. An optional
  `audio_ids` list narrows that set. While paging, also compare `page_revision`, which
  tracks display order including repeated manual playlist entries. If either revision
  changes, discard the mixed pages and reload before allowing a batch. Show the eligible
  count, up to five sample members and the destination before posting to
  `/task-batches/{batch_id}/submit`.
- For relink discovery, pass a non-null `next_offset` as the next request's `offset`.
  This cursor counts inspected files and may advance even if the page has no eligible item.
  Preview and verify the final candidate independently.
- Stage a portable import only when `can_import` is true. Keep the archive ID and fingerprint
  together. After a successful import, `cleanup_pending` indicates that the temporary file
  remains. The last import receipt is stored in the destination database for safe retries.
- The server commits up to 500 targets per page. Replay the same ID within 24 hours to resume
  unfinished pages. To review transient failures, repeat the original preview request with
  `retry_batch_id`. Only failed members with unchanged inputs and destination can be retried.
  On a 409, refresh the results and start a new review. The `batch_scopes` table stores request
  digests, expires with the batches and stays out of portable archives.
- `frontend/src/api/generated.ts` includes an OpenAPI operation map. Use it with
  `operationClient` for JSON requests.
