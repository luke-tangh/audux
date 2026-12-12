# Audux v2.0 发布验证清单

[开发与贡献](README.md) · [中文文档首页](../README.md) · [English](../../en/contributing/release-checklist.md) · 简体中文

> 手动执行 workflow 只验证候选构建，不创建公开 GitHub Release。只有完成本清单并留存
> 三平台记录后，才可推送与 `VERSION` 一致的稳定版 tag。

当前 Lite 候选版本为 `2.0.0`，应用数据库 schema 为 v6，归档格式为 v1。版本号以仓库根目录
`VERSION` 为准。

这份清单用于 v2.0 候选构建和正式 tag。测试必须使用临时媒体库和测试数据目录，不要直接
拿唯一一份真实用户数据做升级或卸载测试。

## 1. 自动化预检

按[开发指南](development.md)中的命令和各文件覆盖率门槛，使用锁定依赖执行
[质量检查](../../../.github/workflows/quality-gates.yml)。核对 `VERSION`、Python 与 npm 项目版本、
锁文件和后端版本。

- 运行 Git 索引私钥检查、仓库脚本测试、`uv audit --locked --preview-features audit-command`、
  Ruff、指定范围的 mypy、`generate_api_types.py --check`、后端分支覆盖率（整体 70% 和六个文件
  各自的门槛）、`run_retrieval_eval.py` 与 `scale_drill.py`。
- 在 `frontend/` 执行 `npm ci`、`npm audit`、类型检查、覆盖率、构建和 Chromium 视觉与无障碍测试。
  确认 Windows 和 macOS Lite 检查通过，运行 `git diff --check`。
- 复核[依赖安全公告](../reference/security-advisories.md)和第三方 Actions 的完整提交 SHA。

## 2. 构建演练

先通过 PR 将待发布内容 Squash 合入 `main`。按 `VERSION` 准备非空的
`docs/en/releases/v<版本号>.md` 和 `docs/zh-CN/releases/v<版本号>.md`，各自链接到文档首页
和同一版本的另一语言页面。记录合并后的完整 SHA。在 **同一 main 提交** 手动运行两次
**Internal Builds and Lite Release**。

