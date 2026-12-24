"""Stage a content change together with retirement of the old evidence."""

import hashlib
import json
import os
from pathlib import Path

from sqlalchemy import CursorResult, update
from sqlmodel import Session, col

from ...media_probe import calculate_file_hash
from ...models import AudioItem, new_identity, now_iso
from ...services.errors import ServiceError
from ...services.task_state import BUSY_AUDIO_TASK_STATUSES
from ...time_utils import utc_timestamp_iso
from ..jobs.inputs import file_stamp, stat_identity
from ..transcript.revisions import _current_transcript, retire_revision


def snapshot_file(path: Path, destination: Path, expected: list[int]) -> str:
    """Hash exactly the bytes copied from the checked file descriptor."""
    digest = hashlib.sha256()
    with path.open("rb") as source, destination.open("xb") as output:
        if stat_identity(os.fstat(source.fileno())) != expected:
            raise ServiceError(
                409, "Media changed before reading", "audio.media_changed"
            )
        while block := source.read(1024 * 1024):
            output.write(block)
            digest.update(block)
        if (
            stat_identity(os.fstat(source.fileno())) != expected
            or file_stamp(path) != expected
        ):
            raise ServiceError(
                409, "Media changed while reading", "audio.media_changed"
            )
    destination.chmod(0o400)
    return digest.hexdigest()


def verified_digest(path: Path) -> str:
    stamp = file_stamp(path)
    digest = calculate_file_hash(path)
    if file_stamp(path) != stamp:
        raise ServiceError(409, "File changed while reading", "audio.media_changed")
    return digest


def require_media(session: Session, audio_id: int, media_version: str) -> AudioItem:
    """Called under the writer lock for manual edits."""
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    if item.media_version != media_version:
        raise ServiceError(409, "Recording changed. Reload first.", "audio.media_changed")
    return item


def cover_revision(path: str | None) -> str:
    # Every new cover is published with a unique name, independent of media edits.
    return hashlib.sha256((path or "").encode()).hexdigest()


def scan_stamp(stat: os.stat_result) -> str:
    return json.dumps(stat_identity(stat))


def bind_location(audio: AudioItem, path: Path, root_id: int, stat: os.stat_result) -> None:
    """Replace all location fields together, including imported placeholders."""
    audio.archive_locator = audio.archive_root_id = None
    audio.file_path = str(path)
    audio.file_name = path.name
    audio.file_ext = path.suffix.lower()
    audio.file_size = stat.st_size
    audio.file_mtime = utc_timestamp_iso(stat.st_mtime)
    audio.scan_stamp = scan_stamp(stat)
    audio.library_root_id = root_id
    audio.is_missing = audio.missing_on_scan = False
    audio.updated_at = now_iso()


def lock_media(session: Session, audio: AudioItem, *, editable: bool = False) -> None:
    """Take the SQLite writer before looking up the current revision."""
    claim = update(AudioItem).where(
        col(AudioItem.id) == audio.id,
        col(AudioItem.media_version) == audio.media_version,
        col(AudioItem.file_path) == audio.file_path,
    )
    if editable:
        claim = claim.where(
            col(AudioItem.transcript_status).not_in(BUSY_AUDIO_TASK_STATUSES)
        )
    result = session.execute(
        claim.values(media_version=AudioItem.media_version).execution_options(
            synchronize_session=False
        )
    )
    if not isinstance(result, CursorResult) or result.rowcount != 1:
        raise ServiceError(409, "Media changed while saving", "audio.media_changed")
    session.refresh(audio)


def replace_content(
    session: Session, audio: AudioItem, digest: str, *, previous: str | None = None
) -> None:
    lock_media(session, audio)
    if (audio.content_sha256 or previous) == digest:
        audio.content_sha256 = digest
        return
    assert audio.id is not None
    retire_revision(session, _current_transcript(session, audio.id), now_iso())
    session.flush()
    audio.media_version = new_identity()
    audio.content_sha256 = digest
    audio.analysis_task_id = audio.analysis_attempt = None
    audio.description_ai = None
    audio.last_position_seconds = 0
    audio.play_count = 0
    audio.last_played_at = None
    if audio.transcript_status not in BUSY_AUDIO_TASK_STATUSES:
        audio.transcript_status = "none"
    if audio.ai_status not in BUSY_AUDIO_TASK_STATUSES:
        audio.ai_status = "none"
