import zipfile
from pathlib import Path

import pytest

from release_artifacts import (
    CHECKSUMS_NAME,
    PLATFORMS,
    assemble_release,
    stage_platform,
    verify_checksums,
)


def _write_zip(path: Path, files: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)


def _write_platform_files(root: Path, platform: str) -> None:
    spec = PLATFORMS[platform]
    browser = root / f"backend/dist/browser-lite/audux-lite-{spec.target}.zip"
    _write_zip(
        browser,
        {
            f"audux-lite{spec.executable_suffix}": b"browser-lite",
            "LICENSE": b"license",
            "THIRD_PARTY_NOTICES.txt": b"notices",
        },
    )


@pytest.mark.parametrize("name", PLATFORMS)
def test_stage_platform_includes_only_lite(tmp_path: Path, name: str):
    _write_platform_files(tmp_path, name)
    staged = stage_platform(name, tmp_path / "stage", repository_root=tmp_path)
    target = PLATFORMS[name].target
    assert {path.name for path in staged} == {
        f"audux-lite-{target}.zip",
    }


def test_missing_lite_license_is_rejected(tmp_path: Path):
    _write_platform_files(tmp_path, "linux-x64")
    archive = next((tmp_path / "backend/dist/browser-lite").glob("*.zip"))
    _write_zip(archive, {"audux-lite": b"lite", "THIRD_PARTY_NOTICES.txt": b"notices"})
    with pytest.raises(ValueError, match="Unexpected members"):
        stage_platform("linux-x64", tmp_path / "stage", repository_root=tmp_path)


def test_assemble_release_enforces_complete_set_and_checksums(tmp_path: Path):
    downloaded = tmp_path / "downloaded"
    for platform in PLATFORMS:
        platform_root = tmp_path / f"source-{platform}"
        _write_platform_files(platform_root, platform)
        stage_platform(
            platform,
            downloaded / f"audux-{platform}",
            repository_root=platform_root,
        )

    output = tmp_path / "release"
    assembled = assemble_release(downloaded, output)
    assert {path.name for path in assembled} == {
        *(f"audux-lite-{spec.target}.zip" for spec in PLATFORMS.values()), CHECKSUMS_NAME,
    }
    assert len(assembled) == 4
    verify_checksums(output)

    next(path for path in output.iterdir() if path.name != CHECKSUMS_NAME).write_bytes(
        b"tampered"
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_checksums(output)

    (downloaded / "audux-linux-x64" / "unexpected.bin").write_bytes(b"stale")
    with pytest.raises(ValueError, match="Unexpected staged assets"):
        assemble_release(downloaded, tmp_path / "extra")


def test_full_verification_binds_all_attestations(
    tmp_path, monkeypatch
):
    import subprocess

    from release_artifacts import _write_checksums, verify_release

    stage = tmp_path / "staged"
    for platform in PLATFORMS:
        _write_platform_files(tmp_path, platform)
        stage_platform(platform, stage / f"audux-{platform}", repository_root=tmp_path)

    output = tmp_path / "release"
    assemble_release(stage, output)
    calls = []
    monkeypatch.setattr(
        subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs))
    )

    def verify():
        verify_release(
            output,
            repo="owner/repo",
            source_sha="a" * 40,
        )

    verify()
    assert len(calls) == 4
    assert {Path(args[3]) for args, _ in calls} == set(output.iterdir())
    for args, kwargs in calls:
        assert args[:3] == ["gh", "attestation", "verify"]
        assert args[4:] == [
            "--repo",
            "owner/repo",
            "--signer-workflow",
            "owner/repo/.github/workflows/release.yml",
            "--source-digest",
            "a" * 40,
        ]
        assert kwargs["check"]

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "gh")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        verify()
    (output / "whisper-components.json").write_bytes(b"{}")
    _write_checksums(output)
    with pytest.raises(ValueError, match="Unexpected public release asset set"):
        verify()
