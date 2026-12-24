# Troubleshooting

[User guide](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/user-guide/troubleshooting.md)

Start with the startup recovery screen or the global activity center. Logs and diagnostic bundles
can help, but never expose API keys, the local API token, absolute media paths, or user transcripts
in an issue, screenshot, or chat.

## The API reports an invalid token

The frontend requests `/auth/token` automatically. For manual curl requests:

```bash
curl http://127.0.0.1:8765/auth/token \
  -H "X-Audux-Client: audux"

curl http://127.0.0.1:8765/library-roots \
  -H "X-Audux-Token: <token>"
```

Mutating methods also require `X-Audux-Client: audux`. Use the actual URL printed by Lite. The examples use the development port.

If startup reports `Failed to initialize local API token`, the backend stops safely. Confirm that
`~/.audux/` is writable and `local_api_token` is readable and can be restricted to the current
user. Do not delete the entire data directory or reset the database.

## The backend does not start

From the repository root:

```bash
uv run --locked python backend/run.py
```

In development, check `http://127.0.0.1:8765/health`. Lite selects a free port automatically.
If you specified a busy port with `--port`, remove the option and try again.

An incompatible schema without a migration is intentionally rejected without modification. Use a
compatible application version or matching snapshot; do not delete the database. See
[Deprecation, backup, and rollback](../reference/compatibility.md#deprecation-backup-and-rollback).

## Existing local transcription jobs stopped

Lite 2.0 retires the local component. [Configure an ASR service](configuration.md#external-asr),
verify the destination and create new tasks. A changed URL or revoked consent also blocks an
external retry. A server running on this computer can work offline once its model is installed.
## External ASR fails

Check, in order:

- the provider is `external`;
- the endpoint is an API base such as `http://127.0.0.1:8000/v1`, not a complete
  `/audio/transcriptions` URL;
- model name, API key, and service status are correct;
- the service accepts multipart `file` and `response_format=verbose_json` and returns `text`;
- `required` timestamp mode returns segments or application chunking is enabled;
- a non-loopback endpoint has explicit consent;
- both `ffmpeg` and `ffprobe` are on the backend `PATH` for chunking;
- concurrency fits the model server; reduce it to 2 or 1 after CUDA OOM.

See the [external ASR contract](configuration.md#external-asr).

## The LLM connection test fails

Check whether the endpoint needs `/v1`, whether the model exists and service is running, whether an
API key is required, and whether a firewall or proxy blocks the request. Non-loopback endpoints
also require explicit consent. A provider that connects but lacks tool calling supports ordinary
generation only, not agent tools.

## Search returns nothing after scanning

Run Rebuild search index under Settings > Maintenance. If only some media is missing, inspect the
library health center and use safe relinking instead of editing database paths directly.

## A task remains running

At startup an interrupted AI/ASR attempt becomes `done` if its recorded output identifies
the completed current transcript revision or contains the analysis description. Older results
alone do not count. Otherwise `running` becomes `failed` and `cancel_requested` becomes
`canceled`. Executing organization stages become interrupted. Check results in the activity
center before retrying to avoid duplicate provider work.

If recovery does not occur, check for a second backend process or a database held by another
instance. Shut down the extra instance normally; do not delete the database, WAL, or task records.

## Restore was interrupted

If the restore state cannot be read, startup stops before workers start. After an interrupted
switch, Audux rebuilds the working database from the verified snapshot, even if the working
file is missing or empty. If that fails, it attempts to restore the safety copy.

Preserve the entire data directory, including `backups/`, `pending-database-restore.json` and
SQLite sidecar files. Restart the same compatible build with the same data directory. Audux
uses the saved phase (`prepared`, `switched` or `rollback`) to resume safely. Check Maintenance.
A `failed` preflight left the original library in place. A `rolled_back` result means the safety
copy was restored. If you see `rollback_failed` or startup cannot resume safely, stop the
service, keep both copies and review permissions, available space and local logs before retrying.
Never manually delete the pending request or overwrite the safety snapshot.

## The uv cache is read-only

In a sandbox or managed environment:

```bash
cd backend
UV_CACHE_DIR=/tmp/audux-uv-cache uv run --locked --group test python -m pytest tests
```

The `/tmp` cache is disposable. Cache locks and read-only defaults are not reasons to skip tests.
