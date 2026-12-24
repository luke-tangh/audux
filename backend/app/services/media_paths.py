import mimetypes
import os
import stat
from pathlib import Path, PurePath
from typing import Literal

from sqlalchemy import update
from sqlmodel import Session, col, select

from ..db import COVERS_DIR
from ..modules.library.media import scan_stamp
from ..modules.library.portable import is_archive_root
from ..models import AudioItem, LibraryRoot, now_iso
from .errors import ServiceError


AUDIO_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def absolute_media_path(value: str) -> PurePath:
    """Validate the user's local selection before performing filesystem I/O."""
    path = PurePath(value)
    if not value or "\x00" in value or ".." in path.parts:
        raise ValueError("Invalid media path")
    if path.parts and path.parts[0] == "~":
        path = PurePath(Path.home(), *path.parts[1:])
    if not path.is_absolute():
        raise ValueError("Select an absolute path")
    return path


def resolve_media_selection(selection: PurePath, base: PurePath) -> Path | None:
    """Keep the resolved target inside the selected directory, including across links."""
    if not selection.is_relative_to(base):
        return None
    directory = os.path.realpath(base, strict=True)
    target = os.path.realpath(selection, strict=True)
    # Include the separator so a sibling with a shared prefix cannot match.
    if not target.startswith(os.path.join(directory, "")):
        return None
    return Path(target)


def configured_media_roots(session: Session) -> tuple[LibraryRoot, ...]:
    roots = (root for root in session.exec(select(LibraryRoot)) if not is_archive_root(root.path))
    return tuple(sorted(roots, key=lambda item: len(PurePath(item.path).parts), reverse=True))


def path_within_configured_root(
    session: Session, path_value: str
) -> tuple[Path, LibraryRoot]:
    return resolve_in_roots(configured_media_roots(session), path_value)


def resolve_in_roots(
    roots: tuple[LibraryRoot, ...], path_value: str
) -> tuple[Path, LibraryRoot]:
    try:
        selection = absolute_media_path(path_value)
    except (ValueError, RuntimeError) as error:
        raise ServiceError(400, "Invalid audio file path") from error

    # Check the lexical path before touching the file. Resolve symlinks only
    # inside a matching library, then verify containment again.
    for root in roots:
        try:
            candidate = resolve_media_selection(selection, PurePath(root.path))
            if candidate is None:
                continue
            if candidate.is_file():
                return candidate, root
        except FileNotFoundError as error:
            raise ServiceError(400, "Audio file missing") from error
        except (OSError, RuntimeError, ValueError) as error:
            raise ServiceError(400, "Invalid audio file path") from error
        raise ServiceError(400, "Invalid audio file path")
    raise ServiceError(400, "Audio file path must be within a configured library root")


def probe_file(path: Path) -> bool | None:
    """An inaccessible file is not evidence of a deletion."""
    result = probe_media(path, None)
    return result if isinstance(result, bool) else None


def matches_scan(info: os.stat_result, expected: str | None) -> bool:
    return stat.S_ISREG(info.st_mode) and (not expected or scan_stamp(info) == expected)


def probe_media(path: Path, expected: str | None) -> bool | None | Literal["changed"]:
    if not path.is_absolute():
        # Archive and displaced-record locators have no local file yet.
        return False
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return False
        return True if matches_scan(info, expected) else "changed"
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError, RuntimeError):
        return None


def set_audio_availability(session: Session, audio: AudioItem, available: bool) -> bool:
    """Publish only the observation made for this exact row and location."""
    if audio.is_missing != available:
        return True
    result = session.execute(
        update(AudioItem).where(
            col(AudioItem.id) == audio.id,
            col(AudioItem.public_id) == audio.public_id,
            col(AudioItem.media_version) == audio.media_version,
            col(AudioItem.file_path) == audio.file_path,
            col(AudioItem.scan_stamp) == audio.scan_stamp,
            col(AudioItem.updated_at) == audio.updated_at,
            col(AudioItem.is_missing) == audio.is_missing,
        ).values(is_missing=not available, missing_on_scan=False, updated_at=now_iso())
        .returning(col(AudioItem.id)).execution_options(synchronize_session="fetch")
    )
    return result.scalar_one_or_none() is not None


def cover_media_type(path: Path) -> str:
    guessed = mimetypes.guess_type(str(path))[0]
    return guessed or "image/jpeg"


def delete_managed_cover_file(path_value: str | None) -> None:
    if not path_value:
        return

    try:
        cover_path = Path(path_value)
        if cover_path.exists() and cover_path.parent.resolve() == COVERS_DIR.resolve():
            cover_path.unlink()
    except OSError:
        pass
