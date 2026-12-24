# 构建与发布验证

[开发与贡献](README.md) · [中文文档首页](../README.md) · [English](../../en/contributing/building.md) · 简体中文

## browser-lite

请在目标操作系统上构建。Lite 包含 React 界面、Python 本机服务、Silero VAD 模型和 ONNX Runtime CPU。
转写使用独立部署的兼容接口。在仓库根目录执行以下命令。

```bash
npm --prefix frontend ci
npm --prefix frontend run build
uv run --locked python backend/run_browser_lite.py --no-browser
```

打开终端显示的地址。前端修改后需重新构建。Lite 只读取 `frontend/dist-lite/`，
`npm run build:browser-lite` 仍可作为 `npm run build` 的别名。按 `Ctrl+C` 停止服务后，可在仓库根目录打包单文件。

```bash
uv run --locked --group build python backend/build_browser_lite.py
```

产物位于 `backend/dist/browser-lite/`：

```text
audux-lite-<target-triple>[.exe]
audux-lite-<target-triple>.zip
```

源码入口和压缩包中的 `audux-lite` 默认在 `127.0.0.1` 选择空闲端口并打开浏览器。

- `--port 9123` 指定端口，优先于 `AUDUX_BROWSER_PORT`，有效范围为 1–65535。
- `--no-browser` 或 `AUDUX_BROWSER_OPEN=0` 关闭自动打开浏览器的行为。
- `--version` 显示版本并退出。
- 单独使用 `--stop` 请求退出当前数据目录的 Lite 服务。有活动任务时会拒绝退出。
- 单独使用 `--mcp` 启动[只读 MCP 服务](../user-guide/configuration.md)，无需前端或 HTTP 端口。

同一 `AUDUX_DATA_DIR` 内的 Lite 服务由操作系统文件锁保护。重复启动会核对正在运行的实例，
复用其地址，即使新命令指定了其他端口。MCP 不占用此锁。不同数据目录可以分别启动。

Lite 通过本机服务打开系统选择窗口。Windows 使用 Windows PowerShell 和 Windows Forms，
macOS 使用 `osascript`，Linux 图形会话优先使用 `zenity`，其次使用 `kdialog`，有 X11
显示时还可使用 Tk 的 `wish`。缺少可用工具时仍可手动输入完整路径。每个 Lite 实例一次
只打开一个对话框，关闭页面或等待三分钟会取消选择。

Lite 仅在用户点击“检查更新”时查询 GitHub Releases，更新需[手动执行](../user-guide/getting-started.md#手动更新-lite)。
## 发布流程

`Internal Builds and Lite Release` 工作流执行质量检查，在 Linux x64、Windows x64 与 macOS
Apple Silicon 各自的运行器上构建。每个 ZIP 只含一个可执行文件、`LICENSE` 和
`THIRD_PARTY_NOTICES.txt`。Lite 包含 Python 与 npm 许可清单。

1. 功能分支的无签名构建可用于开发。Squash 合并后，在 **同一 main 提交** 上手动运行两次，
   先设 `signed_preflight=false`（`internal-build`），再设 `signed_preflight=true`（`release`）。
   两次都不会公开发布。第二次沿用 `signed_preflight` 参数名，要求中英文发布说明，汇总三份
   ZIP 和 `SHA256SUMS`，生成并逐一验证四个文件的 GitHub 来源证明。候选产物保留 14 天。
2. 按[发布清单](release-checklist.md)核对候选包。标签工作流会自动查找同一提交的两次成功构建，
   分别核对三平台任务，并检查第二次构建的汇总及来源证明。无需填报运行 ID、人工验收结果或运行时长。
3. 标签规则集限制 `v1.*.*`、`v2.*.*` 的创建、更新与删除，仅指定的例外账户可以绕过。
   `release` 环境仅允许 `main` 和 `v2.*.*`，未设人工审批人。只有与 `VERSION` 一致、
   位于 `main` 历史上的 v2 稳定标签才能发布。工作流重新构建并验证产物，发布前将重新下载的
   草稿文件与已验证的校验清单比对。

用户依据 `SHA256SUMS` 校验 Lite 压缩包并手动替换程序。
Windows 和 macOS 可能显示未知发布者提示。
