# 开发环境与测试

[开发与贡献](README.md) · [中文文档首页](../README.md) · [English](../../en/contributing/development.md) · 简体中文

Audux Lite 在同一本机进程中提供 React 前端和 FastAPI 服务。跨层改动需要同步更新 API schema、共享 TypeScript 类型、实现和测试。

## 仓库分层

| 路径 | 职责 |
| --- | --- |
| `frontend/src/` | React UI、hooks、共享类型和经 `api.ts` 集中的 HTTP 客户端 |
| `frontend/tests/visual/` | Playwright 工作流、可访问性与截图测试 |
| `backend/app/routes/` | 薄 HTTP request / response 层 |
| `backend/app/modules/` | 转录请求校验、限定范围的检索与事务内搜索索引更新 |
| `backend/app/services/` | 可复用业务逻辑与安全边界 |
| `backend/app/worker_supervisor.py` 和 `task_runtime.py` | 后台任务生命周期、带条件的状态更新和阻塞调用 |
| `backend/app/tasks.py`、`agent_tasks.py` 和 `organization_tasks.py` | AI 与转写任务、Agent 运行和批量整理阶段 |
| `backend/app/provider_runtime.py` | 模型适配、端点授权、能力检查与取消 |
| `backend/tests/` | pytest 单元与 API 集成测试 |
| `backend/run_browser_lite.py` | 本机监听、浏览器启动、退出和 MCP |
| `backend/build_browser_lite.py` | Lite 可执行文件与 ZIP 打包 |

## 后台任务与大型资料库

在数据库事务外调用模型。每个阻塞批次独立使用一个数据库会话。写入前确认任务仍在运行、输入修订仍为当前版本。
将结果、索引更新和完成状态一起提交。保留取消请求，直到执行任务的后台进程确认。取消重新转写后，旧修订仍可能可用。
内容筛选使用 `has_current_transcript()`，进度显示使用任务状态。

Agent 检索使用独立读快照，取消请求提交后通知执行中的 SQLite 查询。记录结果及发送给服务商前，
都要重新核对运行状态、范围和证据。写入终态遇到锁冲突时，用新事务重试收尾，避免重复调用服务商。
Agent 检索演练使用 10 万条合成录音和 100 万个分段，分别统计仅在转写中出现的词在元数据和分段查询中的耗时。
快速检查可传入 `--recordings 100`。

在 SQL 中关联带排名的搜索结果，再计数、排序和分页。通过 `PATCH /playlists/{playlist_id}/items/{item_id}/position`
移动单个播放列表成员，指定方向或一个参照成员即可。原有的全量排序接口仍接受完整成员序列。

轮询 `/agent/runs/{id}/status` 和 `/organization-runs/{id}/status` 查看进度。整理任务使用
`?overview=true` 获取含失败目标和前 50 条建议的概览，后续通过 `/organization-runs/{id}/proposals`
的 `limit` 和 `offset` 参数分页。默认详情仍保留完整审计记录。下方规模演练会检查 1 万个目标预检时的 SQL
调用次数，以及 5 万条合成音频全部命中时的搜索结果。

显示的范围、审批页和相应版本必须来自同一份 SQLite 读快照，取得写锁后再次核验版本。
会话详情通过 `before_message_id` 向前分页，整理失败记录通过 `/failures` 的 `limit` 与
`offset` 分页。规模演练会检查一万条目标在全部成功、部分失败和全部失败时的概览大小。

删除会话、整份转写、标签或整理历史前，在目标路径后加 `/deletion-preview` 发起 GET。把响应的
`revision` 作为 `expected_revision` 放入 DELETE 请求体。转写还需提交预览中的 `media_version` 和
`expected_revision_id`。删除 `/tags/{tag_id}` 前展示预览中的名称和关联数，即使使用 `force=true`
也必须核对版本。删除 `/organization-runs/{run_id}` 前展示执行次数、建议数和审计记录数，
DELETE 仍要附带 `confirm=true`。
遇到 409 时重新展示影响范围并请用户确认。批量转写提交和重复哈希复核应在获取写锁之前读取文件，
在短写事务内核对数据库身份。发送前仍需核验介质和授权。

