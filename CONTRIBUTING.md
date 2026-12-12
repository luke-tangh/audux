# Contributing to Audux

[Development and testing](docs/en/contributing/development.md) · [开发与测试](docs/zh-CN/contributing/development.md)

Start from an up-to-date `main` and use a short-lived branch. Follow the
[repository guidelines](AGENTS.md) and the validation matrix in the development guide.
Include regression tests and update both languages when behavior changes.

Open a PR against `main` with the checks run, skipped platforms, risks and recovery steps.
Keep it up to date and resolve review threads. All five required checks must pass.
Only Squash merge is enabled, including for auto-merge. Merging does not publish a release.

从最新的 `main` 创建短期分支，遵循[仓库规则](AGENTS.md)和开发指南中的验证矩阵。
行为变更请补充回归测试并同步中英文文档。向 `main` 提交 PR，列出实测范围、跳过的平台、
风险与恢复措施。保持分支同步，解决所有评审讨论，通过五项必需检查后仅使用 Squash 合并，
也可启用自动合并。发布另走[发布清单](docs/zh-CN/contributing/release-checklist.md)。

See the [release checklist](docs/en/contributing/release-checklist.md) for publication.
Report vulnerabilities privately through [SECURITY.md](SECURITY.md). 安全问题请通过该私密渠道报告。
