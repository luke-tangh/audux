import mimetypes
import os
from pathlib import Path, PurePath

from sqlmodel import Session, select

from ..db import COVERS_DIR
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


def path_within_configured_root(
    session: Session, path_value: str
) -> tuple[Path, LibraryRoot]:
    try:
        selection = absolute_media_path(path_value)
    except (ValueError, RuntimeError) as error:
        raise ServiceError(400, "Invalid audio file path") from error

    # Check the lexical path before touching the file. Resolve symlinks only
    # inside a matching library, then verify containment again.
    roots = session.exec(select(LibraryRoot)).all()
    for root in sorted(roots, key=lambda item: len(PurePath(item.path).parts), reverse=True):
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


def find_library_root_id_for_path(session: Session, file_path: Path) -> int | None:
    resolved_file = file_path.expanduser().resolve()
    roots = session.exec(select(LibraryRoot)).all()

    best_root_id: int | None = None
    best_len = -1

    for root in roots:
        if root.id is None:
            continue

        try:
            root_path = Path(root.path).expanduser().resolve()
            resolved_file.relative_to(root_path)
        except (OSError, RuntimeError, ValueError):
            continue

        root_len = len(str(root_path))
        if root_len > best_len:
            best_root_id = root.id
            best_len = root_len

    return best_root_id


def mark_audio_missing_if_unavailable_no_commit(
    session: Session,
    audio: AudioItem,
) -> bool:
    path = Path(audio.file_path)
    available = path.is_file()
    set_audio_availability(session, audio, available)
    return available


def set_audio_availability(session: Session, audio: AudioItem, available: bool) -> None:
    if audio.is_missing == available:
        audio.is_missing = not available
        audio.updated_at = now_iso()
        session.add(audio)


def mark_audio_missing_if_unavailable(session: Session, audio: AudioItem) -> bool:
    available = mark_audio_missing_if_unavailable_no_commit(session, audio)
    if session.is_modified(audio):
        session.commit()
        session.refresh(audio)
    return available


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