`/library-health` 的缺失录音和重复候选分别使用 `after_id` 和 `duplicate_offset`，
从响应读取 `next_missing_id` 和 `next_duplicate_offset`。翻页时带上响应的 `missing_snapshot` 复用文件检查结果，
刷新时省略该参数。缺失记录有 `needs_rescan` 标记或队列跳过原因为 `media_changed` 时，应提示重新扫描目录。
`/library-health/tasks` 的 `limit` 仅限制历史任务。

重新关联时，将所选路径和预览返回的完整 `confirmation` 一并提交，其中包含 `expected_candidate_revision`。
在取得 SQLite 写锁前解析别名、验证内容，读取完成后复核原路径仍缺失且目标身份未变。
在写事务中复核数据库版本和目标路径占用情况。播放队列也要完成全部文件探测后再更新可用性。

## 安装依赖

```bash
# 仓库根目录：基础 backend 与测试依赖
uv sync --locked --group test

# Frontend
cd frontend
npm ci
```

受限环境中对 uv 命令设置 `UV_CACHE_DIR=/tmp/audux-uv-cache`。PyInstaller 完整环境
较大，不应为无关修改安装。

## 开发服务器

```bash
# Backend；默认 127.0.0.1:8765
AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173 \
  uv run --locked python backend/run.py

# Frontend；默认 127.0.0.1:5173
cd frontend
npm run dev
```

Vite 和 FastAPI 分别在两个终端运行。开发客户端默认连接 8765 端口。
单独测试 API 时，可设置 `AUDUX_API_PORT=0` 自动选择空闲端口并在终端显示地址。
`AUDUX_ALLOWED_ORIGINS` 只填写准确的开发页面来源。要验证打包后的流程，在 `frontend/`
运行 `npm run build` 和 `npm run preview`。Lite 在 `src/api.ts` 使用页面来源，无需配置跨域访问。

修改 FastAPI 请求、响应或音频列表参数后，在仓库根目录执行
`uv run --locked python backend/generate_api_types.py`，并提交生成的
`frontend/src/api/generated.ts`。前端在 `frontend/src/types.ts` 中复用这些类型并细化界面状态。
CI 会检查生成文件是否与本地 OpenAPI 一致。

## Backend 验证

从 `backend/` 执行：

```bash
uv audit --locked --preview-features audit-command
uv run --locked --group test ruff check app tests *.py
uv run --locked python generate_api_types.py --check
uv run --locked python evals/v0_6/run_proposal_eval.py
uv run --locked python evals/v0_7/run_retrieval_eval.py
uv run --locked python evals/v0_7/scale_drill.py
uv run --locked python evals/index_writes.py
uv run --locked python evals/agent_search.py

uv run --locked --group test mypy \
  app/worker_supervisor.py app/task_runtime.py app/provider_runtime.py app/db.py app/modules

uv run --locked --group test python -m pytest tests

uv run --locked --group test python -m pytest tests \
  --cov=app --cov-branch \
  --cov-report=term-missing:skip-covered --cov-report=xml \
  --cov-fail-under=70

uv run --locked --group test coverage report --include='app/task_handlers.py' --fail-under=70
uv run --locked --group test coverage report --include='app/provider_runtime.py' --fail-under=70
uv run --locked --group test coverage report --include='app/task_heartbeat.py' --fail-under=60
uv run --locked --group test coverage report --include='app/tasks.py' --fail-under=60
uv run --locked --group test coverage report --include='app/agent_tasks.py' --fail-under=65
uv run --locked --group test coverage report --include='app/organization_tasks.py' --fail-under=55
uv run --locked --group test coverage report --include='app/worker_supervisor.py' --fail-under=90
```

聚焦覆盖门禁用于保护任务执行、心跳、监督恢复以及长时间运行的组织/Agent 工作流，避免
这些关键路径的覆盖缺口被仓库总体平均值掩盖。

