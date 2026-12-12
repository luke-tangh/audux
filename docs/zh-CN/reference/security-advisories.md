# 依赖安全公告

[参考与稳定契约](README.md) · [中文文档首页](../README.md) · [English](../../en/reference/security-advisories.md) · 简体中文

审查 `uv.lock` 和 `frontend/package-lock.json` 的改动时，核对相应的 Python 和 npm 安全公告。
临时例外需记录受影响的版本、可达性、缓解措施和复核时间。

## HTTPS 信任库与构建检查

请使用 Python 3.12.16 及以上的 3.12.x 版本和 uv 0.13.6 及以上版本。更新 certifi 后，
重新构建 Lite 和 Whisper。打包时会比对程序内置证书包与已安装的 certifi，并拒绝含有
emSign ECC Root CA - G3 指纹的证书包。详见 [Python 安全建议](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)
和 [certifi 公告](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)。

质量检查包括 `uv audit --locked --preview-features audit-command` 和在 `frontend/` 下执行的 `npm audit`。
CodeQL 会在创建或更新 PR、向主要开发分支推送及每周定时任务中扫描 Python、JavaScript/TypeScript 和 GitHub Actions。

## 已结束的例外

此前 Linux 桌面版的 GTK 依赖链涉及 RUSTSEC-2024-0429。Lite 已移除旧桌面宿主及其依赖锁文件，
新构建不再使用该例外。历史版本的评估记录见[原始跟踪事项](https://github.com/luke-tangh/audux/issues/26)。
