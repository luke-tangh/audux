"""Shared packaging helpers for Lite and the optional Whisper companion."""

import importlib.util
import os
import platform
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from build_third_party_notices import build_notices

ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
PROJECT_LICENSE_PATH = PROJECT_ROOT / "LICENSE"
RELEASE_ASSETS_DIR = ROOT / "build" / "release-assets"
PYTHON_NOTICES_PATH = RELEASE_ASSETS_DIR / "THIRD_PARTY_NOTICES.txt"
WHISPER_PUBLIC_KEY_PATH = RELEASE_ASSETS_DIR / "whisper_manifest_public_key.pem"
WHISPER_PUBLIC_KEY_ENV = "AUDUX_WHISPER_MANIFEST_PUBLIC_KEY"
REQUIRE_WHISPER_SIGNATURE_ENV = "AUDUX_REQUIRE_WHISPER_MANIFEST_SIGNATURE"


def exe_suffix() -> str:
    return ".exe" if platform.system().lower() == "windows" else ""


def ensure_pyinstaller_available():
    try:
        import PyInstaller  # noqa: F401
    except Exception as e:
        raise RuntimeError(
            "PyInstaller is not installed. Sync the build dependencies first:\n"
            "  uv sync --locked --group build"
        ) from e


def _env_truthy(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default

    return value.strip().lower() in {"1", "true", "yes", "on"}


def module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def onnxruntime_notice_files() -> list[Path]:
    spec = importlib.util.find_spec("onnxruntime")
    if spec is None or spec.origin is None:
        raise RuntimeError("onnxruntime is required for bundled Silero VAD")

    package_dir = Path(spec.origin).resolve().parent
    notice_files = [package_dir / "LICENSE", package_dir / "ThirdPartyNotices.txt"]
    missing = [path.name for path in notice_files if not path.is_file()]
    if missing:
        raise RuntimeError(
            "onnxruntime license files are missing: " + ", ".join(missing)
        )
    return notice_files


def prepare_whisper_manifest_public_key() -> Path | None:
    value = os.getenv(WHISPER_PUBLIC_KEY_ENV, "").strip()
    if not value:
        if _env_truthy(os.getenv(REQUIRE_WHISPER_SIGNATURE_ENV)):
            raise RuntimeError(
                f"{WHISPER_PUBLIC_KEY_ENV} is required for a public release build"
            )
        return None

    key = serialization.load_pem_public_key(value.encode("utf-8"))
    if not isinstance(key, Ed25519PublicKey):
        raise RuntimeError("Whisper manifest public key must be an Ed25519 public key")
    WHISPER_PUBLIC_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    WHISPER_PUBLIC_KEY_PATH.write_bytes(
        key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    WHISPER_PUBLIC_KEY_PATH.chmod(0o600)
    return WHISPER_PUBLIC_KEY_PATH


def prepare_python_notices() -> Path:
    return build_notices(
        PYTHON_NOTICES_PATH,
        include_python=True,
        include_npm=False,
    )
