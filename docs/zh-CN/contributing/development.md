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

在 SQL 中关联带排名的搜索结果，再计数、排序和分页。通过 `PATCH /playlists/{playlist_id}/items/{item_id}/position`
移动单个播放列表成员，指定方向或一个参照成员即可。原有的全量排序接口仍接受完整成员序列。

轮询 `/agent/runs/{id}/status` 和 `/organization-runs/{id}/status` 查看进度。整理任务使用
`?overview=true` 获取含失败目标和前 50 条建议的概览，后续通过 `/organization-runs/{id}/proposals`
的 `limit` 和 `offset` 参数分页。默认详情仍保留完整审计记录。下方规模演练会检查 1 万个目标预检时的 SQL
调用次数，以及 5 万条合成音频全部命中时的搜索结果。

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
Squash 合并后在同一 `main` 提交完成两次手动构建和三平台验收记录，再打标签。功能分支构建不计入。
