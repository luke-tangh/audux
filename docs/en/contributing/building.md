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

Reuse the existing signing key. Only for first provisioning, use a secure machine and a
new private directory outside the checkout. The following POSIX commands create a unique directory.

```bash
umask 077
key_dir="$(mktemp -d "$HOME/.audux-signing.XXXXXXXX")" &&
openssl genpkey -algorithm Ed25519 -out "$key_dir/audux-whisper-manifest-private.pem" &&
openssl pkey -in "$key_dir/audux-whisper-manifest-private.pem" -pubout \
  -out "$key_dir/audux-whisper-manifest-public.pem"
```

Store the complete PEM files separately in the `release` environment as
`AUDUX_WHISPER_MANIFEST_PRIVATE_KEY` and `AUDUX_WHISPER_MANIFEST_PUBLIC_KEY`.
Keep the private key in secure storage. Never put it in a checkout, log, PR or artifact.
Ignore patterns and the CI index scan are secondary safeguards. Give verifiers a trusted public
key separately from the candidate. Only signing needs the private key. Lite embeds the public
key. Rotation requires a compatibility release trusting both keys before removing the old one.

## Release workflow

The `Internal Builds and Lite Release` workflow runs quality gates and builds Linux x64,
Windows x64 and macOS Apple Silicon packages on their respective runners. Each ZIP contains
one executable, `LICENSE` and `THIRD_PARTY_NOTICES.txt`. Lite includes Python and npm notices.
The optional companion includes Python notices.

1. Unsigned topic builds are for development. After Squash, run the workflow twice on the
   **same main SHA**, first with `signed_preflight=false` (`internal-build`), then with
   `signed_preflight=true` (`release`). Both stop before publication. Signed builds require
   both release notes and keys. They sign the Whisper manifest, assemble and attest nine files,
   verify the signature and provenance, and retain the candidate for 14 days.
2. Follow the [release checklist](release-checklist.md) and run **Record Lite release evidence**
   on that same `main` commit with both run IDs and the three sets of measurements.
3. The tag ruleset restricts creation, updates and deletion of `v1.*.*` and `v2.*.*` to the
   designated bypass account. The `release` environment permits only `main` and `v2.*.*` and
   has no required reviewer. Only stable v2 tags matching `VERSION` on the history of `main`
   can publish. The workflow checks the recorded evidence before signing and compares the
   downloaded draft with the verified checksums before publication.

Ed25519 covers the Whisper manifest. Lite users verify their ZIP with `SHA256SUMS` and replace
the executable manually. Windows and macOS may display a publisher warning.
