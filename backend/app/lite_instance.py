"""Keep one Lite HTTP server per data directory, including during startup."""

import errno
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

import httpx


INSTANCE_HEADER = "X-Audux-Lite-Instance"


def _try_lock(file: BinaryIO) -> bool:
    file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in {errno.EAGAIN, errno.EACCES}:
            return False
        raise
    return True


class LiteInstance:
    def __init__(self, file: BinaryIO):
        self.file = file
        self.identifier = secrets.token_hex(16)

    def publish(self, port: int) -> None:
        # Byte zero stays locked on Windows. Other processes may read the rest.
        self.file.seek(1)
        self.file.write(f"{port} {self.identifier}\n".encode("ascii"))
        self.file.truncate()
        self.file.flush()


def _running_url(file: BinaryIO, client: httpx.Client) -> str | None:
    file.seek(1)
    try:
        raw_port, identifier = file.read(80).decode("ascii").split()
        port = int(raw_port)
        if not 1 <= port <= 65535 or len(identifier) != 32:
            return None
        url = f"http://127.0.0.1:{port}"
        response = client.get(f"{url}/health", timeout=0.5)
        if response.status_code == 200 and response.headers.get(INSTANCE_HEADER) == identifier:
            return url
    except (ValueError, httpx.HTTPError):
        pass
    return None


@contextmanager
def lite_instance(directory: Path, timeout: float = 15) -> Iterator[LiteInstance | str]:
    """Yield ownership or a verified URL. Closing the descriptor releases the OS lock."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "browser-lite.lock"
    # Never unlink a live lock file. A crash can leave stale contents, not a held lock.
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as file:
        deadline = time.monotonic() + timeout
        if not _try_lock(file):
            with httpx.Client(trust_env=False) as client:
                while True:
                    url = _running_url(file, client)
                    if url:
                        yield url
                        return
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Another Audux Lite instance is busy or starting")
                    time.sleep(0.1)
                    if _try_lock(file):
                        break
        file.truncate(1)
        try:
            yield LiteInstance(file)
        finally:
            file.truncate(1)


def stop_instance(url: str) -> None:
    try:
        with httpx.Client(base_url=url, trust_env=False, headers={"X-Audux-Client": "audux"}) as client:
            token = client.get("/auth/token").raise_for_status().json()["token"]
            response = client.post("/lite/shutdown", headers={"X-Audux-Token": token})
            if response.status_code == 409:
                raise RuntimeError("Close file dialogs and finish or cancel active tasks before quitting Audux Lite")
            response.raise_for_status()
    except (httpx.HTTPError, ValueError, KeyError) as error:
        raise RuntimeError("Could not confirm shutdown of Audux Lite") from error
