"""Validate, stage, assemble, and verify Audux release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CHECKSUMS_NAME = "SHA256SUMS"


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


def _platform_file(spec: PlatformSpec, lite_root: Path) -> Path:
    lite = _single_file(
        lite_root, f"audux-lite-{spec.target}.zip", f"{spec.name} Lite archive"
    )
    validate_browser_lite_archive(lite, spec)
    return lite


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
    artifact = _platform_file(spec, dist / "browser-lite")
    _prepare_empty_directory(output_dir)
    shutil.copy2(artifact, output_dir / artifact.name)
    return sorted(output_dir.iterdir())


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


def assemble_release(input_dir: Path, output_dir: Path) -> list[Path]:
    _prepare_empty_directory(output_dir)
    copied: dict[str, Path] = {}
    if {item.name for item in input_dir.iterdir()} != {
        f"audux-{name}" for name in PLATFORMS
    }:
        raise ValueError("Unexpected set of staged platforms")

    for spec in PLATFORMS.values():
        stage_dir = input_dir / f"audux-{spec.name}"
        lite = _platform_file(spec, stage_dir)
        if set(stage_dir.iterdir()) != {lite}:
            raise ValueError(f"Unexpected staged assets for {spec.name}")
        _copy_unique(lite, output_dir, copied)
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
    public_assets = {f"audux-lite-{target}.zip" for target in EXPECTED_TARGETS}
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
    input_dir: Path, *, repo: str, source_sha: str
) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("Expected the full source commit SHA")
    verify_checksums(input_dir)
    # Authenticate each ZIP and the checksum list before opening archives.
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
    assemble_parser.add_argument("--output", type=Path, required=True)

    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("--input", type=Path, required=True)

    verify_parser.add_argument("--repo", required=True)
    verify_parser.add_argument("--source-sha", required=True)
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
            args.output,
        )
        print("Assembled release assets:")
        for path in assembled:
            print(path)
    elif args.command == "checksums":
        verify_checksums(args.input)
        print(f"Release checksums verified: {args.input}")
    else:
        verify_release(
            args.input,
            repo=args.repo,
            source_sha=args.source_sha,
        )
        print(f"Release checksums and provenance verified: {args.input}")


if __name__ == "__main__":
    main()
