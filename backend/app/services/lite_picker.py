"""Local, user-initiated path selection. Never accept a command or a start path from HTTP."""

import asyncio
import os
import shutil
import sys
import threading
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal

from ..media_probe import SUPPORTED_EXTS
from .errors import ServiceError


PickerKind = Literal["folder", "audio"]
_PICKER_LOCK = threading.Lock()
_TIMEOUT = 180
_EXTENSIONS = sorted(SUPPORTED_EXTS)
_PATTERNS = " ".join("*" + ext for ext in _EXTENSIONS)


def picker_busy() -> bool:
    return _PICKER_LOCK.locked()


def _windows_command(executable: str, kind: PickerKind) -> list[str]:
    if kind == "folder":
        setup = (
            "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$dialog.ShowNewFolderButton = $false; "
        )
        field = "SelectedPath"
    else:
        setup = (
            "$dialog = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$dialog.Filter = 'Audio|{_PATTERNS.replace(' ', ';')}'; "
        )
        field = "FileName"
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "Add-Type -AssemblyName System.Windows.Forms; "
        + setup
        + "try { if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
        + f"[Console]::Write($dialog.{field})"
        + " } } finally { $dialog.Dispose() }"
    )
    return [executable, "-NoProfile", "-NonInteractive", "-STA", "-Command", script]


def _mac_command(executable: str, kind: PickerKind) -> list[str]:
    types = ", ".join(f'"{ext[1:]}"' for ext in _EXTENSIONS)
    prompt = "choose folder" if kind == "folder" else f"choose file of type {{{types}}}"
    script = f'try\nreturn POSIX path of ({prompt})\non error number -128\nreturn ""\nend try'
    return [executable, "-e", script]


def _picker_command(kind: PickerKind) -> tuple[list[str], bytes | None] | None:
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot")
        if root:
            exe = Path(root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            if exe.is_file():
                return _windows_command(str(exe), kind), None
    elif sys.platform == "darwin":
        if Path("/usr/bin/osascript").is_file():
            return _mac_command("/usr/bin/osascript", kind), None
    elif sys.platform == "linux" and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        if zenity := shutil.which("zenity"):
            mode = "--directory" if kind == "folder" else f"--file-filter=Audio | {_PATTERNS}"
            return [zenity, "--file-selection", mode], None
        if kdialog := shutil.which("kdialog"):
            if kind == "folder":
                return [kdialog, "--getexistingdirectory"], None
            return [kdialog, "--getopenfilename", str(Path.home()), f"{_PATTERNS}|Audio"], None
        if os.getenv("DISPLAY") and (wish := shutil.which("wish")):
            # Tk in its own process keeps the GUI loop off Uvicorn's event loop.
            prompt = "tk_chooseDirectory -mustexist 1"
            if kind == "audio":
                prompt = "tk_getOpenFile -filetypes {{Audio {" + " ".join(_EXTENSIONS) + "}}}"
            script = (
                "wm withdraw .\n"
                "fconfigure stdout -encoding utf-8 -translation lf\n"
                f"if {{[catch {{set path [{prompt}]}}]}} {{exit 2}}\n"
                "puts -nonewline stdout $path\nexit 0\n"
            )
            return [wish, "-file", "/dev/stdin"], script.encode()
    return None


def picker_available() -> bool:
    return _picker_command("folder") is not None


def _dialog_env() -> dict[str, str]:
    env = os.environ.copy()
    # A bundled Python runtime can shadow system libraries used by GUI tools.
    if getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    return env


async def _run_dialog(
    argv: list[str], script: bytes | None, wait_for_disconnect: Callable[[], Awaitable[None]]
) -> str | None:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if script else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=0x08000000 if sys.platform == "win32" else 0,  # CREATE_NO_WINDOW
        env=_dialog_env(),
    )
    result = asyncio.create_task(process.communicate(script))
    disconnect = asyncio.ensure_future(wait_for_disconnect())
    try:
        done, _ = await asyncio.wait(
            (result, disconnect), timeout=_TIMEOUT, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            raise TimeoutError("Picker timed out")
        if disconnect in done:
            disconnect.result()
            return None
        stdout, _ = result.result()
    finally:
        disconnect.cancel()
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        result.cancel()
        await asyncio.gather(result, disconnect, return_exceptions=True)

    if process.returncode == 1 and Path(argv[0]).name in {"zenity", "kdialog"}:
        return None
    if process.returncode != 0:
        raise OSError("Picker failed")
    return stdout.decode("utf-8").rstrip("\r\n") or None


async def pick_path(kind: PickerKind, wait_for_disconnect: Callable[[], Awaitable[None]]) -> str | None:
    command = _picker_command(kind)
    if not command:
        raise ServiceError(503, "Enter the full path manually", "lite.picker_unavailable")
    if not _PICKER_LOCK.acquire(blocking=False):
        raise ServiceError(409, "A file dialog is already open", "lite.picker_busy")
    try:
        raw = await _run_dialog(*command, wait_for_disconnect)
        if raw is None:
            return None
        path = Path(raw)
        if not path.is_absolute() or not (
            path.is_dir() if kind == "folder"
            else path.is_file() and path.suffix.lower() in SUPPORTED_EXTS
        ):
            raise ServiceError(422, "Choose an existing folder or audio file", "lite.picker_invalid")
        return str(path)
    except (OSError, ValueError, NotImplementedError) as error:
        raise ServiceError(503, "Enter the full path manually", "lite.picker_unavailable") from error
    finally:
        _PICKER_LOCK.release()
