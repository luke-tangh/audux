# Data, backup, and security

[User guide](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/user-guide/data-and-security.md)

Audux treats the database and application-generated content as user data. Automated tests must use
temporary directories and must never target a real `~/.audux/`.

## Data directory

Lite defaults to `~/.audux/`. You can set `AUDUX_DATA_DIR` to the full path of a dedicated
directory before launch. Existing files stay in place. Use the same setting for Lite, `--stop`
and `--mcp`. Avoid pointing it at your home directory or media folder because Lite restricts
access to its data directory.

```text
~/.audux/
├── database.sqlite
├── browser-lite.lock
├── covers/
├── logs/
├── exports/
├── backups/
├── archive-imports/
├── components/
├── models/
└── local_api_token
```

- `database.sqlite` stores library records, settings, transcripts, tasks, and audit state.
- Lite stores theme, language, sidebar state, list density, activity button position, volume,
  playback speed, and the queue in the SQLite `settings` table. These follow your library across
  ports and browsers. The queue stores up to 500 entries with the recording ID and media version for
  each occurrence. Restore skips replacements and resumes paused. Older queues without versions
  and preferences saved in older versions’ browser storage do not migrate automatically.
- `browser-lite.lock` identifies the running Lite server. The OS releases the lock when the
  process exits. Leave the file in place, especially while the server is running.
- `covers/`, `logs/`, `exports/`, and `backups/` contain generated covers, logs, exports, and
  snapshots.
- Old installations may contain `components/` and `models/`. Lite 2.0 leaves them intact for rollback.
- `local_api_token` is a backend-generated random secret. Never log, commit, or copy it into a
  fixture.

Audux leaves original audio in the selected folders unchanged. During transcription it creates
a private, read-only copy in the system temporary directory, then removes the copy after success,
failure or cancellation. A forced process exit can leave temporary files behind.

Lite opens file dialogs on the computer running Audux. Only the selected path is returned to
the local page. Choosing a file does not upload it. Selecting **Check for updates** requests
public release metadata from `api.github.com`. This request excludes library contents, local
paths and API tokens. Lite compares versions and matches platform archives locally.

## Stable schema policy

Use a separate `AUDUX_DATA_DIR` for this development build. Keep older data with its original application.
Startup can initialize an empty database. If user tables exist, Audux checks for a single valid
`app_schema` marker at v11 before creating tables or writing. A missing, invalid or incompatible
marker blocks startup. This version check cannot rule out other corruption. Snapshot validation
also runs SQLite `PRAGMA quick_check`.

A future stable schema change must ship an explicit forward migration, verified pre-update
snapshot, failure rollback, and regression tests. Without a migration path, Audux continues to
reject safely. Keep a recoverable copy and use a separate test data directory when validating a new
build. Failure to open an unsupported schema is never permission to delete or rebuild user data.

## Database snapshots and restore

Settings > Maintenance > Database backup and restore can create, name, validate, and delete managed
snapshots. Restore preflight checks:

- SQLite integrity and the current schema;
- available disk space;
- active tasks or pending-approval organization runs that would be interrupted.

Preflight also shows how many unfinished AI, Agent and organization jobs are in the selected
snapshot. Before switching databases, Lite prepares a private copy, cancels queued, running
or canceling jobs in it, discards unsubmitted batches and unused transcription, analysis and organization confirmations,
and clears remote ASR and LLM consent. Lite verifies the copy before making it active. Review the provider settings and grant permission again
before starting new remote work. Completed history and proposals awaiting review remain.
A canceled job for a superseded recording does not mark the replacement as canceled.
An ordinary restart or rollback to the safety copy does not perform this cancellation.

Database snapshots exclude cover images. If a managed custom cover has been removed since the
snapshot, Lite clears its missing reference at startup. Scan again to extract an embedded cover
or upload the custom image again.

**Keep snapshots private.** Each is a full SQLite copy, including provider settings that may
contain API keys, local paths, transcripts and conversation history. Do not attach one to a
support request. For disaster recovery, stop Lite and MCP and separately protect the entire
configured data directory and original media roots. Audio, caches and exports are outside SQLite.

Select **Validate**, then **Restore**. The snapshot must match its recorded digest and the
copy checked during preflight. New snapshots store all committed changes in one SQLite file.
Restore and rollback verify the temporary copy used for the switch. If the digest differs
or the snapshot has an outstanding WAL or rollback journal, keep the original and its
companion files together and verify the backup before trying again.

Audux creates a safety snapshot and saves the request.
You can cancel before restart. Choose **Quit Audux**, wait for shutdown and restart with the
same data directory. Check the result under **Maintenance**. Closing a tab cannot apply a restore.

Space checks for restores and updates include committed WAL pages. At restart, Lite checks
space for the safety copy and temporary database again. If space is insufficient, Lite keeps
the current database and existing safety copy.

