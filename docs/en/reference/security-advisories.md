# Dependency advisories

[Reference and stability](README.md) · [English documentation home](../README.md) ·
[简体中文](../../zh-CN/reference/security-advisories.md)

Review changes to `uv.lock` and `frontend/package-lock.json` with the corresponding Python
and npm advisories. Retain evidence of affected versions, exposure, mitigation and a review date
for any temporary exception.

## HTTPS trust and build checks

Use Python 3.12.16 or later in the 3.12 series and uv 0.13.6 or later. Rebuild both
executables after a certifi update. Packaging checks the embedded CA bundle against the
installed copy and rejects the emSign ECC Root CA - G3 fingerprint. See the
[Python guidance](https://discuss.python.org/t/information-for-python-users-regarding-emudhra-emsign-ca-certificate-security-incident/109576)
and [certifi advisory](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2).

The quality gates run `uv audit --locked --preview-features audit-command` and `npm audit` (in `frontend/`).
CodeQL scans Python, JavaScript/TypeScript and GitHub Actions on pull requests, pushes to
the main development branches and a weekly schedule.

## Retired exception

The previous desktop build used an exception for RUSTSEC-2024-0429 in its Linux GTK dependency
chain. Lite no longer builds that host or consumes its lockfile. This retires the exception for
new builds. For earlier binaries, see the [original review](https://github.com/luke-tangh/audux/issues/26).
