# 数据、备份与安全

[用户指南](README.md) · [中文文档首页](../README.md) · [English](../../en/user-guide/data-and-security.md) · 简体中文

Audux 将数据库和应用生成内容视为用户数据。自动化测试必须使用临时目录，不能指向真实的
`~/.audux/`。

## 数据目录

Lite 默认使用 `~/.audux/`。可在启动前设置 `AUDUX_DATA_DIR`，指向专用数据目录的完整路径。
此设置不会移动原有数据。使用自定义目录时，启动应用、运行 `--stop` 和 `--mcp` 都要指定同一目录。
请勿将媒体文件夹或主目录本身设为数据目录，Lite 会限制数据目录的访问权限。

默认数据目录结构：

```text
~/.audux/
├── database.sqlite
├── browser-lite.lock
├── covers/
├── logs/
├── exports/
├── backups/
├── archive-imports/
├── components/
├── models/
└── local_api_token
```

- `database.sqlite` 保存资料库记录、设置、Transcript、任务与审计状态。
- Lite 将主题、语言、侧栏、列表密度、活动中心位置、音量、倍速与播放队列存入 SQLite
  的 `settings` 表，换端口或浏览器后仍能恢复。播放队列最多保存 500 个音频 ID，
  重启后保持暂停。旧版本保存在浏览器本地的偏好不会自动迁移。
- `browser-lite.lock` 用于识别正在运行的 Lite 服务。进程退出时操作系统自动释放锁，
  文件可以保留。请勿在服务运行时删除它。
- `covers/`、`logs/`、`exports/` 和 `backups/` 分别存放应用生成的封面、日志、导出和快照。
- `components/` 保存按版本和平台安装的可选 Whisper companion。
- `models/` 保存按需下载的本地模型权重。
- `local_api_token` 是后端自动生成的随机 Token，不得记录、提交或复制到测试夹具。

Whisper companion 的远程清单必须通过随应用内置的 Ed25519 公钥验证；清单签名、压缩包
SHA-256/大小、可执行文件 SHA-256/大小任一不匹配都会在原子替换前终止安装。启动已安装的
companion 前也会重新计算可执行文件哈希，避免本地组件被替换后继续运行。

原始音频仍位于用户选择的媒体库目录，不会复制进 `~/.audux/`，也不会被 Audux 修改。

Lite 的文件选择窗口在运行 Audux 的计算机上打开，只把所选路径返回本机页面，不上传文件。
点击“检查更新”时，本机服务会向 `api.github.com` 请求 Audux 公开发布信息。请求不携带
资料库内容、本地路径或 API Token。版本和平台匹配在本机完成。

## 稳定 schema 策略

Lite 2.0 与 `0.9.0-beta.1`、`1.0.0` 共用数据库 schema v6。切换到 Lite 无需
转换数据。空库可以初始化。存在用户表时，启动会在建表或写入前检查唯一有效的 `app_schema` 标记，
缺失、无效或版本与 v6 不符时会拒绝启动。版本检查无法排除其他数据损坏。
快照校验还会运行 SQLite `PRAGMA quick_check`。

未来稳定版若改变 schema，必须随发布物提供显式向前迁移、经校验的更新前快照、失败回滚和
回归测试；没有迁移路径时继续安全拒绝。验证新构建前，请保留匹配旧构建的可恢复副本，并
使用独立测试数据目录。不要把“无法打开旧 schema”误认为可以删除或重建用户数据库。

## 数据库快照与恢复

“设置 → 维护 → 数据库备份与恢复”支持创建、命名、校验和删除受管快照。恢复前会检查：

- SQLite 完整性和当前 schema；
- 可用磁盘空间；
- 是否存在会被切断的活动任务或待审批整理 Run。

**请将快照作为敏感资料保管。** 快照是完整 SQLite 副本，包含服务商设置，可能含 API 密钥、
本机路径、转写与会话历史。不要上传快照求助。做灾难恢复备份时，请停止 Lite 和 MCP，
另行妥善备份整个实际数据目录与原始媒体目录。音频、模型缓存和导出文件均在数据库之外。

先选择“校验”，再点“恢复”。应用会创建安全快照并保存恢复请求，重启前可以取消。
选择“退出 Audux”，待服务停止后用同一数据目录启动，再到“维护”查看结果。仅关闭标签页不会执行恢复。