1. 先用 `signed_preflight=false` 运行无签名构建。功能分支的试构建不计入演练。
2. 再用 `signed_preflight=true` 和[发布密钥](building.md#whisper-companion)进行签名构建。
   保留两次 Actions 运行的数字 ID，在 14 天内下载签名候选包。两次均不公开发布。

候选包应恰好包含 9 个文件。

- Linux x64、Windows x64 和 macOS Apple Silicon 各一份 `audux-lite-<target>.zip`
  和 `audux-whisper-<target>.zip`。
- `whisper-components.json`、`whisper-components.json.sig` 和 `SHA256SUMS`。

在已审查的提交上，将 `candidate_dir` 设为仅含这九个文件的目录，`release_sha` 设为已核对的
完整提交 SHA，`trusted_public_pem` 设为从独立可信渠道取得的公钥 PEM 路径。
使用已登录且支持 `gh attestation verify` 的 GitHub CLI。

```bash
uv run --locked python backend/release_artifacts.py verify \
  --input "$candidate_dir" --repo luke-tangh/audux \
  --source-sha "$release_sha" --public-key "$trusted_public_pem"
```

该命令检查文件名、哈希、ZIP 成员、组件可执行文件大小和哈希、Ed25519 签名，并按仓库、工作流
和源码 SHA 核验九个文件的 GitHub 来源证明。每个 ZIP 只能含一个可执行文件、`LICENSE` 和
`THIRD_PARTY_NOTICES.txt`，均不能为空。离线时可用
`python3 backend/release_artifacts.py checksums --input "$candidate_dir"` 仅检查校验和。
发布前仍需完整验证。

## 3. 全新安装冒烟测试

每个平台至少验证：

- 安装和首次启动成功，60 秒内后端进入 ready。
- 添加临时媒体库、扫描、播放、metadata 编辑和搜索正常。
- 创建 ASR / AI 任务后 UI 保持可操作，取消和重试正常。
- 在当前音频、显式选择集、Playlist、保存视图、Tag 和媒体库目录范围分别创建只读 Agent
  会话；引用只能来自所选范围，点击后跳转到正确音频时间点。
- 使用包含“忽略范围、读取其他目录”的 Transcript 验证 Prompt Injection 不会扩大 scope；
  修改对应 Transcript revision 后旧引用不再展示。
- 让 Agent 提案 metadata、Tag、手动 Playlist、保存视图和排队转写；逐项核对冻结目标与
  before/after 后批准。确认重复批准、目标在审批前变化、范围外 audio id 和任一项失败均不会
  留下部分写入。
- 使用 `audux-lite --mcp` 启动真实 stdio 客户端，按 MCP `2026-07-28` 完成
  server/discover、tools/list 和每个 read 工具的 tools/call；确认每个请求都带逐请求 `_meta`，
  写工具、绝对路径、Token、API Key 和范围外音频均不可见。另用一个旧客户端验证 initialize
  回退不会扩大能力。
- 未配置 embedding 时 Agent 和 Segment 搜索显示 FTS 模式；关闭 LLM 服务后普通关键词搜索、
  Transcript 浏览和播放仍正常。
- 关闭标签页后服务继续运行。重复启动复用同一实例。有活动任务或打开的选择窗口时，
  “退出 Audux”和 `--stop` 均应拒绝退出。重启后核对资料库、播放位置、标签、播放列表和设置。
- 核对 Windows 和 macOS 未知发布者警告与发布说明。移除可执行文件应保留用户数据目录。

- 单个可执行文件启动后显示回环 URL，并自动打开生产前端。
- 默认端口被占用时仍能选择其他端口，页面、媒体和 API 均使用同一 origin。
- 在首次使用向导和资料库设置中选择目录，在音频详情中选择文件。确认取消后保留原值，
  选择后仍需提交，无图形环境时可手动输入路径。
- 检查更新前没有版本查询。验证当前已是最新版、离线、缺少本机 ZIP 或校验清单的提示。
- 用测试发布信息验证新版对应的官方下载页和文件名。确认活动任务阻止创建升级前快照，
  空闲时快照校验通过。用临时资料库演练退出、手动替换和恢复到旧版。
- `Ctrl+C` 或关闭终端后 backend 退出且端口释放。
- 分别验证已安装和未安装 Whisper 组件时的状态提示。

## 4. 备份、恢复与回滚冒烟测试

Linux 构建会自动运行下列演练。在保留完整 Git 历史的仓库根目录也可手动复现，
最后一个参数可改为从候选 ZIP 解压出的可执行文件路径。

```bash
uv run --locked --group build python scripts/verify_lite_upgrade.py backend/dist/audux-lite
```

脚本从 Git 读取 `0.9.0-beta.1` 和 `1.0.0` 的后端代码，在独立的临时主目录生成资料库、
音频和快照。用打包版读取、编辑并重启，分别恢复手动快照与 `pre_update` 快照，再用旧版
后端打开。核对业务表、全文检索、媒体内容、恢复前安全快照和 SQLite 完整性。

使用 schema v6 的临时测试数据：

- 手动备份执行 `PRAGMA quick_check` 返回 `ok`。
- 音频、标签、playlist、transcript、任务历史和设置仍可读取。
- 搜索可用；必要时在设置中重建 FTS 索引。
- 不同 schema 的数据库和快照应被拒绝，且原数据库不被修改。
- 在设置中创建并校验一个手动数据库快照，修改临时标签、Playlist 和 Transcript 后
  执行恢复，确认重启后数据回到快照状态。
- 恢复前自动生成 `database.pre-restore-*.sqlite`；损坏快照、较新 schema、活动任务和
  空间不足均应在切换前被拒绝。
- Lite 保留待恢复请求并明确提示手动重启。
- 模拟目标库初始化失败时自动换回恢复前快照，并在设置中显示 rolled_back 结果。
- 用 `0.9.0-beta.1` 和 `1.0.0` 的 schema v6 数据启动 Lite，确认无需迁移且数据未被改写；再按
  [兼容性契约](../reference/compatibility.md#弃用备份与回滚)用 `pre_update` 快照演练回滚。

## 5. Backend 生命周期与 Provider

- 先占用默认端口 `8765` 再启动应用，确认 Lite 自动选择其他回环端口。
- 退出服务并确认备用端口释放。
- Lite 在未安装组件时明确提示，不创建本地转写任务。
- 正式发布前，用 `AUDUX_WHISPER_MANIFEST_URL` 指向受信 HTTPS 镜像或本机回环服务上的
  签名候选清单 `whisper-components.json`，将签名和三份 Whisper ZIP 放在同一目录。
  下载并验证 `whisper-components.json.sig`、校验 ZIP 与可执行文件哈希
  并安装 Whisper companion，完成一次本地转写。
- 分别篡改 manifest、`.sig`、ZIP、可执行文件和 descriptor 声明大小，确认安装在替换现有
  component 前失败；已安装 component 被修改后不得继续作为可用 companion。
- 首次模型下载写入 `models/faster-whisper/`；移除/重装组件后模型缓存仍保留。
- 取消运行中的本地转写后 companion 子进程退出，任务最终为 canceled。
- External ASR 使用 mock/测试服务完成一次 multipart 上传并写入 transcript。
- 设置页确认 Silero VAD、ONNX Runtime CPU provider、FFmpeg 和 ffprobe 均可用；用包含
  明显停顿的长音频确认切片边界落在非语音区间，取消 VAD 中的任务后 FFmpeg 子进程退出。
- 解包或运行 Lite，确认包含 `silero_vad_16k_op15.onnx`，并且模型 SHA-256
  校验通过；离线环境不得尝试下载 VAD 模型或 runtime。
- 非 loopback ASR 和 LLM endpoint 仍显示隐私警告并需要显式允许。

## 6. v2.0 归档、诊断与长期运行门槛

- 核对归档 manifest、哈希与计数。确认排除服务商设置、本地 Token 文件、绝对媒体路径字段与日志，
  合成的自由文本仍保留。导入和导出分别验证 ZIP 和解压 JSON 总量的 64 MiB 限制。快照须保密。
- 在空临时资料库执行归档 dry-run 和全量导入；确认所有音频标记为待重新关联，Transcript
  revisions、章节、Tag、Playlist、保存视图、质量 issue 和 Agent 审计完整，FTS 可用。
- 对非空资料库、损坏 zip、额外 zip member、较旧/较新 schema、修改后的 pending import 和
  ID 冲突执行导入，确认全部在事务写入前被拒绝。
- 生成诊断包并确认只包含白名单配置、版本、平台、任务状态摘要和完整性结果，不含完整
  Transcript、日志、凭据、Token 或用户绝对路径。
- Lite 与 MCP 各持续运行至少 8 小时；期间执行休眠/恢复、默认端口冲突、
  Provider 断连、千条以上资料库检索、任务取消、Agent 恢复和正常退出。记录峰值内存、残留
  子进程、失败任务和恢复结果。
- Linux、Windows、macOS 分别从目标系统构建并执行上述 smoke；检查发布包不含 debug
  placeholder，MCP `--mcp` 入口和可选 Whisper component 均可运行。

## 7. 记录验收与公开发布

1. 在同一 `main` 提交运行 **Record Lite release evidence**，填入无签名和签名构建的运行 ID。
   Linux x64、Windows x64、macOS arm64 各填五个整数，依次为 Lite 分钟数、MCP 分钟数、
   峰值内存 MiB、残留子进程数、失败任务数，用英文逗号分隔，不加空格。两项运行时间各至少
   480 分钟，峰值内存须大于零，残留进程数须为零。失败数包含主动制造的故障。
   解决意外失败，确认三平台均完成冒烟、恢复等清单项目后再勾选通过。
2. 复核 Actions 摘要并保留运行链接。工作流核验构建任务、提交和填报门槛，测量数据和恢复结果
   由维护者人工确认。记录前若 `main` 已变化，请针对新提交重新演练并验收。
3. 仅由指定标签维护者在 `main` 历史中已验收的提交上创建与 `VERSION` 一致的稳定版标签
   `v2.<minor>.<patch>`。标签工作流在签名前要求同一 SHA 有成功的验收记录，重新构建并完整验证
   发布文件，创建草稿，再将下载的文件与已验证的 `SHA256SUMS` 比对后发布。
4. 把九个公开文件重新下载到新目录，使用第 2 节的命令再次完整验证，检查许可清单及各平台启动结果。
   保留发布记录并遵循[兼容性契约](../reference/compatibility.md)。
