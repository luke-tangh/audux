# AI、ASR 与 MCP 配置

[用户指南](README.md) · [中文文档首页](../README.md) · [English](../../en/user-guide/configuration.md) · 简体中文

Audux 的核心播放、手工编辑、关键词搜索和导出不依赖 ASR、LLM 或网络。Provider 配置
保存在本地设置中。任务载荷、可移植归档与诊断包排除密钥配置字段。
[数据库快照](data-and-security.md)包含这些设置。请勿将密钥写入提示词、元数据或日志。

## 配置转写服务

Lite 2.0 停止分发和运行 Whisper companion。新安装默认未配置转写服务。先自行启动兼容服务，
在“设置 → ASR”填写基础地址、模型名和可选密钥。本机示例见下文。服务端已备好模型且推理
不依赖外网时，可断网使用。修改地址会清空密钥并重置远程授权。

点击“发送 1 秒合成音测试连接”，只会向保存的服务发送生成的 WAV，不读取资料库。
样音没有人声，即使服务支持时间轴也可能没有分段。批量处理前请再用短合成语音确认。
仅有全文时可编辑和检索。逐段回听与生成整理建议需要分段。缺少服务端时间戳时，切片边界
只能提供粗略定位。

原来明确选择外部服务的用户可沿用配置。原来选择本地组件的用户升级后仍需配置，即使保存过
外部地址也不会自动切换。旧本地任务无法改投外部服务，请核对目标后新建任务。外部任务重试
沿用原模型和地址，并重新检查当前授权。地址已变时请新建任务。旧修订和缓存文件会保留。

## 外部 ASR

外部 Provider 将已经通过媒体库路径校验的音频发送到你管理的 HTTP 服务：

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

`endpoint` 是 API base URL，不能包含凭据、query 或 fragment。Audux 请求：

```text
POST {endpoint}/audio/transcriptions
Content-Type: multipart/form-data
```

表单包含 `file`、`model`、`response_format=verbose_json`，并按设置发送 `language` 和
`timestamp_granularities[]=segment`。服务应返回：

```json
{
  "text": "完整转写文本",
  "language": "zh",
  "model": "qwen3-asr-1.7b",
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 4.25,
      "text": "第一段文本"
    }
  ]
}
```

`language`、`model` 和 `segments` 可以省略。时间戳策略含义如下：

- `off`：不请求时间戳，允许没有 Segment。
- `preferred`：请求 Segment，但 text-only 响应仍可写入。
- `required`：未启用应用切片时，缺少 Segment 会令任务失败；启用切片时可用切片边界
  生成粗粒度时间轴。

Qwen3-ASR 和 MiMo-V2.5-ASR 的 Chat Completions 音频示例不能直接作为这个 endpoint；
需要由服务端适配为上述 `/audio/transcriptions` 契约。Qwen3-ASR 可在服务端配合
Forced Aligner 返回时间戳；MiMo-V2.5-ASR 可用 `preferred` 或 `off` 接受 text-only 响应。

### 长音频切片与格式化

外部 ASR 切片默认关闭。启用后，系统必须能从 `PATH` 找到 `ffmpeg` 和 `ffprobe`。
Silero VAD 模型与 ONNX Runtime CPU runtime 已包含在 Lite 主程序 中，无需另装 Torch、
CUDA 或 VAD 模型。

- FFmpeg 流式输出 16 kHz 单声道 PCM，VAD 不把整段音频一次性载入内存。
- Audux 优先在单片最长时限之前的非语音区间切分，找不到时执行硬切。
- 相邻切片可保留重叠，并保守去除完全重复的边界文本。
- 并发范围为 1–4，且不应超过模型服务的 `MAX_NUM_SEQS`；显存不足时降为 2 或 1。
- Segment 时间会加上切片起点后合并，结果始终按原切片顺序写入。

启用 `formatting_enabled` 后，Audux 恢复句首大写，并只使用设置页可见的
`case_glossary` 规范大小写。词典每行可写 `识别文本=标准写法`，或只写标准写法；支持
`#` 注释，最多 500 项。硬切边界或小于 0.7 秒的重叠 VAD 静音会按连续语句处理，避免
保留模型在切片末尾误加的单个句号。

### 外部 ASR 隐私边界

- 默认只允许 localhost、`127.0.0.0/8`、`::1` 和 `.localhost`。
- 非本机地址必须显式启用 `asr.external.allow_remote_endpoint`。
  取消勾选并保存后会停用远程转写。每次上传和每个后续切片都会复核授权，已发送的数据无法撤回。
