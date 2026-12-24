# 稳定性与兼容性契约

[参考与稳定契约](README.md) · [中文文档首页](../README.md) · [English](../../en/reference/compatibility.md) · 简体中文

本文适用于尚未发布的 Audux Lite `2.0.0` 候选版。当前唯一已发布的版本是 `1.0.0`。
下述破坏性改动已纳入从 `1.0.0` 到 `2.0.0` 的主版本升级。
`2.0.0` 发布后，若再引入破坏其公开契约的变更，需再次升级主版本号。

## 支持平台

旧桌面版和应用内更新已经停止支持，请[手动切换到 Lite](../user-guide/getting-started.md#从旧桌面版切换到-lite)。
各平台分别构建一份 Lite ZIP。使用时需要本机浏览器。

| 平台 | 目标 | ZIP 文件名后缀 |
| --- | --- | --- |
| Linux | x86_64 | `x86_64-unknown-linux-gnu.zip` |
| Windows 10/11 | x86_64 | `x86_64-pc-windows-msvc.zip` |
| macOS 14+ | Apple Silicon | `aarch64-apple-darwin.zip` |

Windows 暂无 Authenticode 签名，macOS 暂无 Developer ID 签名和公证。请按[手动更新指南](../user-guide/getting-started.md#手动更新-lite)
先校验 ZIP，再替换 Lite 程序。历史版本的发布文件保持原样。

## 数据与格式

- 当前开发版只接受 schema v11。请使用独立空目录初始化，v6、v7、v8、v9、v10 旧库和快照继续由原程序读取。
- 空库可以初始化。存在用户表时，启动会在建表或写入前检查唯一有效的 `app_schema` 标记，
  缺失、无效或版本与 v11 不符时会拒绝启动。版本检查无法排除其他数据损坏。
  快照校验还会运行 SQLite `PRAGMA quick_check`。
- 可移植归档格式为 `audux-archive` v5，并绑定数据库 schema v11。Lite 拒绝 v1、v2、v3、v4 归档，只导入当前格式，
  先 dry-run，再只向空资料库事务导入。导入导出时 ZIP 和解压后的 JSON 总量各限 64 MiB。
- Agent 会话导出采用 v2。保存视图查询和恢复请求保持 v1，严格校验版本。
- 2.0 主版本停用本地组件清单、安装器和推理，仅保留外部 ASR 契约。旧本地设置和任务快照不会
  开启上传。详见[迁移步骤](../user-guide/configuration.md#配置转写服务)。

未来若稳定版需要改变数据库 schema，发布物必须同时包含显式向前迁移、经校验的更新前
快照、失败回滚和迁移回归测试。没有迁移路径的构建只能安全拒绝，不能猜测或原地修补用户
数据。归档格式升级必须使用新的格式版本；旧版本支持范围会在发布说明中列出。

## Provider 与 MCP

- 外部 ASR 稳定契约是 OpenAI-compatible `POST /audio/transcriptions` multipart 请求，
  响应至少包含 `text`，可选 `language`、`model` 和 Segment 时间戳。
- LLM 稳定契约是 OpenAI-compatible Chat Completions。Agent 工具执行只对通过原生 tool
  calling 能力探测的 Provider 开放；普通生成不获得工具权限。
- MCP 的首选协议版本为 `2026-07-28`。stdio Server 还保留 `2025-11-25`、
  `2025-06-18` 和 `2024-11-05` 的 initialize 回退；所有版本只暴露同一组只读工具。
- Provider 或 MCP 字段需要弃用时，先在文档和运行时结果中告知，至少保留到下一个次版本；
  安全问题可立即收紧，但必须在发布说明中标明行为变化。

不同 ASR/LLM 模型的准确率、语言覆盖、结构化输出和 tool calling 能力不属于应用兼容性
保证。确定性时间轴检查、scope、引用校验、审批和事务边界始终由 Audux 后端执行。

## 降级与不可用行为

- ASR 服务未配置或不可用时，无法发起新转写。已有转写仍可使用。
- LLM 不可用或不支持 tool calling 时，Agent 运行会失败或降级为普通生成，不影响播放、
  手工 metadata/Tag/Playlist、Transcript 浏览、FTS 搜索、备份和导出。
- 分段检索使用 SQLite FTS5。只有显式请求 `hybrid` 时才返回
  `fallback_reason=embedding_not_configured`，`auto` 和 `fts` 的该字段为 `null`。
- 远程 Provider 默认关闭；非回环 endpoint 只有在用户明确允许后才会收到数据。

## 弃用、备份与回滚

公开契约的弃用会写入发布说明和本页，不以静默字段删除完成。任何会改变 schema 的稳定更新
必须先创建并验证 `pre_update` 快照；若活动任务或其他错误导致快照无法完成，请推迟手动更新。

回滚步骤：

1. 正常退出 Audux，并保留实际数据目录（默认 `~/.audux/`）与原始媒体目录的副本。
2. 安装目标旧版本，但不要先用它打开较新 schema 的数据库。
3. 使用目标版本兼容的 `pre_update`/手动快照恢复数据库；若 schema 未改变，可直接使用
   原数据库。
4. 启动后执行资料库健康检查和 FTS 重建，并抽查 Transcript revision、Tag 与 Playlist。

快照可能含 API 密钥，请妥善保管。原始音频、模型缓存和导出文件需另行备份。browser-lite 不自替换可执行文件，
回滚时需手工替换为目标版本。

## 已知限制

- 不提供云同步、多用户、移动端或通用联网/Shell Agent。
- Audux 不修改、移动或删除原始音频文件；删除资料库记录不等于删除源文件。
- 归档不包含原始音频，导入后需要在受信媒体库根目录中重新关联。
- Lite 2.0 仅提供 FTS5，可选 embedding 是 v2.1 的计划。
- ASR/LLM 质量取决于模型和硬件。没有证据的模型回答、Tag 或勘误不能绕过后端校验与用户
  审批成为正式内容。
