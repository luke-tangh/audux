"""Platform identifiers shared by release ZIPs, update checks and component installs."""

import platform


def target_triple() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "aarch64" if machine in {"arm64", "aarch64"} else "x86_64"
    if system == "windows":
        return f"{arch}-pc-windows-msvc"
    if system == "linux":
        return f"{arch}-unknown-linux-gnu"
    if system == "darwin":
        if arch == "aarch64":
            return "aarch64-apple-darwin"
        raise RuntimeError("Audux Lite supports macOS on Apple Silicon only")
    raise RuntimeError(f"Unsupported platform: {system} {machine}")
