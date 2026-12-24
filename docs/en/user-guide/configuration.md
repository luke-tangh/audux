# AI, ASR, and MCP configuration

[User guide](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/user-guide/configuration.md)

Core playback, manual editing, keyword search, and export do not require ASR, an LLM, or network
access. Provider configuration is stored locally. The configured key fields are omitted from task
payloads, portable archives and diagnostics. [Database snapshots](data-and-security.md)
include those settings. Keep keys out of prompts, metadata and logs.

## Set up transcription

Lite 2.0 stops distributing and running Whisper companion. No service is selected on a fresh install.
Start a compatible server yourself, then open **Settings → ASR**. Enter its base URL, model and
optional key. Use the loopback example below for offline operation with a locally provisioned
model and a server that needs no internet access. Changing the URL clears the key and remote consent.

Choose **Test connection with a one-second synthetic tone** to send a generated WAV to the saved service.
The test never reads library media. A successful response without segments can simply mean that
the tone contains no speech. Check a short synthetic speech sample before a batch. Full text supports
editing and search. Timed segments enable playback and suggestions. Chunk boundaries give only
approximate timing when the server omits timestamps.

Existing external configurations stay active. An old local selection stays unconfigured, even if
a previously used URL was saved. Old local jobs cannot resume or retry against a service. Review the
destination and start a new task. External retries keep the saved model and address and check current
consent. If the address changed, create a new task. Previous revisions and cache files are preserved.

## External ASR

An external provider receives media only after the path has passed library-root validation:

```text
asr.provider = external
asr.external.endpoint = http://127.0.0.1:8000/v1
asr.external.model_name = qwen3-asr-1.7b
asr.external.api_key =
asr.external.language = auto
asr.external.timestamp_policy = preferred
asr.external.timeout = 3600
asr.external.allow_remote_endpoint = false
asr.external.chunking_enabled = false
asr.external.chunk_seconds = 28
asr.external.chunk_overlap_seconds = 1
asr.external.chunk_concurrency = 1
asr.external.prefer_silence = true
asr.external.vad_threshold = 0.5
asr.external.minimum_silence_ms = 400
asr.external.formatting_enabled = true
asr.external.case_glossary =
```

The endpoint is an API base URL and must not contain credentials, a query, or a fragment. Audux
sends:

```text
POST {endpoint}/audio/transcriptions
Content-Type: multipart/form-data
```

The form contains `file`, `model`, and `response_format=verbose_json`, plus `language` and
`timestamp_granularities[]=segment` when configured. The service returns:

```json
{
  "text": "The complete transcript",
  "language": "en",
  "model": "qwen3-asr-1.7b",
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 4.25,
      "text": "The first segment"
    }
  ]
}
```

`language`, `model`, and `segments` are optional. Timestamp policies mean:

- `off`: do not request timestamps; a transcript may have no segments.
- `preferred`: request segments, but accept a text-only response.
- `required`: without application chunking, fail if segments are missing; with chunking, Audux may
  derive a coarse timeline from chunk boundaries.

Qwen3-ASR and MiMo-V2.5-ASR Chat Completions audio examples are not direct implementations of this
endpoint. A server-side adapter must expose `/audio/transcriptions`. Qwen3-ASR can use a forced
aligner for timestamps; MiMo-V2.5-ASR can use `preferred` or `off` for text-only responses.

### Long-audio chunking and formatting

External-ASR chunking is off by default. When enabled, both `ffmpeg` and `ffprobe` must be available
to the backend process through `PATH`. The Lite executable already contains the Silero VAD model
and ONNX Runtime CPU provider; Torch, CUDA, and a separate VAD-model download are not required.

- FFmpeg streams 16 kHz mono PCM; VAD does not load the entire audio file into memory.
- Audux prefers a non-speech boundary before the maximum chunk duration and hard-cuts only when
  necessary.
- Adjacent chunks may overlap; exact duplicate boundary text is removed conservatively.
- Concurrency is limited to 1-4 and should not exceed the model server's `MAX_NUM_SEQS`. Reduce it
  to 2 or 1 after a GPU out-of-memory error.
- Segment times are offset to the original timeline and committed in source-chunk order.

