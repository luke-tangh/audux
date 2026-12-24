# Audux

English | [简体中文](docs/zh-CN/README.md)

Audux is a local-first browser application for building a private audio knowledge base. It brings
local audio scanning, playback and organization, transcripts, full-text search, and controlled AI
workflows into one library without modifying the original audio files.

**1.0.0 is the only published release.** This checkout contains the Lite **2.0.0 release candidate**.
Check the tag on [GitHub Releases](https://github.com/luke-tangh/audux/releases).
The public v1.0.0 ZIPs also use `audux-lite-` names and lack v2 options such as
`--stop` and `--mcp`. Until a v2 tag is published, [run the candidate from source](#quick-start-for-development)
with a new, empty `AUDUX_DATA_DIR`. Keep your 1.0.0 library with the original application.

## Highlights

- **Local library:** scan MP3, M4A, FLAC, WAV, and OGG files; read metadata and cover art; perform
  incremental scans; diagnose missing files; and safely relink moved media.
- **Playback and organization:** queues, playback speed, position history, tags, manual and smart
  playlists, saved views, explicit multi-selection, and batch organization.
- **Trustworthy transcripts:** a loopback or remote ASR API, immutable revisions,
  segment evidence anchors, chapters, quality issues, segment-level corrections, and TXT/JSON/SRT
  exports.
- **Search and agents:** SQLite FTS5, playable citations, backend-enforced scopes, read-only Q&A,
  and low-risk writes gated by before/after previews and one-time approval.
- **Organization workbench:** recoverable eight-stage runs for transcription, validation,
  evidence-backed proposals, human approval, transactional writes, and revalidation.
- **Local-first integrations:** OpenAI-compatible LLMs, a read-only MCP stdio server, portable
  archives, redacted diagnostics, and a single Lite executable for your browser.

See the [product roadmap](docs/en/project/roadmap.md),
[v2 compatibility contract](docs/en/reference/compatibility.md), and
[v2.0.0 release notes](docs/en/releases/v2.0.0.md) for the exact release boundaries.

## Run Audux Lite

From a v2 release, download the `audux-lite-<target>.zip` for your platform and verify it against `SHA256SUMS`.
Extract the archive and run `./audux-lite` or `.\audux-lite.exe` in PowerShell. The local service
opens your browser. Use **Quit Audux** in the sidebar to stop it. See the
[getting started guide](docs/en/user-guide/getting-started.md) for setup and manual updates.

## Quick start for development

Development requires Python 3.12.16+ (3.12.x), [uv](https://docs.astral.sh/uv/) 0.13.6+, and a supported Node.js
version: 22.22.2+ in the 22.x line, 24.15.0+ in the 24.x line, or 26+.

```bash
uv sync --locked --group test

cd frontend
npm ci
```

To run [Lite](docs/en/contributing/building.md#browser-lite) in one terminal, return to the
repository root and run the following commands. Rebuild the frontend after editing it.

```bash
npm --prefix frontend run build
uv run --locked python backend/run_browser_lite.py
```

Use `--no-browser` to open the printed URL yourself. For a [read-only MCP server](docs/en/user-guide/configuration.md),
start the same launcher with `--mcp`.

For live frontend development, start the backend and frontend in separate terminals from the repository root.

```bash
# Terminal 1
AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173 \
  uv run --locked python backend/run.py

# Terminal 2
cd frontend
npm run dev
```

Open `http://127.0.0.1:5173`. The standalone development backend defaults to
`127.0.0.1:8765`. Lite serves the page and API together on a free loopback port.

## Documentation

| Document | Purpose |
| --- | --- |
| [English documentation](docs/en/README.md) | Task-oriented documentation index |
| [Getting started](docs/en/user-guide/getting-started.md) | Distribution modes, first launch, and basic workflow |
| [Review and migrate a library](docs/en/user-guide/workflows.md) | Transcript edits, Agent approval, organization, and archive import |
| [AI, ASR, and MCP configuration](docs/en/user-guide/configuration.md) | External ASR, LLMs, long-audio chunking, and MCP |
| [Data, backup, and security](docs/en/user-guide/data-and-security.md) | Data locations, backup and restore, archives, API, and privacy |
| [v2 compatibility contract](docs/en/reference/compatibility.md) | Supported platforms, stable formats, providers, deprecation, and rollback |
| [Development and testing](docs/en/contributing/development.md) | Architecture, dependencies, tests, and change validation |
| [Build and release validation](docs/en/contributing/building.md) | Lite packaging, provenance and release builds |
| [Troubleshooting](docs/en/user-guide/troubleshooting.md) | Tokens, backend startup, providers, indexes, and task recovery |
| [Product roadmap](docs/en/project/roadmap.md) | Completed milestones, v2 boundaries, and candidate enhancements |
| [v2 release checklist](docs/en/contributing/release-checklist.md) | Three-platform release and long-running validation |

[Contributing](CONTRIBUTING.md) · [Repository guidelines](AGENTS.md) · [Report a vulnerability privately](SECURITY.md)

## Repository layout

```text
.
├── backend/                 # FastAPI, SQLite, scanning, tasks, ASR, and agents
├── frontend/                # React 19, TypeScript and Vite
│   ├── src/
│   └── tests/visual/
├── docs/
│   ├── en/                 # English documentation
│   └── zh-CN/              # Simplified Chinese documentation
├── pyproject.toml
├── uv.lock
└── VERSION
```

## Data and security principles

- Runtime data defaults to `~/.audux/`; automated tests must never use that directory.
- The backend binds only to `127.0.0.1`. Sensitive API routes are protected by a random local
  token, origin checks, and a client header for unsafe methods.
- Remote ASR receives audio; remote LLMs receive relevant metadata and transcript text. Both
  require explicit opt-in.
- This unreleased source build requires **schema v11** and **archive v5**. Use a fresh
  `AUDUX_DATA_DIR`. Open older libraries with their original build.
- Agents do not receive arbitrary file, network, or shell access. Persistent changes require a
  frozen scope, preview, and approval.

Read [Data, backup, and security](docs/en/user-guide/data-and-security.md) before integrating with
the local API or a remote provider.
