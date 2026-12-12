# Dependency advisories

[Reference and stability](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/reference/security-advisories.md)

Review changes to `uv.lock` and `frontend/package-lock.json` with the corresponding Python
and npm advisories. Retain evidence of affected versions, exposure, mitigation and a review date
for any temporary exception.

## Retired exception

The previous desktop build used an exception for RUSTSEC-2024-0429 in its Linux GTK dependency
chain. Lite no longer builds that host or consumes its lockfile. This retires the exception for
new builds. For earlier binaries, see the [original review](https://github.com/luke-tangh/audux/issues/26).
