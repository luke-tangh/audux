# Install and get started

[User guide](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/user-guide/getting-started.md)

> These steps apply to Lite 2.0.0, currently a source candidate. Check the release tag before
> downloading. v1.0.0 uses the same Lite filenames and lacks `--stop` and `--mcp`.
> If no v2 release is listed, [start Lite from source](../contributing/building.md#browser-lite).

Audux Lite runs a local service and opens your browser. Download the ZIP for your
[platform](../reference/compatibility.md) from [GitHub Releases](https://github.com/luke-tangh/audux/releases)
and verify it against the same release’s `SHA256SUMS`. Packaged Lite requires no Python or Node.js
installation. Windows and macOS may warn about an unknown publisher.

## Start Lite

Extract the `audux-lite-<target-triple>.zip` for your platform. Run `./audux-lite` in a terminal
or `.\audux-lite.exe` in Windows PowerShell. The default browser opens automatically. You can
also open the local URL printed in the terminal. Keep that terminal open. Launching Lite again
reuses the running service for this data directory. Closing the tab leaves background tasks
running. Use `--no-browser` to print the URL without opening a new tab.

To quit, save edits in other tabs, then select the power button **Quit Audux** at the bottom of
the sidebar and confirm. Lite saves playback position and preferences before stopping the service.
You can also run `./audux-lite --stop` from another terminal using the same data directory. Both
actions require you to close file dialogs and finish or cancel active tasks. Pressing `Ctrl+C` in the original terminal
still stops the service directly. Scheduled database restores take effect on the next launch.

### Switch from the desktop app to Lite

Desktop support has ended. The old update check may fail. Download the Lite ZIP manually.

1. Finish or cancel work, resolve any pending restore, then create and validate a database
   snapshot under Settings > Maintenance. Keep the old program and original audio. Fully quit
   the old app and its MCP processes. Never run both versions against the same library.
2. Start Lite under the same system account. It opens schema v6 libraries from `0.9.0-beta.1`
   and `1.0.0` in `~/.audux/` directly. No export, import or rescan is needed. If the library
   looks empty, quit and check the account and `AUDUX_DATA_DIR` before adding any folders.
3. Check playback positions, tags, playlists, transcript revisions, search and provider settings.
   The old window's local theme, language, volume and queue do not transfer automatically.
   For MCP, point the client at the new executable's full path with `--mcp` and keep the same
   data directory.
4. To undo changes made during the trial, [restore the old snapshot](data-and-security.md#database-snapshots-and-restore)
   in Lite, restart manually and confirm success. Quit Lite before reopening the old app.
   If Lite refuses to open the database, keep all files and use the version that created it.

### Choose folders and audio files

Select **Choose folder** in the onboarding wizard or under Settings > Library. To relink an
audio file, select **Select** on its File tab. Choosing a path fills in the field. Canceling
leaves the original value intact. Review the path before adding the folder or submitting the
relink. You can paste a full local path even if the button is missing or the dialog fails.
Use an absolute path without `..` segments. If a folder link points outside its parent,
select the destination folder directly. Relinked files must stay inside a configured library
after resolving links.

### Update Lite manually

1. In Settings > Updates, select **Check for updates** to query GitHub for the latest stable
   release. If a newer release is available, note the archive name for your platform. If the
   check fails, use **Open official downloads** to review the releases yourself.
2. Download the Lite ZIP and `SHA256SUMS` from the same release. Verify the ZIP's SHA-256.
   Keep your current version if either file is missing or the checksum differs.
3. Wait for active work to finish and select **Create pre-update snapshot**. You can also
   create and verify a database snapshot under Settings > Maintenance. Snapshots exclude
   original audio. Once verification succeeds, keep the old executable and select **Quit Audux**.
4. Wait for shutdown, extract the new version and start it with the same data directory.
   To roll back, quit the new version and [restore the snapshot](data-and-security.md#database-snapshots-and-restore)
   with the matching old version. Restoring discards library changes made after the snapshot.

## Development requirements

- Python 3.12; the declared range is `>=3.12.16,<3.13`
- [uv](https://docs.astral.sh/uv/) 0.13.6+
- Node.js 22.22.2+ in the 22.x line, 24.15.0+ in the 24.x line, or 26+

Install Node.js dependencies on the system you are building for. Use a separate
`node_modules` directory in WSL.

## Install dependencies

From the repository root, install the backend and test dependencies:

```bash
uv sync --locked --group test
```

To run faster-whisper directly from a source checkout:

```bash
uv sync --locked --extra asr
```

Install frontend dependencies with platform-native Node.js:

```bash
cd frontend
npm ci
```

If the default uv cache is read-only in a managed environment:

```bash
UV_CACHE_DIR=/tmp/audux-uv-cache uv sync --locked --group test
```

## Browser development mode

Start FastAPI from the repository root:

```bash
AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173 \
  uv run --locked python backend/run.py
```

The default health endpoint is `http://127.0.0.1:8765/health`. In another terminal, start Vite:

```bash
cd frontend
npm run dev
```

Open `http://127.0.0.1:5173`. For Lite features such as file dialogs and version checks,
[build and run Lite](../contributing/building.md#browser-lite) on a single loopback port.

## First use

1. In the onboarding wizard, choose a local audio folder or paste its full path, such as
   `C:\Music` or `/home/me/Music`, then select **Add and start scanning**.
2. Audux creates the library and scans in the background. Browse and play as soon as the first
   results appear.
3. Install the optional Whisper companion or configure external ASR/LLM providers in Settings.
4. Organize the library with tags, playlists, saved views, and batch actions.
5. Create a database snapshot under maintenance settings. Keep it private because it can
   include API keys. Back up audio separately.

Audux reads original media in place. Removing a library root, playlist, or the application must not
delete or modify the original files.

## Next steps

- [Transcript edits, approvals and migration](workflows.md)
- [AI, ASR, and MCP configuration](configuration.md)
- [Data, backup, and security](data-and-security.md)
- [Troubleshooting](troubleshooting.md)