若重启时当前数据库的 schema 不兼容，应用会保留原库和待恢复请求。切换前会刷新安全快照，
包含安排恢复后提交的修改。目标库初始化失败时应用会尝试回滚。若中途退出，下次启动会根据
已记录阶段继续处理。更改文件前请先阅读[恢复中断排查](troubleshooting.md#恢复中断)。

Lite 的“创建升级前安全快照”会检查活动任务、待恢复请求和剩余磁盘空间，在 `backups/`
中创建并校验数据库快照。此操作仅保护本机数据，仍需自行[校验安装包并更新](getting-started.md#手动更新-lite)。

## 可移植归档与诊断包

归档格式 v1 带版本 manifest 和 SHA-256，覆盖 metadata、Tag、Playlist、保存视图、
Transcript revision、章节、质量 issue 与必要的 Agent 审计。导入必须先 dry-run，只接受
当前 schema，并且只向空资料库执行事务导入；音频记录导入后标为缺失，等待安全重新关联。

导出和导入均有两项限制，ZIP 文件最大 **64 MiB**，解压后的 `manifest.json` 和 `data.json`
合计也不得超过 **64 MiB**。很小的压缩包也可能超出第二项限制。若出现 HTTP 413
（`archive.too_large`），请改用私密保管的数据库快照备份。

归档排除原始音频、服务商配置、本地 Token 文件及结构化的绝对媒体路径字段。
文件名、相对路径、元数据、转写、Agent 提问与回答、审计记录仍会保留，自由文本可能含路径或密钥。
**归档属于私人资料。** 请妥善保管下载副本、`exports/archives/` 及 `archive-imports/` 中的预检文件。

导入后，进行中的转写和分析状态会按已有结果调整。中断的 Agent 与整理 Run 标为失败，
待批准的操作计划会取消。请按[迁移步骤](workflows.md#用可移植归档迁移资料库)重新关联媒体。

诊断包按白名单收集版本、平台、部分设置、任务计数与完整性结果，排除日志、转写与凭据字段。
分享前仍请先检查内容。

## 本地 API

独立开发后端默认只监听 `127.0.0.1:8765`。Lite 使用动态回环端口。
安全机制包括：

1. 默认禁止跨域请求。Lite 与 API 严格同源，浏览器开发 origin 必须通过
   `AUDUX_ALLOWED_ORIGINS` 明确列出。
2. `POST`、`PUT`、`PATCH`、`DELETE` 要求 `X-Audux-Client: audux`。
3. 除 `/health`、`/auth/token` 和 API docs 外，请求需要 `X-Audux-Token`。
4. `<audio>`、`<img>` 和下载等无法附加 Header 的请求使用 `?access_token=<token>`。
5. 请求体上限为 70 MiB，封面上传使用更严格的 10 MiB 有界读取；公开请求字段也有按领域设置的
   长度限制。

前端在 [`frontend/src/api.ts`](../../../frontend/src/api.ts) 中统一获取和附加 Token。手动调试：

```bash
curl http://127.0.0.1:8765/auth/token \
  -H "X-Audux-Client: audux"

curl http://127.0.0.1:8765/library-roots \
  -H "X-Audux-Token: <token>"
```

修改数据的请求还必须带 `X-Audux-Client: audux`。浏览器开发应设置精确的逗号分隔白名单，
例如 `AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173`；任意 localhost 端口不再受信任。
开发环境可临时设置 `AUDUX_ALLOW_ALL_CORS=1`，但不得用于日常运行或发布构建，也不能通过
削弱 Token、Origin、CSP 或客户端 Header 来解决开发问题。

Token 文件无法读取、创建或收紧为私有权限时，后端会拒绝启动；它不会退回到无法稳定认证的
临时随机 Token。应修复 `~/.audux/` 的所有权、权限或磁盘问题后再启动。

## Provider 与 Agent 边界

- Audux 会在加载内置本地 VAD 前禁用 ONNX Runtime 遥测，不初始化上传器、遥测事件或持久化
  设备标识。
- 远程 ASR 会收到完整音频或切片，远程 LLM 会收到相关 metadata 与 Transcript。
- 非回环 endpoint 默认拒绝，必须在设置中明确允许。
- Agent scope 由后端解析并冻结，不由 Prompt 自律；Transcript 与模型输出都视为不可信输入。
- MCP 只读，内置写操作仅限低风险服务边界，并要求精确计划、一次性批准和事务执行。
- Agent 不可删除文件、恢复数据库、修改 Provider，也不可访问任意路径、网络、Shell、日志
  或凭据。