When `formatting_enabled` is true, Audux restores sentence-initial capitalization and uses only the
visible `case_glossary` to normalize casing. Each line may be `recognized text=Canonical Text` or a
canonical form alone. `#` comments are supported, up to 500 entries. Hard-cut boundaries and
overlapping VAD silences shorter than 0.7 seconds are treated as continuous speech to avoid keeping
a model-invented terminal period.

### External-ASR privacy boundary

- By default, only localhost, `127.0.0.0/8`, `::1`, and `.localhost` are accepted.
- Other addresses require explicit `asr.external.allow_remote_endpoint` consent.
- The external service receives the complete audio or chunked WAV data. Connect only to a trusted
  service. Clear remote consent and wait for settings to save to disable remote transcription.
  Audux checks consent before each upload, including subsequent chunks. Already sent audio cannot be recalled.
- Tasks snapshot the provider, endpoint, model, language, and timestamp policy; retries reuse that
  snapshot.

Each single transcription confirmation works once. Check the recording title and ID,
especially when retrying. A retry targets the original recording and attempt. A replacement
requires a new request. If the transcript changes after preview, review it again before
submitting a single request, batch or Agent plan.

Single, batch, Agent and Organization requests bind the selected files at preview time.
If a file changes, scan and preview it again. Uploads and chunking read a verified private
temporary copy with a generic filename. Allow free space for one full recording plus any
chunks. Audux removes the copy after the request finishes, fails or is canceled.

## LLM

Changing the ASR or LLM address clears its saved key and remote consent. Authorize the new
address separately. A blank password field can mean that a stored key is in use. Use **Clear
saved API key** to remove it. The settings API only reports whether a key is present.

If another window saves changes to the same service, Audux keeps the unsaved form and
reports a conflict. Copy edits you want to keep from both service tabs before using
**Discard unsaved ASR and LLM changes and reload**. Review the current endpoint and
remote access setting before applying your edits again.

If a provider changes after confirmation, review the destination and create a new job. Jobs
already queued cannot silently switch providers. A batch preview freezes the matching items.
If submission is interrupted, choose **Retry** to resume that batch. After a temporary file
error, a second preview covers only failed items with unchanged inputs. If a recording or
the list changes, review the refreshed results and start a new batch.

Single and batch analysis send the title, author and album (up to 500 characters each),
existing description (20,000), language (64), duration and the first 12,000 transcript
characters, including text without timestamps. The preview binds these inputs and the
current revision, including the absence of a transcript. If they change before dispatch
or retry, start a new analysis. Organization has its own preview for timed segments.

Audux uses an OpenAI-compatible Chat Completions API. Common local endpoints include Ollama at
`http://127.0.0.1:11434/v1` and LM Studio at `http://127.0.0.1:1234/v1`.

```text
llm.endpoint
llm.model_name
llm.api_key
llm.timeout
llm.max_tokens
llm.temperature
llm.allow_remote_endpoint
```

Model discovery and connection tests accept an unsaved loopback address. For a remote provider,
enable remote access and let the settings save before probing that exact endpoint.
The connection test probes structured output and tool calling. A provider without tool calling can
still perform ordinary generation but cannot enter the agent tool-execution path. A non-loopback
endpoint requires explicit consent and receives relevant audio metadata and transcript text.

## Read-only MCP server

Set your MCP client's command to the full path of the extracted `audux-lite` executable
(`audux-lite.exe` on Windows) and its arguments to `["--mcp"]`. This mode uses stdio only.
It opens no browser or HTTP port. The server reuses the internal Tool Registry and exposes
only restricted list, search, get, and statistics tools.

You can also run from the repository root without building the frontend.

```bash
uv run --locked python backend/run_browser_lite.py --mcp
```

Optionally restrict the process to specific audio IDs:

```bash
AUDUX_MCP_AUDIO_IDS=1,2 ./audux-lite --mcp
```

stdout is reserved for JSON-RPC. MCP never exposes write tools, API keys, the local API token,
logs, absolute paths, or out-of-scope audio. EOF terminates the process.

The server natively implements MCP `2026-07-28`. Modern clients include
`io.modelcontextprotocol/protocolVersion` and
`io.modelcontextprotocol/clientCapabilities` in each request's `params._meta`, then call
`server/discover`, `tools/list`, and `tools/call`; they do not need
`initialize`/`notifications/initialized`. Compatibility fallbacks remain for `2025-11-25`,
`2025-06-18`, and `2024-11-05`, but new integrations must not depend on the legacy lifecycle.
