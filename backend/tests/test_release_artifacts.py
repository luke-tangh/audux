import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from build_whisper_manifest import build_manifest
from release_artifacts import (
    CHECKSUMS_NAME,
    PLATFORMS,
    assemble_release,
    stage_platform,
    validate_whisper_descriptor,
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

    executable_name = f"audux-whisper{spec.executable_suffix}"
    executable = b"whisper"
    whisper = root / f"backend/dist/whisper-components/audux-whisper-{spec.target}.zip"
    _write_zip(
        whisper,
        {
            executable_name: executable,
            "LICENSE": b"license",
            "THIRD_PARTY_NOTICES.txt": b"notices",
        },
    )
    descriptor = {
        "target": spec.target,
        "asset_name": whisper.name,
        "archive_sha256": hashlib.sha256(whisper.read_bytes()).hexdigest(),
        "archive_size": whisper.stat().st_size,
        "executable_name": executable_name,
        "executable_sha256": hashlib.sha256(executable).hexdigest(),
        "executable_size": len(executable),
    }
    descriptor_path = whisper.parent / f"whisper-component-{spec.target}.json"
    descriptor_path.write_text(json.dumps(descriptor), encoding="utf-8")


@pytest.mark.parametrize("name", PLATFORMS)
def test_stage_platform_includes_only_lite_and_whisper(tmp_path: Path, name: str):
    _write_platform_files(tmp_path, name)
    staged = stage_platform(name, tmp_path / "stage", repository_root=tmp_path)
    target = PLATFORMS[name].target
    assert {path.name for path in staged} == {
        f"audux-lite-{target}.zip",
        f"audux-whisper-{target}.zip",
        f"whisper-component-{target}.json",
    }


def test_missing_lite_license_is_rejected(tmp_path: Path):
    _write_platform_files(tmp_path, "linux-x64")
    archive = next((tmp_path / "backend/dist/browser-lite").glob("*.zip"))
    _write_zip(archive, {"audux-lite": b"lite", "THIRD_PARTY_NOTICES.txt": b"notices"})
    with pytest.raises(ValueError, match="Unexpected members"):
        stage_platform("linux-x64", tmp_path / "stage", repository_root=tmp_path)


def test_whisper_descriptor_rejects_modified_archive(tmp_path: Path):
    _write_platform_files(tmp_path, "linux-x64")
    descriptor = next(
        (tmp_path / "backend/dist/whisper-components").glob("whisper-component-*.json")
    )
    archive = descriptor.parent / json.loads(descriptor.read_text())["asset_name"]
    archive.write_bytes(b"modified")

    with pytest.raises(ValueError, match="size mismatch"):
        validate_whisper_descriptor(descriptor)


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

    metadata = tmp_path / "metadata"
    metadata.mkdir()
    output_names = {
        path.name
        for directory in downloaded.iterdir()
        for path in directory.iterdir()
        if not path.name.startswith("whisper-component-")
    }
    manifest = build_manifest(downloaded, "1.0.0")
    (metadata / "whisper-components.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (metadata / "whisper-components.json.sig").write_text("signature", encoding="utf-8")

    output = tmp_path / "release"
    assembled = assemble_release(
        downloaded,
        metadata,
        output,
        version="1.0.0",
    )

    assert {path.name for path in assembled} == output_names | {
        CHECKSUMS_NAME,
        "whisper-components.json",
        "whisper-components.json.sig",
    }
    assert len(assembled) == 9
    verify_checksums(output)

    next(path for path in output.iterdir() if path.name != CHECKSUMS_NAME).write_bytes(
        b"tampered"
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_checksums(output)

    manifest["components"][PLATFORMS["linux-x64"].target]["archive_sha256"] = "0" * 64
    (metadata / "whisper-components.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="does not match the staged archives"):
        assemble_release(downloaded, metadata, tmp_path / "mismatch", version="1.0.0")

    (downloaded / "audux-linux-x64" / "unexpected.bin").write_bytes(b"stale")
    with pytest.raises(ValueError, match="Unexpected staged assets"):
        assemble_release(downloaded, metadata, tmp_path / "extra", version="1.0.0")


def test_full_verification_binds_signed_manifest_and_all_attestations(
    tmp_path, monkeypatch
):
    import base64
    import subprocess

    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from release_artifacts import _write_checksums, verify_release

    stage = tmp_path / "staged"
    for platform in PLATFORMS:
        _write_platform_files(tmp_path, platform)
        stage_platform(platform, stage / f"audux-{platform}", repository_root=tmp_path)

    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    data = build_manifest(stage, "2.0.0")
    metadata = tmp_path / "metadata"
    metadata.mkdir()

    def sign(directory):
        raw = json.dumps(data).encode()
        (directory / "whisper-components.json").write_bytes(raw)
        (directory / "whisper-components.json.sig").write_bytes(
            base64.b64encode(private.sign(raw))
        )

    sign(metadata)
    output = tmp_path / "release"
    assemble_release(stage, metadata, output, version="2.0.0")
    calls = []
    monkeypatch.setattr(
        subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs))
    )

    def verify():
        verify_release(
            output,
            public_key_pem=public,
            version="2.0.0",
            repo="owner/repo",
            source_sha="a" * 40,
        )

    verify()
    assert len(calls) == 9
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
    with pytest.raises(InvalidSignature):
        verify()
    data["components"][PLATFORMS["linux-x64"].target]["archive_sha256"] = "0" * 64
    sign(output)
    _write_checksums(output)
    with pytest.raises(ValueError, match="hash mismatch"):
        verify()