测试基础设施在收集前把 `AUDUX_DATA_DIR` 设为进程级临时目录。API 测试应复用
`tests.api_test_support`，不得绕过临时数据库、媒体根、封面、日志和 Token 文件隔离。
应用导入阶段只解析运行路径，目录统一在应用启动阶段创建。

## Frontend 验证

从 `frontend/` 执行：

```bash
npm audit
npm test
npm run test:coverage
npm run typecheck
npm run build
```

逻辑测试使用 colocated `*.test.ts(x)` Vitest 测试。显著 UI、响应式布局、键盘焦点或
可访问性变更还需运行：

```bash
npx playwright install --only-shell chromium
npm run test:visual
```

视觉测试默认 mock 本地 API；失败产物不得包含真实 Token、API Key、用户媒体或数据库。

## 按改动选择检查

| 改动 | 最低验证 |
| --- | --- |
| Backend | 聚焦 pytest，再运行完整 backend coverage |
| Frontend 逻辑 | 聚焦 Vitest、`npm test`、typecheck、build |
| Frontend 样式 | typecheck、build；显著布局再跑 Playwright |
| API 契约 | Backend tests + Frontend Vitest、typecheck、build |
| 数据库、任务、安全、路径、Token | 聚焦回归测试 + 完整 backend coverage |
| 打包和发布 | 在各目标系统[构建 Lite](building.md)并校验 ZIP |

提交前运行 `git diff --check`。不要提交 `frontend/dist-lite/`、`frontend/node_modules/` 或 PyInstaller 的 `build/`、`dist/` 产物。

## 提交变更

1. 同步 `origin`，将本地 `main` 快进至远端最新提交，再为本次变更创建独立分支。
   每个提交聚焦一件事。提交前检查 `git diff --cached` 和 `git diff --cached --check`。
2. 用临时数据运行相关测试。在根目录执行 `uv run --locked --group test python -m pytest scripts`，
   暂存后运行 `python3 scripts/check_private_keys.py`。CI 检查索引中的可疑文件名与 PEM 私钥头，
   其他敏感信息仍需检查差异。文档改动可运行
   `uv run --locked --group test python -m pytest backend/tests/test_documentation.py`。
3. 创建目标为 `main` 的 PR，说明改动、实测范围、跳过的平台、风险和回滚办法。
   日志和截图中不得包含凭据、用户路径或真实资料库数据。
4. 保持分支与主线同步，解决所有评审讨论。五项必需检查分别覆盖后端与检索评测、
   前端测试与构建、Chromium 视觉与无障碍、Windows Lite、macOS Lite。检查失败时在原分支修复。
5. GitHub **仅允许 Squash 合并**，支持自动合并。必须通过 PR，当前单维护者模式要求的
   批准数为 0。必需检查、解决评审讨论、线性历史、禁止强推和删除 `main` 同样适用于管理员。
   合并后 GitHub 自动删除已合并的源分支。快进本地 `main`，运行 `python scripts/clean_local_branches.py`
   预览已确认 PR 合并的分支。仅在确认要删除这些分支时加 `--delete`。

准备新版本时请遵循[发布清单](release-checklist.md)。合并 PR 不会公开发布。
Squash 合并后，在同一 `main` 提交上完成无签名构建和带来源证明的候选构建，再打标签。
标签工作流自动核对两次运行。功能分支构建不计入，人工验收和长期运行测试可按需执行。

## 新存储与接口契约

请使用独立的临时 `AUDUX_DATA_DIR` 初始化 schema v11。请用对应旧版本读取 v6、v7、v8、v9、v10 快照和 v1、v2、v3、v4 归档。
当前可移植归档使用 v5。

- 媒体版本按内容跟踪，与文件位置分开。修订失效、审阅更新和 FTS 刷新在同一事务内完成。
  编辑时先锁定媒体版本，再读取当前修订。预览时用 `admission.py` 绑定文件。
  转写任务复制原文件时计算私有副本的摘要，发布前再次核验原文件。
- 用 `ProviderSettings.read` 一次读取服务地址、授权、模型和凭据。任务记录配置版本，
  运行时凭据只在内存中使用，不写入任务和归档。
