# 依赖安全公告

[参考与稳定契约](README.md) · [中文文档首页](../README.md) · [English](../../en/reference/security-advisories.md) · 简体中文

审查 `uv.lock` 和 `frontend/package-lock.json` 的改动时，核对相应的 Python 和 npm 安全公告。
临时例外需记录受影响的版本、可达性、缓解措施和复核时间。

## 已结束的例外

此前 Linux 桌面版的 GTK 依赖链涉及 RUSTSEC-2024-0429。Lite 已移除旧桌面宿主及其依赖锁文件，
新构建不再使用该例外。历史版本的评估记录见[原始跟踪事项](https://github.com/luke-tangh/audux/issues/26)。
