# Working on Audux

Audux Lite serves a React frontend and a FastAPI backend on loopback. The current
version lives in [VERSION](VERSION). Read the [development guide](docs/en/contributing/development.md)
or [中文开发指南](docs/zh-CN/contributing/development.md) for the project layout and test matrix.

- Use synthetic media and an isolated temporary `AUDUX_DATA_DIR` for tests and drills.
  Set it before importing the backend. Preserve user databases, backups and original media.
- Keep local authentication, origin checks, path boundaries, remote-provider consent,
  server-enforced agent scopes, approval and read-only MCP intact. Never put keys, tokens,
  transcripts or real library paths in fixtures, screenshots, logs or PRs.
- Keep routes thin. Update the domain logic and regression tests together. After changing
  exposed schemas, run `uv run --locked python backend/generate_api_types.py` from the root
  and include the regenerated `frontend/src/api/generated.ts`.
- Keep current guides in `docs/en/` and `docs/zh-CN/` aligned. Preserve historical notes.
  Check [compatibility](docs/en/reference/compatibility.md) before changing stable formats.
- Run the checks for the affected layers and `git diff --check`. Report checks skipped
  and any recovery steps. See [contributing](CONTRIBUTING.md) for PR and release rules
  and [security](SECURITY.md) for private reports.