- 用 `modules/jobs/analysis.py` 统一分析字段上限、元数据和修订标识。
  预览时没有转写、之后新增转写也属于输入变化，需重新预览。
- 元数据按音频检索。带时间戳的引用要求转写查询词在同一分段命中，资料库列表可以跨段命中。
  运行 `evals/index_writes.py` 检查一万条分段的音频仅命中标题时执行的 SQL 数量。
- `GET /settings` 只返回偏好。`/settings/asr` 和 `/settings/llm` 返回 `items` 和 `revision`。
  每次保存将上次确认的版本作为 `expected_revision` 提交。收到 HTTP 409 时保留草稿，由用户主动重新加载。
  密钥只写不读。`clear` 和 `replace` 成功后，后续保存使用 `keep`。开启远程访问时需确认准确的 `approved_endpoint`。
- 元数据 PATCH、播放进度、播放次数和新建播放事件均需提交 `media_version`。
  `changes` 和 `expected` 必须包含相同的一组字段。收到 HTTP 409 时保留草稿。录音被替换后，旧草稿不可写入新文件。
- 删除录音时请在 JSON 请求体提交 `media_version`。创建或删除转写需要同时提交 `media_version` 和
  `expected_revision_id`。没有当前修订时显式传 `null`，服务端取得写锁后核对条件。
- 接受 AI 结果时请求 `POST /audio-items/{audio_id}/ai-suggestions/accept`，提交 `media_version`、
  `task_id`、`attempt` 和 `kind`。描述需提交 `expected_description`，标签需提交建议中选出的 `tags`。
  服务端重新读取已发布的结果。
- 创建整理任务前请求 `/organization-runs/preview`，提交时带上 `preview_fingerprint`。
  重试预览确认后用 `fingerprint` 查询参数提交，绑定本次确认的文件、标题和修订。
  缺失的修订只能由关联的那次转写任务补齐。只在 `awaiting_review` 状态接受或应用提案，提交
  `pending` 可撤回尚未应用的接受决定。重新生成时旧提案失效，阶段计数清零。完整详情在
  `superseded_proposals` 中保留旧建议。恢复已取消的审阅无需重新生成。
- 新建会话前将所选范围提交到 `POST /agent/scope-preview`。显示返回的名称和数量。
  单选和多选时，将成员版本与选中时保存的媒体版本比较。创建会话时将预览的 `scope_revision`
  作为 `expected_scope_revision` 提交。切换范围时同时提交当前会话的 `expected_scope_revision`
  和新范围预览的 `next_scope_revision`。后续提问使用页面显示的会话版本。
  会话详情返回 `scope_review_required=true` 时，先让用户核对并确认该版本，再在创建运行时提交
  `confirm_scope_change=true`。遇到 `agent.scope_changed` 时保留草稿，刷新范围并等待用户重新确认。
  新会话即使录音数量未变也遵循此规则。若运行因 `agent.evidence_changed` 失败，提示用户重新提问。
- 执行任务时拒绝已失效的筛选引用。从保存视图提交筛选时传入 `saved_view_id`。
  同一计划中重复的播放列表成员请求合并为一项。导出会话时只查询引用对应的运行与录音 ID 组合。
- 单条分析、创建整理任务和重试整理任务分别使用一次性确认，24 小时后失效。预览均用 POST，
  包括 `/organization-runs/{run_id}/retry-preview`。在创建或重试任务的事务内消费确认。
  取消 AI 任务时将显示的 `retry_count` 作为 `expected_attempt` 提交。整理面板和活动中心读取 `can_retry`。
- 写封面时通过查询参数传入 `media_version` 和 `expected_cover_revision`。添加标签时在请求体传入
  `media_version`，移除标签时使用查询参数。批量整理提交以选中录音 ID 为键的 `media_versions`。
  服务端在取得写锁后核对版本。
- 编辑或删除章节、更新质量问题时传入 `expected_revision_id` 和 `expected_updated_at`。
  合并时提交修订 ID 和 `chapter_versions`，其中至少两个不同的章节 ID 分别对应页面显示的更新时间。
  分段播放读取与身份检查使用同一个文件描述符。
