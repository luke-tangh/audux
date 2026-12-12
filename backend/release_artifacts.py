"""Validate, stage, assemble, and verify Audux release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CHECKSUMS_NAME = "SHA256SUMS"
METADATA_NAMES = {
    "whisper-components.json",
    "whisper-components.json.sig",
}


@dataclass(frozen=True)
class PlatformSpec:
    name: str
    target: str
    executable_suffix: str = ""


PLATFORMS = {
    spec.name: spec
    for spec in (
        PlatformSpec("linux-x64", "x86_64-unknown-linux-gnu"),
        PlatformSpec("windows-x64", "x86_64-pc-windows-msvc", ".exe"),
        PlatformSpec("macos-arm64", "aarch64-apple-darwin"),
    )
}
EXPECTED_TARGETS = {spec.target for spec in PLATFORMS.values()}


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _single_file(root: Path, pattern: str, label: str) -> Path:
    matches = sorted(path for path in root.rglob(pattern) if path.is_file())
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {label}, found {len(matches)}")
    if matches[0].stat().st_size <= 0:
        raise ValueError(f"Release artifact is empty: {matches[0].name}")
    return matches[0]


def _validate_zip_members(archive: Path, expected: set[str]) -> dict[str, bytes]:
    with zipfile.ZipFile(archive) as bundle:
        members = {info.filename for info in bundle.infolist() if not info.is_dir()}
        if members != expected or len(bundle.infolist()) != len(expected):
            raise ValueError(
                f"Unexpected members in {archive.name}: expected {sorted(expected)}, "
                f"found {sorted(members)}"
            )
        content = {name: bundle.read(name) for name in expected}
    empty = sorted(name for name, value in content.items() if not value)
    if empty:
        raise ValueError(f"Empty files in {archive.name}: {empty}")
    return content


def validate_browser_lite_archive(archive: Path, spec: PlatformSpec) -> None:
    expected_name = f"audux-lite-{spec.target}.zip"
    if archive.name != expected_name:
        raise ValueError(f"Unexpected browser-lite archive name: {archive.name}")
    _validate_zip_members(
        archive,
        {
            f"audux-lite{spec.executable_suffix}",
            "LICENSE",
            "THIRD_PARTY_NOTICES.txt",
        },
    )


def validate_whisper_descriptor(descriptor_path: Path) -> dict:
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    return _validate_component(descriptor, descriptor_path.parent)


def _validate_component(descriptor: dict, directory: Path) -> dict:
    required = {
        "target",
        "asset_name",
        "archive_sha256",
        "archive_size",
        "executable_name",
        "executable_sha256",
        "executable_size",
    }
    if not isinstance(descriptor, dict) or set(descriptor) != required:
        raise ValueError("Invalid Whisper descriptor fields")

    target = descriptor["target"]
    matching_specs = [spec for spec in PLATFORMS.values() if spec.target == target]
    if len(matching_specs) != 1:
        raise ValueError(f"Unexpected Whisper target: {target}")
    spec = matching_specs[0]
    expected_asset_name = f"audux-whisper-{target}.zip"
    expected_executable = f"audux-whisper{spec.executable_suffix}"
    if descriptor["asset_name"] != expected_asset_name:
        raise ValueError(f"Unexpected Whisper asset name for {target}")
    if descriptor["executable_name"] != expected_executable:
        raise ValueError(f"Unexpected Whisper executable name for {target}")

    archive = directory / expected_asset_name
    if not archive.is_file():
        raise ValueError(f"Whisper archive not found: {expected_asset_name}")
    if descriptor["archive_size"] != archive.stat().st_size:
        raise ValueError(f"Whisper archive size mismatch: {expected_asset_name}")
    if descriptor["archive_sha256"] != _sha256_file(archive):
        raise ValueError(f"Whisper archive hash mismatch: {expected_asset_name}")

    content = _validate_zip_members(
        archive,
        {expected_executable, "LICENSE", "THIRD_PARTY_NOTICES.txt"},
    )
    executable = content[expected_executable]
    if descriptor["executable_size"] != len(executable):
        raise ValueError(f"Whisper executable size mismatch: {expected_executable}")
    if descriptor["executable_sha256"] != _sha256_bytes(executable):
        raise ValueError(f"Whisper executable hash mismatch: {expected_executable}")
    return descriptor


def _copy_unique(source: Path, output_dir: Path, copied: dict[str, Path]) -> None:
    previous = copied.get(source.name)
    if previous is not None:
        raise ValueError(
            f"Duplicate public release asset name {source.name}: {previous} and {source}"
        )
    destination = output_dir / source.name
    shutil.copy2(source, destination)
    copied[source.name] = source


def _prepare_empty_directory(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise ValueError(f"Output directory must be empty: {path}")
    path.mkdir(parents=True, exist_ok=True)


def _platform_files(
    spec: PlatformSpec, lite_root: Path, whisper_root: Path
) -> tuple[Path, Path, Path]:
    lite = _single_file(
        lite_root, f"audux-lite-{spec.target}.zip", f"{spec.name} Lite archive"
    )
    validate_browser_lite_archive(lite, spec)
    archive = _single_file(
        whisper_root, f"audux-whisper-{spec.target}.zip", f"{spec.name} Whisper archive"
    )
    descriptor = _single_file(
        whisper_root,
        f"whisper-component-{spec.target}.json",
        f"{spec.name} Whisper descriptor",
    )
    if validate_whisper_descriptor(descriptor)["target"] != spec.target:
        raise ValueError(f"Whisper descriptor target mismatch for {spec.name}")
    return lite, archive, descriptor


def stage_platform(
    platform: str,
    output_dir: Path,
    *,
    repository_root: Path = REPOSITORY_ROOT,
) -> list[Path]:
    try:
        spec = PLATFORMS[platform]
    except KeyError as error:
        raise ValueError(f"Unsupported release platform: {platform}") from error

    dist = repository_root / "backend" / "dist"
    selected = _platform_files(spec, dist / "browser-lite", dist / "whisper-components")
    _prepare_empty_directory(output_dir)
    for artifact in selected:
        shutil.copy2(artifact, output_dir / artifact.name)
    return sorted(output_dir.iterdir())


def _validate_metadata(
    metadata_dir: Path, components: dict[str, dict], version: str
) -> list[Path]:
    if {item.name for item in metadata_dir.iterdir()} != METADATA_NAMES:
        raise ValueError("Unexpected release metadata files")
    metadata = [
        _single_file(metadata_dir, name, name) for name in sorted(METADATA_NAMES)
    ]
    whisper = json.loads(
        (metadata_dir / "whisper-components.json").read_text(encoding="utf-8")
    )
    if whisper.get("app_version") != version or whisper.get("schema_version") != 1:
        raise ValueError("Whisper component manifest version mismatch")
    if whisper.get("components") != components:
        raise ValueError(
            "Whisper component manifest does not match the staged archives"
        )
    return metadata


def _write_checksums(output_dir: Path) -> Path:
    files = sorted(
        path
        for path in output_dir.iterdir()
        if path.is_file() and path.name != CHECKSUMS_NAME
    )
    if not files:
        raise ValueError("No release assets available for checksums")
    checksums = output_dir / CHECKSUMS_NAME
    checksums.write_text(
        "".join(f"{_sha256_file(path)}  {path.name}\n" for path in files),
        encoding="utf-8",
    )
    return checksums


def assemble_release(
    input_dir: Path,
    metadata_dir: Path,
    output_dir: Path,
    *,
    version: str,
) -> list[Path]:
    _prepare_empty_directory(output_dir)
    copied: dict[str, Path] = {}
    components: dict[str, dict] = {}
    if {item.name for item in input_dir.iterdir()} != {
        f"audux-{name}" for name in PLATFORMS
    }:
        raise ValueError("Unexpected set of staged platforms")

    for spec in PLATFORMS.values():
        stage_dir = input_dir / f"audux-{spec.name}"
        lite, archive, descriptor = _platform_files(spec, stage_dir, stage_dir)
        if set(stage_dir.iterdir()) != {lite, archive, descriptor}:
            raise ValueError(f"Unexpected staged assets for {spec.name}")
        entry = json.loads(descriptor.read_text(encoding="utf-8"))
        del entry["target"]
        components[spec.target] = entry
        _copy_unique(lite, output_dir, copied)
        _copy_unique(archive, output_dir, copied)

    metadata = _validate_metadata(metadata_dir, components, version)
    for artifact in metadata:
        _copy_unique(artifact, output_dir, copied)
    _write_checksums(output_dir)
    return sorted(output_dir.iterdir())


def verify_checksums(input_dir: Path) -> None:
    if any(item.is_symlink() or not item.is_file() for item in input_dir.iterdir()):
        raise ValueError("Expected only regular files in the release directory")
    checksums = input_dir / CHECKSUMS_NAME
    if not checksums.is_file():
        raise ValueError(f"Missing {CHECKSUMS_NAME}")
    expected: dict[str, str] = {}
    for line in checksums.read_text(encoding="utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        if (
            separator != "  "
            or len(digest) != 64
            or Path(name).name != name
            or name == CHECKSUMS_NAME
            or name in expected
        ):
            raise ValueError(f"Invalid checksum entry: {line}")
        expected[name] = digest

    actual = {
        path.name
        for path in input_dir.iterdir()
        if path.is_file() and path.name != CHECKSUMS_NAME
    }
    public_assets = METADATA_NAMES | {
        f"audux-{package}-{target}.zip"
        for package in ("lite", "whisper")
        for target in EXPECTED_TARGETS
    }
    if set(expected) != public_assets:
        raise ValueError("Unexpected public release asset set in checksums")
    if actual != set(expected):
        raise ValueError(
            f"Release asset set does not match checksums: "
            f"extra={sorted(actual - set(expected))}, missing={sorted(set(expected) - actual)}"
        )
    for name, digest in expected.items():
        if _sha256_file(input_dir / name) != digest:
            raise ValueError(f"Release checksum mismatch: {name}")


def verify_release(
    input_dir: Path, *, public_key_pem: bytes, version: str, repo: str, source_sha: str
) -> None:
    from sign_whisper_manifest import verify_manifest_bytes

    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("Expected the full source commit SHA")
    verify_checksums(input_dir)
    manifest = (input_dir / "whisper-components.json").read_bytes()
    signature = (input_dir / "whisper-components.json.sig").read_bytes()
    verify_manifest_bytes(manifest, signature, public_key_pem)
    data = json.loads(manifest)
    if data.get("app_version") != version or data.get("schema_version") != 1:
        raise ValueError("Whisper component manifest version mismatch")
    components = data["components"]
    if set(components) != EXPECTED_TARGETS:
        raise ValueError("Unexpected Whisper component targets")
    for spec in PLATFORMS.values():
        _validate_component(
            dict(components[spec.target], target=spec.target), input_dir
        )
    # Authenticate all nine assets, including the checksum list, before opening Lite ZIPs.
    for path in sorted(input_dir.iterdir()):
        subprocess.run(
            [
                "gh",
                "attestation",
                "verify",
                str(path),
                "--repo",
                repo,
                "--signer-workflow",
                f"{repo}/.github/workflows/release.yml",
                "--source-digest",
                source_sha,
            ],
            check=True,
            timeout=90,
        )
    for spec in PLATFORMS.values():
        validate_browser_lite_archive(input_dir / f"audux-lite-{spec.target}.zip", spec)


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    stage_parser = subparsers.add_parser("stage")
    stage_parser.add_argument("--platform", choices=sorted(PLATFORMS), required=True)
    stage_parser.add_argument("--output", type=Path, required=True)

    assemble_parser = subparsers.add_parser("assemble")
    assemble_parser.add_argument("--input", type=Path, required=True)
    assemble_parser.add_argument("--metadata", type=Path, required=True)
    assemble_parser.add_argument("--output", type=Path, required=True)
    assemble_parser.add_argument("--version", required=True)

    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("--input", type=Path, required=True)

    verify_parser.add_argument("--repo", required=True)
    verify_parser.add_argument("--source-sha", required=True)
    verify_parser.add_argument(
        "--public-key", type=Path, help="Trusted Ed25519 public key PEM"
    )

    checksums_parser = subparsers.add_parser("checksums")
    checksums_parser.add_argument("--input", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "stage":
        staged = stage_platform(args.platform, args.output)
        print("Staged release artifacts:")
        for path in staged:
            print(path)
    elif args.command == "assemble":
        assembled = assemble_release(
            args.input,
            args.metadata,
            args.output,
            version=args.version,
        )
        print("Assembled release assets:")
        for path in assembled:
            print(path)
    elif args.command == "checksums":
        verify_checksums(args.input)
        print(f"Release checksums verified: {args.input}")
    else:
        from sign_whisper_manifest import PUBLIC_KEY_ENV

        key = (
            args.public_key.read_bytes()
            if args.public_key
            else os.environ[PUBLIC_KEY_ENV].encode()
        )
        verify_release(
            args.input,
            public_key_pem=key,
            version=(REPOSITORY_ROOT / "VERSION").read_text().strip(),
            repo=args.repo,
            source_sha=args.source_sha,
        )
        print(f"Release checksums, signature and provenance verified: {args.input}")


if __name__ == "__main__":
    main()
