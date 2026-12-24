# Build and release validation

[Development and contribution](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/contributing/building.md)

## browser-lite

Build on the target operating system. Lite bundles the React UI, Python service, Silero VAD
model and ONNX Runtime CPU. Transcription uses a separately managed compatible API.
Run these commands from the repository root.

```bash
npm --prefix frontend ci
npm --prefix frontend run build
uv run --locked python backend/run_browser_lite.py --no-browser
```

Open the URL printed in the terminal. Rebuild after frontend changes. Lite reads only
`frontend/dist-lite/`. `npm run build:browser-lite` is an alias for `npm run build`. Press `Ctrl+C` to stop the server,
then build a single executable from the repository root.

```bash
uv run --locked --group build python backend/build_browser_lite.py
```

Outputs under `backend/dist/browser-lite/` are:

```text
audux-lite-<target-triple>[.exe]
audux-lite-<target-triple>.zip
```

Both the source launcher and the archived `audux-lite` executable choose a free port on
`127.0.0.1` and open the default browser.

- `--port 9123` overrides `AUDUX_BROWSER_PORT`. Valid ports range from 1 to 65535.
- `--no-browser` or `AUDUX_BROWSER_OPEN=0` skips opening a browser tab.
- `--version` prints the version and exits.
- Use `--stop` alone to request shutdown for this data directory. Active work blocks shutdown.
- Use `--mcp` alone to run the [read-only MCP server](../user-guide/configuration.md)
  without a frontend or HTTP listener.

An OS file lock protects one Lite server per `AUDUX_DATA_DIR`. Another launch verifies and
reuses the current instance even if a different port was requested. MCP runs independently of
the lock. Different data directories can run separate servers.

The local Lite service opens system dialogs using Windows PowerShell and Windows Forms on
Windows, or `osascript` on macOS. In a Linux desktop session it tries `zenity`, then `kdialog`,
then Tk's `wish` if an X11 display is available. Full paths can always be entered manually.
Each instance allows one dialog at a time. Closing the page or waiting three minutes cancels it.

Lite queries GitHub Releases when the user selects **Check for updates**. Follow the
[manual update steps](../user-guide/getting-started.md#update-lite-manually).
## Release workflow

The `Internal Builds and Lite Release` workflow runs quality gates and builds Linux x64,
Windows x64 and macOS Apple Silicon packages on their respective runners. Each ZIP contains
one executable, `LICENSE` and `THIRD_PARTY_NOTICES.txt`. Lite includes Python and npm notices.

1. Unsigned topic builds are for development. After Squash, run the workflow twice on the
   **same main SHA**, first with `signed_preflight=false` (`internal-build`), then with
   `signed_preflight=true` (`release`). This existing input selects a candidate with GitHub
   provenance attestations. It requires both release notes, assembles the three ZIPs plus
   `SHA256SUMS`, and verifies all four files. Both runs stop before publication. Keep the
   candidate for 14 days.
2. Check the candidate using the [release checklist](release-checklist.md). The tag workflow
   finds both successful runs for that commit, checks all three platform jobs in each run and
   checks assembly and attestation in the second. No run IDs, manual sign-off or runtime
   measurements need to be submitted.
3. The tag ruleset restricts creation, updates and deletion of `v1.*.*` and `v2.*.*` to the
   designated bypass account. The `release` environment permits only `main` and `v2.*.*` and
   has no required reviewer. Only stable v2 tags matching `VERSION` on the history of `main`
   can publish. The workflow rebuilds and verifies the assets, then compares the downloaded
   draft with the verified checksums before publication.

Lite users verify their ZIP with `SHA256SUMS` and replace
the executable manually. Windows and macOS may display a publisher warning.
