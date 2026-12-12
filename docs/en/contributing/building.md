# Build and release validation

[Development and contribution](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/contributing/building.md)

## browser-lite

Build on the target operating system. Lite bundles the React UI, Python service, Silero VAD
model and ONNX Runtime CPU. Local Whisper transcription uses a separate optional download.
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
Whisper uses the same optional companion installer.

## Whisper companion

Build the optional companion for the current platform separately:

```bash
uv sync --locked --extra asr --group build
uv run --locked --extra asr --group build python backend/build_whisper_companion.py
```

Outputs under `backend/dist/whisper-components/` include a platform ZIP and descriptor. The build
workflow aggregates them into `whisper-components.json`. The default download URL targets the
GitHub Release matching the application version; development mirrors may use
`AUDUX_WHISPER_MANIFEST_URL` with HTTPS.

The client accepts `whisper-components.json` and its same-path `.sig` only after embedded Ed25519
public-key validation, then checks the ZIP and executable sizes and SHA-256 values.

Generate a dedicated manifest signing key before the first public release:

```bash
openssl genpkey -algorithm Ed25519 -out audux-whisper-manifest-private.pem
openssl pkey -in audux-whisper-manifest-private.pem \
  -pubout -out audux-whisper-manifest-public.pem
```

Store the complete PEM contents as `release` Environment secrets:

- `AUDUX_WHISPER_MANIFEST_PRIVATE_KEY`
- `AUDUX_WHISPER_MANIFEST_PUBLIC_KEY`

A public tag build fails without the public key; publishing fails without the private key or a
valid signature. Never commit the private key. The public key is embedded in Lite. Rotation requires a compatibility release that trusts both old and new keys before
the old trust root is removed.

## Release workflow

The `Internal Builds and Lite Release` workflow runs quality gates and builds Linux x64,
Windows x64 and macOS Apple Silicon packages on their respective runners. Each ZIP contains
one executable, `LICENSE` and `THIRD_PARTY_NOTICES.txt`. Lite includes Python and npm notices.
The optional companion includes Python notices.

1. Select a branch for manual runs. With `signed_preflight=false`, `main` and topic branches
   use the keyless `internal-build` environment. Each platform stages its Lite ZIP, Whisper
   ZIP and internal Whisper descriptor.
2. A manual run from `main` with `signed_preflight=true` uses the `release` environment.
   Both signed preflight and publication require nonempty English and Simplified Chinese
   release notes for the current version before building.
   It signs and verifies the Whisper manifest, assembles and attests the nine files listed
   in the [release checklist](release-checklist.md), and retains a candidate without publishing.
3. A stable `v2.<minor>.<patch>` tag must match `VERSION`, point to a commit on the history of
   `main` and have release notes in both languages. The workflow downloads the draft assets
   again and verifies their exact names and SHA-256 checksums before publication.

The release workflow and the `release` environment match tags with `v2.*.*`. The tag ruleset
restricts creation, updates and deletion of `refs/tags/v2.*.*`. Only those tags and the
`main` branch can use the signing environment.

The Ed25519 signature covers the Whisper manifest. Users verify the main Lite ZIP with
`SHA256SUMS` and replace the executable manually. Windows and macOS builds may display a
publisher warning.
