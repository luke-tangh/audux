# Stability and compatibility contract

[Reference and stability](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/reference/compatibility.md)

This page covers the unreleased Audux Lite `2.0.0` candidate. The major version change
from `1.0.0`, the only published release, accounts for the breaking changes described below.
After `2.0.0` ships, breaking changes to its public contract will require another major version.

## Supported platforms

The desktop app and its update service are retired. [Switch to Lite manually](../user-guide/getting-started.md#switch-from-the-desktop-app-to-lite).
Each platform builds one Lite ZIP natively. Use a current browser.

| Platform | Target | ZIP suffix |
| --- | --- | --- |
| Linux | x86_64 | `x86_64-unknown-linux-gnu.zip` |
| Windows 10/11 | x86_64 | `x86_64-pc-windows-msvc.zip` |
| macOS 14+ | Apple Silicon | `aarch64-apple-darwin.zip` |

Windows builds lack Authenticode signatures. macOS builds lack Developer ID signing and
notarization. Follow the [manual update guide](../user-guide/getting-started.md#update-lite-manually)
and verify the ZIP checksum before replacing Lite. Historical releases retain their original assets.

## Data and formats

- The development tree requires a fresh schema v11 database. It rejects v6, v7, v8, v9 and v10 libraries
  and snapshots. Keep the previous application with its original data directory.
- Startup can initialize an empty database. If user tables exist, Audux checks for a single valid
  `app_schema` marker at v11 before creating tables or writing. A missing, invalid or incompatible
  marker blocks startup. This version check cannot rule out other corruption. Snapshot validation
  also runs SQLite `PRAGMA quick_check`.
- Lite accepts only `audux-archive` v5 with schema v11. It rejects v1, v2, v3 and v4 archives.
  Each import starts with a dry run. Lite then writes to an empty library in one transaction.
  The ZIP and its expanded JSON total each have a 64 MiB limit on import and export.
- Agent conversation exports use v2. Saved-view queries and restore requests retain format v1.
- The 2.0 major release retires the companion manifest, installer and local inference. Only the
  external ASR contract remains. Old local settings and task snapshots do not enable uploads.
  See [migration steps](../user-guide/configuration.md#set-up-transcription).

A future stable schema change must ship an explicit forward migration, verified pre-update
snapshot, failure rollback, and migration regression tests. A build without a migration path can
only reject safely; it must not guess or patch user data in place. Archive changes use a new format
version, with old-version support documented in release notes.

## Providers and MCP

- External ASR uses an OpenAI-compatible `POST /audio/transcriptions` multipart request. The
  response contains at least `text`, with optional `language`, `model`, and segment timestamps.
- LLMs use OpenAI-compatible Chat Completions. Agent tools are available only after native tool
  calling passes capability detection; ordinary generation receives no tool permissions.
- Preferred MCP is `2026-07-28`. The stdio server retains initialize fallbacks for `2025-11-25`,
  `2025-06-18`, and `2024-11-05`; every version exposes the same read-only tool set.
- Provider or MCP fields are announced in documentation and runtime results before deprecation and
  remain for at least the next minor version. Security fixes may tighten behavior immediately but
  must be identified in release notes.

Model accuracy, language coverage, structured output, and tool-calling quality are not application
compatibility guarantees. Audux always owns deterministic timeline checks, scope, citation
validation, approval, and transaction boundaries.

## Degraded and unavailable behavior

- An unavailable or unconfigured ASR service blocks new transcription. Existing transcripts stay usable.
- If the LLM is unavailable or lacks tool calling, agent runs fail or fall back to ordinary
  generation without affecting playback, manual metadata/tags/playlists, transcript browsing, FTS,
  backup, or export.
- Segment retrieval uses SQLite FTS5. Only explicit `hybrid` requests return
  `fallback_reason=embedding_not_configured`. For `auto` and `fts` it is `null`.
- Remote providers are off by default; non-loopback endpoints receive data only after explicit
  consent.

## Deprecation, backup, and rollback

Public-contract deprecations are recorded in release notes and here; fields are not silently
removed. A stable update that changes schema must first create and validate a `pre_update` snapshot.
If a task or error blocks the snapshot, postpone the manual update.

Rollback procedure:

1. Exit Audux normally and preserve copies of all `~/.audux/` and the original media roots.
2. Install the target older version, but do not first open a newer-schema database with it.
3. Restore a compatible `pre_update` or manual snapshot. If the schema did not change, the existing
   database may be reused.
4. Run library health and rebuild FTS, then sample transcript revisions, tags, and playlists.

Snapshots can contain API keys and must be kept private. Back up audio, model caches and exports separately. Browser-lite
does not replace itself; rollback requires manually replacing the executable.

## Known limitations

- No cloud sync, multi-user mode, mobile client, or general network/shell agent.
- Audux does not modify, move, or delete original audio. Removing a library record is not deleting
  the source file.
- Archives exclude original audio; imported records must be relinked inside trusted media roots.
- Lite 2.0 ships FTS5 only. Optional embeddings are planned for v2.1.
- ASR/LLM quality depends on the model and hardware. Unsupported model claims, tags, or corrections
  cannot bypass backend validation and user approval to become accepted content.
