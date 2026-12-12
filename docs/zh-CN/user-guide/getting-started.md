# 安装与快速上手

[用户指南](README.md) · [中文文档首页](../README.md) · [English](../../en/user-guide/getting-started.md) · 简体中文

> 本页适用于 Lite 2.0.0 源码候选版。下载前请确认发布标签。v1.0.0 的 Lite 压缩包沿用相同的
> 文件名，但不支持 `--stop` 和 `--mcp`。若发布页还没有 v2，请[从源码启动](../contributing/building.md#browser-lite)。

Audux Lite 在本机启动服务，通过浏览器使用。请从 [GitHub Releases](https://github.com/luke-tangh/audux/releases)
下载[适合本机平台](../reference/compatibility.md)的 Lite ZIP，根据同一版本的 `SHA256SUMS`
校验文件。运行打包版无需安装 Python 或 Node.js。Windows 和 macOS 可能显示未知发布者警告。

## 启动 Lite

解压适合本机的 `audux-lite-<target-triple>.zip`，在终端运行 `./audux-lite`（Windows
PowerShell 使用 `.\audux-lite.exe`）。浏览器会自动打开，也可以手动打开终端显示的本机地址。
请保留启动终端。再次运行 Lite 会打开同一数据目录中已经运行的服务。仅关闭标签页时，
后台任务继续运行。使用 `--no-browser` 可在终端查看地址而不打开新标签页。

要退出，请先保存其他标签页的修改，再点击侧栏底部的电源按钮“退出 Audux”并确认。
Lite 会保存当前播放位置和偏好，再停止本机服务。也可在另一个终端用相同数据目录运行
`./audux-lite --stop`。请先关闭文件选择窗口，等待任务结束或取消任务后再退出。
启动终端的 `Ctrl+C` 仍可直接停止服务。已安排的数据库恢复会在下次启动时执行。

### 从旧桌面版切换到 Lite

桌面版已停止支持。旧版检查更新可能报错，请手动下载 Lite ZIP。

1. 在旧版完成或取消任务，处理待恢复请求，在“设置 → 维护”创建并校验数据库快照。
   保留旧程序和原始音频，完全退出旧版和旧 MCP 进程。不要让两版同时打开同一资料库。
2. 在同一系统账户下启动 Lite。使用默认目录 `~/.audux/` 时，`0.9.0-beta.1` 和
   `1.0.0` 的 schema v6 资料库可直接打开，无需导出、导入或重新扫描。如果看到空库，
   请先退出并检查账户和 `AUDUX_DATA_DIR`，暂时不要添加媒体目录。
3. 核对播放位置、标签、播放列表、转写版本、搜索和服务设置。旧窗口本地保存的主题、
   语言、音量和播放队列不会自动带入。需要 MCP 时，把客户端命令改为新程序的完整路径，
   参数为 `--mcp`，并沿用相同的数据目录。
4. 如需撤销试用期间的更改，在 Lite 中[恢复旧快照](data-and-security.md#数据库快照与恢复)，
   手动重启确认成功，再退出 Lite 并打开旧版。若 Lite 拒绝打开数据库，保留全部文件并
   改用创建该库的版本，切勿删除数据库重试。

### 选择目录和音频文件

在首次使用向导或“设置 → 资料库”点击“选择文件夹”。要重新关联音频，请在音频详情的
“文件”页点击“选择”。对话框只将本机路径填入输入框，取消会保留原值。确认路径后再添加
目录或提交重新关联。若没有选择按钮或对话框打不开，可直接粘贴完整路径。
请使用不含 `..` 的绝对路径。如果文件夹链接指向其父目录之外的位置，请直接选择目标目录。
重新关联的文件在解析链接后也必须位于已配置的资料库内。

### 手动更新 Lite

1. 在“设置 → 更新”点击“检查更新”，向 GitHub 查询最新稳定版。若发现新版，核对页面
   显示的本机压缩包名称。检查失败时可通过“打开官方下载页”自行查看。
2. 从对应版本的发布页下载 Lite ZIP 和 `SHA256SUMS`，核对 ZIP 的 SHA-256。若缺少
   本机压缩包、校验清单或校验结果不匹配，请保留当前版本。
3. 等待任务完成，点击“创建升级前安全快照”。也可以在“设置 → 维护”中手动创建并校验
   数据库快照。快照不包含原始音频。校验通过后，保留旧版程序，选择“退出 Audux”。
4. 等服务停止后解压并启动新版，沿用原数据目录。若需回滚，退出新版，用与快照兼容的
   旧版程序按[恢复说明](data-and-security.md#数据库快照与恢复)操作。恢复会撤销快照之后的资料库更改。

## 开发环境要求

- Python 3.12（项目声明范围为 `>=3.12.16,<3.13`）
- [uv](https://docs.astral.sh/uv/) 0.13.6+
- Node.js 22.22.2+ 的 22.x、24.15.0+ 的 24.x，或 26+

请使用当前系统的 Node.js 和 npm。在 WSL 中单独安装依赖，避免复用 Windows 下的 `node_modules`。

## 安装依赖

在仓库根目录安装后端与测试依赖：

```bash
uv sync --locked --group test
```

如果需要直接在开发环境运行 faster-whisper：

```bash
uv sync --locked --extra asr
```

安装前端依赖：

```bash
cd frontend
npm ci
```

受限环境中若 uv 默认缓存不可写，使用：

```bash
UV_CACHE_DIR=/tmp/audux-uv-cache uv sync --locked --group test
```

## 浏览器开发模式

先在仓库根目录启动 FastAPI：

```bash
AUDUX_ALLOWED_ORIGINS=http://127.0.0.1:5173 \
  uv run --locked python backend/run.py
```

默认健康检查地址是 `http://127.0.0.1:8765/health`。另开终端启动 Vite：

```bash
cd frontend
npm run dev
```

打开 `http://127.0.0.1:5173` 即可热更新前端。要测试文件选择、更新查询和退出服务等功能，
请[构建并启动 Lite](../contributing/building.md#browser-lite)，让页面和 API 使用同一本机端口。

## 首次使用

1. 在首次使用向导中选择本地音频目录或粘贴完整路径，如 `C:\Music` 或 `/home/me/Music`，再点击“添加并开始扫描”。
2. Audux 创建媒体库并在后台扫描；首批结果出现后即可浏览和播放。
3. 在设置中按需安装 Whisper companion 或配置外部 ASR / LLM。
4. 使用 Tag、Playlist、保存视图和批量操作整理资料库。
5. 在维护设置中创建数据库快照。快照可能含 API 密钥，请妥善保管，原始音频需另行备份。

Audux 只读取媒体库中的原始音频。移除媒体库目录、Playlist 或应用本身，不应删除或修改
原始文件。

## 下一步

- [修订转写、审批变更与迁移资料库](workflows.md)
- Provider 和 MCP：[AI、ASR 与 MCP 配置](configuration.md)
- 数据位置、备份和隐私：[数据与安全](data-and-security.md)
- 常见启动问题：[故障排查](troubleshooting.md)