- 安排恢复时将预检快照摘要作为 `expected_sha256` 提交。校验发现变化时保留原清单。
  安全重新关联的 `expected_mtime_ns` 在两端都用十进制字符串传递。
- 删除前先读取 `GET /audio-items/{audio_id}/deletion-preview` 或
  `GET /playlists/{playlist_id}/deletion-preview` 并展示影响范围。DELETE 请求体用 `expected_revision`
  传回预览的 `revision`，删除录音还需传入 `media_version`。删除保存视图需传入 `expected_name`
  和 `expected_query_revision`。合并标签需传入 `target_tag_id`、`expected_source_name` 和
  `expected_target_name`。遇到 409 后刷新，重新请用户确认。
- 调用 `GET /library-health` 时，用 `after_id` 传入上一页的 `next_missing_id`。健康面板用
  `/library-health/tasks?detail=panel` 获取哈希结果，用 `detail=status` 轮询进度。手动检查时
  查找重复候选。播放队列偏好使用版本 2，`media_versions` 数组与 `audio_ids` 逐项对应。
- 调用 `PATCH /saved-views/{view_id}` 时，`name` 要带上 `expected_name`，`query` 要带上
  `expected_query_revision`，取值为用户应用视图时的 `query_revision`。排序使用
  `PATCH /saved-views/{view_id}/position`，传入 `direction`（`up` 或 `down`）与
  `expected_neighbor_id`。收到 HTTP 409 时刷新导航并保留本地筛选条件。
- 在同一事务中冻结 Agent 范围和媒体版本。执行前核对证据字段及转写修订。计划对每条音频的同一个元数据字段只能修改一次。
- 单条转写调用 `POST /asr/preview`，请求体携带 `audio_id` 和 `media_version`，
  重试只传 `task_id`。每个指纹只能使用一次，24 小时后失效。
  `POST /audio-items/{audio_id}/analysis-preview` 和 `/audio-items/{audio_id}/file`
  必须传入查询参数 `media_version`，包括分段读取请求。重新定位的请求体还需要
  同时传入 `expected_file_path` 和 `media_version`。
- 提交整理审批决定和按类别应用时，把当前页面的 `review_revision` 作为
  `expected_review_revision`。决定成功后采用返回的新版本。任一页版本不一致时，
  请先刷新审阅内容再决定。若 `title_changed` 为真，允许撤回和拒绝，禁止接受和应用。
- Agent 计划绑定已有标签的编号及名称，新建意图在批准前再次核对是否出现同名标签。
- 向 `/task-batches/preview` 提交页面返回的 `result_revision` 以及相同的筛选条件、播放列表或保存视图。
  版本覆盖生效的筛选条件、播放列表编号、所有匹配页中去重后的录音及其媒体版本。
  可用 `audio_ids` 进一步限定范围。翻页时还应核对 `page_revision`，它记录显示顺序并区分手动列表中的重复条目。
  任一版本不同，都应丢弃混合结果并重新加载，完成后再开放批量操作。展示可处理数量、最多五条样例和
  发送目标，用户确认后再请求 `/task-batches/{batch_id}/submit`。
- 查找重连候选时，将非空的 `next_offset` 作为下次请求的 `offset`。它按已检查文件计数，
  当前页没有可用项时也可能继续前进。对最后选择的路径仍须独立预览和复核。
- 仅当 `can_import` 为真时才暂存可移植归档。确认时配对使用归档编号和指纹。
  导入成功后的 `cleanup_pending` 表示暂存文件尚未清理。目标数据库保存最近一次成功导入的回执，供重试核对。
- 每页最多提交 500 项。24 小时内重发同一批次 ID 可继续尚未提交的分页。若临时故障导致部分失败，
  可在原预览请求中加上 `retry_batch_id`，重新审阅输入和发送目标均未变的失败项。
  收到 409 后应刷新结果并重新审阅。`batch_scopes` 表保存请求摘要，随批次过期清理，不进入可移植归档。
- `frontend/src/api/generated.ts` 包含 OpenAPI 操作映射，可配合 `operationClient` 发起 JSON 请求。
