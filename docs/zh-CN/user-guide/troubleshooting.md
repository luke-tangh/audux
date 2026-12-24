# 故障排查

[用户指南](README.md) · [中文文档首页](../README.md) · [English](../../en/user-guide/troubleshooting.md) · 简体中文

先查看启动恢复页或全局活动中心中的错误详情。日志与诊断包可能帮助定位问题，但不要在
Issue、截图或聊天中暴露 API Key、本地 API Token、绝对媒体路径或用户 Transcript。

## API 提示 Token 无效

前端会自动请求 `/auth/token`。手动 curl 时先获取 Token：

```bash
curl http://127.0.0.1:8765/auth/token \
  -H "X-Audux-Client: audux"
```

随后附加：

```bash
curl http://127.0.0.1:8765/library-roots \
  -H "X-Audux-Token: <token>"
```

`POST`、`PUT`、`PATCH` 和 `DELETE` 还要求 `X-Audux-Client: audux`。调试 Lite 时请使用终端显示的实际地址，示例中的 8765 是开发端口。

如果启动日志报告 `Failed to initialize local API token`，后端会安全地停止，而不是使用
一次性 Token 继续运行。检查 `~/.audux/` 是否可写、`local_api_token` 是否可读且能设置为
仅当前用户可访问；不要删除整个数据目录或重置数据库。

## 后端未启动

从仓库根目录运行：

```bash
uv run --locked python backend/run.py
```

开发时检查 `http://127.0.0.1:8765/health`。Lite 自动选择可用端口。如果 `--port` 指定的端口被占用，请移除该参数后重试。

如果数据库 schema 与当前构建不兼容且没有迁移路径，后端会有意拒绝启动且不修改数据库。
请使用兼容版本或匹配快照恢复，不要删除原数据库。Lite 的具体回滚步骤见
[兼容性契约](../reference/compatibility.md#弃用备份与回滚)。

## 旧本地转写任务已停止

Lite 2.0 已停用本地组件。请[配置 ASR 服务](configuration.md#外部-asr)，确认地址后新建任务。
地址变更或撤销授权也会阻止外部任务重试。使用不依赖外网的本机服务并预先部署模型可离线转写。
## 外部 ASR 失败

依次检查：

- Provider 是否为 `external`；
- endpoint 是否为 API base URL，例如 `http://127.0.0.1:8000/v1`，而非完整的
  `/audio/transcriptions`；
- model name、API Key 和服务状态是否正确；
- 服务是否接受 multipart `file`、`response_format=verbose_json` 并返回 `text`；
- `required` 时间戳策略下是否返回 Segment，或是否已启用应用切片；
- 非 loopback endpoint 是否已经明确允许；
- 切片模式下 `ffmpeg` 与 `ffprobe` 是否都在 backend 进程的 `PATH`；
- 并发是否超过模型服务能力，CUDA OOM 时先降到 2 或 1。

详细请求契约见[配置指南](configuration.md#外部-asr)。

## LLM 连接测试失败

检查 endpoint 是否包含服务要求的 `/v1`、模型名称是否存在、服务是否启动、API Key 是否
必需，以及防火墙或代理是否拦截。非 loopback endpoint 还需明确允许。

连接成功但 Agent 不可用时，查看能力探测结果：不支持 tool calling 的 Provider 只用于
普通生成。

## 扫描后没有搜索结果

在“设置 → 维护”执行“重建搜索索引”。如果只有部分音频缺失，请先在资料库健康中心检查
目录状态并使用安全重新关联，不要直接改数据库路径。

## 任务一直处于 running

启动恢复 AI/ASR 任务时，如果本次输出指向已完成的当前转写修订，或包含本次分析描述，
任务会恢复为 `done`。仅有旧结果不算本次完成。否则，`running` 转为 `failed`，
`cancel_requested` 转为 `canceled`。整理 Run 的执行中阶段会标为中断。
先在活动中心核对结果，再按需重试，避免重复调用服务商。

如果状态没有恢复，先确认是否存在第二个 backend 进程或数据库被其他实例占用，再正常
关闭多余实例；不要删除数据库、WAL 或任务记录。

## 恢复中断

恢复状态无法读取时，应用会在启动后台任务前停止。切换中断后，即使工作库文件丢失或为空，
应用也会从验证过的快照重建工作库。重建失败时会尝试回滚到安全副本。

保留整个数据目录，包括 `backups/`、`pending-database-restore.json` 以及 SQLite 的附属文件。
使用同一兼容版本和数据目录重启，应用会从记录的阶段（`prepared`、`switched` 或 `rollback`）
继续处理。到“维护”查看结果。预检失败（`failed`）时原库未被替换，`rolled_back` 表示已换回
安全快照。若出现 `rollback_failed` 或无法安全继续启动，请停止服务，保留两份副本，
检查权限、可用空间和本机日志后再重试。请勿手动删除待恢复请求或覆盖安全快照。

## uv 缓存不可写

在 sandbox 或受管环境中执行：

```bash
cd backend
UV_CACHE_DIR=/tmp/audux-uv-cache uv run --locked --group test python -m pytest tests
```

`/tmp` 缓存可丢弃；缓存锁或只读错误不是跳过测试的理由。