At restart an incompatible live schema preserves the library and pending request. Audux refreshes
the safety copy before switching so it includes changes since scheduling. If the target fails
to initialize, Audux attempts rollback. After an interruption it resumes from the recorded phase.
See [restore troubleshooting](troubleshooting.md#restore-was-interrupted) before changing files.

In Lite, **Create pre-update snapshot** checks for active work, pending restores and available
disk space before creating and verifying a database snapshot in `backups/`. You still need to
[verify the ZIP and update manually](getting-started.md#update-lite-manually).

## Portable archives and diagnostics

Relative locators in v5 encode percent signs, colons and backslashes within names as
`%25`, `%3A` and `%5C`. The original filename is stored separately. Locators distinguish
sources before relinking and cannot be used to open files.

Archive format `audux-archive` v5 has a versioned manifest and SHA-256 checks. It includes metadata,
tags, playlists, saved views, transcript revisions, chapters, quality issues, and required agent
audit records. Import always starts with dry-run, accepts only the current schema, and writes
transactionally only into an empty library. Imported audio is marked missing until safely relinked.

Export and import both limit the ZIP to **64 MiB** and the combined expanded size of
`manifest.json` and `data.json` to **64 MiB**. A small compressed file can exceed the second
limit. On HTTP 413 (`archive.too_large`), use a private database snapshot for backup.

Export reads all tables from one database snapshot. Preflight rejects a current transcript
whose media version differs from the recording. Historical revisions may refer to older versions.
The archive excludes dispatch settings from organization options, transcription plans and
transcript configuration. It omits original audio, provider settings, the local token file and absolute media
location fields. It retains filenames, relative paths, metadata, transcripts, Agent prompts,
responses and audit data. Free text can contain paths or secrets. **An archive is private data.**
Protect downloaded copies, `exports/archives/` and dry-run files under `archive-imports/`.
A blocked dry run leaves no new archive copy. An eligible preview expires after 24 hours.
Later dry runs attempt to clear expired copies. If cleanup fails after import, the data has
already been committed. No second import is needed. Repeating the same confirmation returns
the last committed result and retries cleanup.

On import, in-progress transcription and analysis flags reflect available results. Interrupted
Agent and organization runs become failed and pending operation approvals are canceled.
Follow the [migration steps](workflows.md#move-a-library-using-a-portable-archive) to relink audio.

Diagnostics use an allowlist of version, platform, selected settings, task counts and integrity
results. They omit logs, transcripts and credential fields. Inspect the bundle before sharing it.

## Local API

The standalone backend defaults to `127.0.0.1:8765`. Lite uses a dynamic loopback
port. Security controls are:

1. Cross-origin requests are disabled by default. Lite uses the same origin as its API.
   Browser development origins must be explicitly listed in `AUDUX_ALLOWED_ORIGINS`.
2. `POST`, `PUT`, `PATCH`, and `DELETE` require `X-Audux-Client: audux`.
3. Except for `/health`, `/auth/token`, and API documentation, requests require `X-Audux-Token`.
4. Browser media, image, and download elements that cannot attach headers use
   `?access_token=<token>`.
5. Request bodies are capped at 70 MiB, with a stricter 10 MiB bounded read for cover uploads;
   public request fields also have domain-specific length limits.

The frontend obtains and attaches the token only through
[`frontend/src/api.ts`](../../../frontend/src/api.ts). For manual development debugging:

```bash
curl http://127.0.0.1:8765/auth/token \
  -H "X-Audux-Client: audux"

curl http://127.0.0.1:8765/library-roots \
  -H "X-Audux-Token: <token>"
```

Mutations also need `X-Audux-Client: audux`. For browser development, set an exact comma-separated
allowlist such as `AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173`. Arbitrary localhost ports are not
trusted. `AUDUX_ALLOW_ALL_CORS=1` is for temporary development only; never use it in normal
operation or a release, and never weaken token, origin, CSP, or client header checks to solve a
development problem.

If the token file cannot be read, created, or restricted to the current user, the backend refuses
to start instead of falling back to an unstable temporary token. Fix ownership, permissions, or
disk problems under `~/.audux/` first.

## Provider and agent boundaries

- Audux disables ONNX Runtime telemetry before loading the bundled local VAD;
  no uploader, telemetry event, or persistent device identifier is initialized.
- Remote ASR receives full audio or chunks; remote LLMs receive relevant metadata and transcripts.
- Non-loopback endpoints are rejected until explicitly allowed.
- The backend resolves and freezes agent scope; prompts do not control authorization. Transcript
  text and model output are untrusted inputs.
- MCP is read-only. Built-in low-risk writes require an exact plan, one-time approval, and a
  transaction.
- Agents cannot delete files, restore databases, modify providers, or access arbitrary paths,
  networks, shells, logs, or credentials.
