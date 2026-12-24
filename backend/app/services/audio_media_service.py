"""Audio and cover file responses and managed cover mutations."""

import os
import re
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import anyio
from fastapi.responses import FileResponse
from starlette.types import Receive, Scope, Send
from sqlmodel import Session, select

from ..db import COVERS_DIR, reserve_writer
from ..modules.library.media import cover_revision, require_media, scan_stamp
from ..logger import get_logger
from ..models import AudioItem, now_iso
from .errors import ServiceError
from .media_paths import (
    AUDIO_MIME_TYPES,
    matches_scan,
    IMAGE_EXTS,
    set_audio_availability,
    cover_media_type,
    delete_managed_cover_file,
)


logger = get_logger(__name__)
MAX_COVER_BYTES = 10 * 1024 * 1024


class VerifiedMediaResponse(FileResponse):
    """Run Starlette's range handling on the same descriptor we validate."""

    def __init__(self, path: Path, expected: str, **kwargs):
        super().__init__(str(path), **kwargs)
        self.expected = expected

    @asynccontextmanager
    async def _open_file(self):
        # FileResponse calls this for full, single-range and multi-range reads.
        yield self._source

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            self._source = await anyio.open_file(self.path, "rb")
        except OSError as exc:
            raise ServiceError(409, "Recording changed. Scan again.", "audio.media_changed") from exc
        try:
            info = os.fstat(self._source.fileno())
            if not stat.S_ISREG(info.st_mode) or scan_stamp(info) != self.expected:
                raise ServiceError(409, "Recording changed. Scan again.", "audio.media_changed")
            self.stat_result = info
            self.set_stat_headers(info)
            # A server pathsend extension would reopen the path after validation.
            extensions = dict(scope.get("extensions", {}))
            extensions.pop("http.response.pathsend", None)
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._source.aclose()


def get_audio_file_response(
    session: Session, audio_id: int, media_version: str
) -> FileResponse:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    if item.media_version != media_version:
        raise ServiceError(
            409, "Recording changed. Reload first.", "audio.media_changed"
        )
    path = Path(item.file_path)
    if not path.is_absolute():
        raise ServiceError(404, "Audio file missing")
    try:
        info = path.stat()
    except FileNotFoundError:
        set_audio_availability(session, item, False)
        session.commit()
        raise ServiceError(404, "Audio file missing")
    stamp = scan_stamp(info)
    if not matches_scan(info, item.scan_stamp):
        raise ServiceError(409, "Recording changed. Scan again.", "audio.media_changed")
    media_type = AUDIO_MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return VerifiedMediaResponse(path, stamp, media_type=media_type, filename=item.file_name)


def get_audio_cover_response(session: Session, audio_id: int) -> FileResponse:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    if not item.cover_path:
        raise ServiceError(404, "Cover not found")
    path = Path(item.cover_path)
    if not path.exists():
        raise ServiceError(404, "Cover file missing")
    return FileResponse(str(path), media_type=cover_media_type(path))


def _managed_upload(path: Path) -> bool:
    return (
        path.parent == COVERS_DIR
        and path.suffix in IMAGE_EXTS
        and bool(re.fullmatch(r"audio_[0-9]+_[0-9a-f]{32}", path.stem))
        and not path.is_symlink()
    )


def _mark_pending(path: Path) -> Path:
    marker = path.with_name(f".pending-{path.name}")
    marker.touch(exist_ok=False)
    return marker


def _finish_pending(marker: Path) -> None:
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        logger.warning("Cover cleanup deferred until startup")


def recover_pending_covers(bind) -> None:
    """Reconcile interrupted uploads and managed references from database-only restores."""
    with Session(bind) as session:
        reserve_writer(session)
        for marker in COVERS_DIR.glob(".pending-audio_*"):
            name = marker.name.removeprefix(".pending-")
            path = COVERS_DIR / name
            if not _managed_upload(path):
                continue
            referenced = session.exec(
                select(AudioItem.id).where(AudioItem.cover_path == str(path))
            ).first()
            if referenced is None:
                delete_managed_cover_file(str(path))
                if path.exists():
                    continue
            _finish_pending(marker)

        uploads = select(AudioItem).where(AudioItem.cover_source == "user")
        for item in session.exec(uploads.execution_options(yield_per=200)):
            if item.cover_path:
                path = Path(item.cover_path)
                if not _managed_upload(path):
                    continue
                try:
                    path.stat()
                except FileNotFoundError:
                    pass
                except OSError:
                    # A transient access error does not prove an image was lost.
                    continue
                else:
                    continue
            item.cover_path = item.cover_source = None
            item.updated_at = now_iso()
        session.commit()


def _cover_target(session: Session, audio_id: int, media_version: str, expected_cover_revision: str) -> AudioItem:
    reserve_writer(session)
    item = require_media(session, audio_id, media_version)
    if cover_revision(item.cover_path) != expected_cover_revision:
        raise ServiceError(409, "Cover changed. Reload first.", "audio.cover_changed")
    return item


def upload_audio_cover_data(
    session: Session,
    audio_id: int,
    original_name: str,
    content_type: str,
    data: bytes,
    *,
    media_version: str,
    expected_cover_revision: str,
) -> AudioItem:
    item = _cover_target(session, audio_id, media_version, expected_cover_revision)
    ext = Path(original_name or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/webp": ".webp",
        }.get(content_type, "")
        if not ext:
            raise ServiceError(400, "Unsupported image format")
    if not data:
        raise ServiceError(400, "Empty cover file")
    if len(data) > MAX_COVER_BYTES:
        raise ServiceError(400, "Cover file is too large")

    COVERS_DIR.mkdir(parents=True, exist_ok=True)
    out = COVERS_DIR / f"audio_{audio_id}_{uuid4().hex}{ext}"
    return _change_cover(session, item, out, data)


def delete_audio_cover(
    session: Session, audio_id: int, *, media_version: str, expected_cover_revision: str
) -> AudioItem:
    item = _cover_target(session, audio_id, media_version, expected_cover_revision)
    return _change_cover(session, item, None, b"")


def _change_cover(
    session: Session, item: AudioItem, out: Path | None, data: bytes
) -> AudioItem:
    """Mark both sides until the database and file cleanup agree, even across exit."""
    old = Path(item.cover_path) if item.cover_path else None
    old_marker = new_marker = None
    created = False
    try:
        if old and _managed_upload(old) and old.exists():
            old_marker = _mark_pending(old)
        if out:
            new_marker = _mark_pending(out)
            with out.open("xb") as handle:
                created = True
                handle.write(data)
        item.cover_path = str(out) if out else None
        item.cover_source = "user" if out else None
        item.updated_at = now_iso()
        session.add(item)
        session.commit()
    except Exception:
        session.rollback()
        if old_marker:
            _finish_pending(old_marker)
        if out and created:
            delete_managed_cover_file(str(out))
        if out and new_marker and (not created or not out.exists()):
            _finish_pending(new_marker)
        raise
    if old:
        delete_managed_cover_file(str(old))
        if old_marker and not old.exists():
            _finish_pending(old_marker)
    if new_marker:
        _finish_pending(new_marker)
    session.refresh(item)
    logger.info("Cover changed audio_id=%s", item.id)
    return item