- 外部服务会收到完整音频或启用切片后的 WAV 片段，只连接可信服务。
- 任务会保存 Provider、endpoint、模型、语言和时间戳策略快照；重试沿用该快照。

单条转写确认仅可使用一次。确认前请核对录音标题与编号，重试还会核对原录音与尝试次数。
换版后请从新录音重新发起。若预览后有新的转写修订，请先核对修订，再重新提交单条、
批量或 Agent 转写计划。

单条、批量、Agent 和整理任务会在预览时绑定选定的音频文件。文件变化后请重新扫描并预览。
上传和切片读取经过校验、使用通用文件名的私有临时副本。请为完整音频和切片预留磁盘空间。
请求完成、失败或取消后，Audux 会清理副本。

## LLM

更改 ASR 或 LLM 地址时，原有密钥和远程授权会被清除，需要单独授权新地址。
设置接口只返回是否配置密钥。重新打开设置后，密码框为空也可能表示正在使用已保存的密钥。
要删除它，请点击“清除已保存的密钥”。

如果另一窗口先保存了同一服务的配置，Audux 会提示冲突并保留当前表单。
请先复制两个服务页签中需要保留的修改，再点击“放弃 ASR 和 LLM 的未保存修改并重新加载”。
重新编辑前，请核对最新的服务地址和远程授权状态。

如果确认后服务配置发生变化，请重新核对地址并新建任务。已排队的任务不会自动切换服务。
批次预览会固定当时的筛选结果。提交中断时，点击“重试”可以继续同一批次。
文件暂时不可读时，第二次预览只包含输入未变的失败项。录音或列表发生变化时，请核对刷新后的结果并新建批次。

单条和批量分析会发送标题、作者、专辑（各最多 500 字符）、已有描述（20,000 字符）、
语言（64 字符）、时长和转写全文的前 12,000 个字符，包括没有时间戳的文本。
预览会固定这些输入和当前修订，也会记录没有转写的状态。如果发送或重试前输入已变，请重新发起分析。
整理任务会另行预览带时间戳的分段。

Audux 使用 OpenAI-compatible Chat Completions API。常见本地 endpoint 为 Ollama 的
`http://127.0.0.1:11434/v1` 或 LM Studio 的 `http://127.0.0.1:1234/v1`。

```text
llm.endpoint
llm.model_name
llm.api_key
llm.timeout
llm.max_tokens
llm.temperature
llm.allow_remote_endpoint
```

本机回环地址无需保存即可获取模型列表和测试连接。对于远程服务，请先允许远程访问并等待设置保存，
然后再对已保存的地址执行测试。连接测试会探测结构化输出和 tool calling。Provider 不支持 tool calling 时仍可进行普通
生成，但不会进入 Agent 工具执行路径。非 loopback endpoint 必须显式允许，并会收到相关
音频 metadata 与 Transcript；请只连接可信的本地、内网或私有服务。

## 只读 MCP Server

在 MCP 客户端中将命令设为解压后的 `audux-lite`（Windows 为 `audux-lite.exe`）的完整路径，
参数设为 `["--mcp"]`。此模式只通过标准输入输出通信，不打开浏览器或监听 HTTP 端口。
服务复用应用内 Tool Registry，仅提供受限的 list、search、get 和 statistics 类只读工具。

从仓库根目录运行源码入口也无需构建前端。

```bash
uv run --locked python backend/run_browser_lite.py --mcp
```

可通过环境变量进一步限定该进程能看到的音频 ID：

```bash
AUDUX_MCP_AUDIO_IDS=1,2 ./audux-lite --mcp
```

stdio 专用于 JSON-RPC，MCP 不暴露写工具、API Key、本地 API Token、日志、绝对路径或
范围外音频。EOF 会触发进程退出。

服务端原生实现 MCP `2026-07-28`。现代客户端应在每个请求的 `params._meta` 中携带
`io.modelcontextprotocol/protocolVersion` 和
`io.modelcontextprotocol/clientCapabilities`，可先调用 `server/discover`，再调用
`tools/list` 和 `tools/call`；不再需要 `initialize` / `notifications/initialized`。
为现有 stdio 集成保留 `2025-11-25`、`2025-06-18` 和 `2024-11-05` 的 initialize 回退，
但新集成不应依赖旧生命周期。
