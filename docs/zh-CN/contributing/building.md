# 构建与发布验证

[开发与贡献](README.md) · [中文文档首页](../README.md) · [English](../../en/contributing/building.md) · 简体中文

## browser-lite

请在目标操作系统上构建。Lite 包含 React 界面、Python 本机服务、Silero VAD 模型和 ONNX Runtime CPU。
本地 Whisper 转写通过单独下载的可选组件提供。在仓库根目录执行以下命令。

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
Whisper 仍通过可选 companion 安装。

## Whisper companion

单独构建当前平台的可选 companion：

```bash
uv sync --locked --extra asr --group build
uv run --locked --extra asr --group build python backend/build_whisper_companion.py
```

产物位于 `backend/dist/whisper-components/`，包括平台 ZIP 和 descriptor。内部构建流程会
汇总生成 `whisper-components.json`。默认下载地址指向与应用版本一致的 GitHub Release；
开发或镜像测试可通过 `AUDUX_WHISPER_MANIFEST_URL` 指定 HTTPS manifest。客户端只接受由
内置 Ed25519 公钥验证通过的 `whisper-components.json` 和同路径
`whisper-components.json.sig`；ZIP 和其中的可执行文件还会分别校验大小与 SHA-256。

首次公开发布前生成独立的 Whisper 清单签名密钥：

```bash
openssl genpkey -algorithm Ed25519 -out audux-whisper-manifest-private.pem
openssl pkey -in audux-whisper-manifest-private.pem \
  -pubout -out audux-whisper-manifest-public.pem
```

将两个 PEM 文件的完整内容分别配置为 `release` Environment secrets：

- `AUDUX_WHISPER_MANIFEST_PRIVATE_KEY`
- `AUDUX_WHISPER_MANIFEST_PUBLIC_KEY`

公开标签构建缺少公钥会直接失败，发布任务缺少私钥或签名失败也不会创建 Release。私钥不得
提交到仓库；公钥会在构建时嵌入 Lite。轮换密钥需要先发布同时
信任新旧公钥的兼容版本，不能直接替换现有密钥。

## 发布流程

`Internal Builds and Lite Release` 工作流执行质量检查，在 Linux x64、Windows x64 与 macOS
Apple Silicon 各自的运行器上构建。每个 ZIP 只含一个可执行文件、`LICENSE` 和
`THIRD_PARTY_NOTICES.txt`。Lite 包含 Python 与 npm 许可清单，Whisper 组件包含 Python 许可清单。

1. 从 `main` 或功能分支手动运行并设置 `signed_preflight=false`，使用无密钥的 `internal-build`
   环境。每个平台暂存 Lite ZIP、Whisper ZIP 和内部组件描述文件。手动运行时请选择分支。
2. 从 `main` 手动运行并设置 `signed_preflight=true`，使用 `release` 环境。预演和正式发布
   都会在构建前检查本版本的中英文发布说明是否存在且非空。工作流对 Whisper
   清单签名并验签，汇总[发布清单](release-checklist.md)列出的 9 个文件，生成来源证明并保留候选包，不公开发布。
3. 公开发布须使用与 `VERSION` 一致的稳定标签 `v2.<minor>.<patch>`，提交必须位于 `main`
   历史中，并有中英文发布说明。工作流会重新下载草稿中的文件，核对文件集合及 SHA-256 后再发布。

仓库使用 `v2.*.*` 作为发布工作流和 `release` 环境的标签匹配模式。标签规则集保护
`refs/tags/v2.*.*` 的创建、修改和删除。签名环境仅允许上述标签和 `main` 分支。

Ed25519 签名覆盖 Whisper 清单。用户依据 `SHA256SUMS` 校验 Lite 主程序压缩包，手动替换可执行文件。
Windows 和 macOS 可能显示未知发布者提示。
