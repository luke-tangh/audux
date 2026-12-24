"""Safe missing-audio candidate discovery, preview, and relinking."""

import hashlib
import json
import os
from pathlib import Path

from sqlalchemy import func
from sqlmodel import Session, select

from ..media_probe import (
    SAMPLED_HASH_PREFIX,
    SUPPORTED_EXTS,
    calculate_file_fingerprint,
    read_audio_metadata,
)
from ..models import (
    audio_title,
    AudioItem,
    AudioTag,
    LibraryRoot,
    Playlist,
    PlaylistItem,
    Transcript,
    TranscriptSegment,
)
from ..modules.library.media import bind_location, lock_media, scan_stamp, verified_digest
from ..modules.retrieval.indexes import stage_index_refresh
from .errors import ServiceError
from .media_paths import configured_media_roots, path_within_configured_root


def _path_key(path: str) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(path)


def same_path(left: str, right: Path) -> bool:
    return _path_key(left) == right


def _occupied_paths(session: Session, item: AudioItem) -> dict[Path, int]:
    rows = session.exec(select(AudioItem.id, AudioItem.file_path).where(AudioItem.id != item.id))
    return {_path_key(path): audio_id for audio_id, path in rows}


def _absent(location: str) -> bool:
    path = Path(location)
    if not path.is_absolute():
        return True  # Displaced records and archive locators.
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    return False


def _normalized(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _candidate_revision(path: Path, root: LibraryRoot, info: os.stat_result) -> str:
    # The preview already binds size and mtime. Include the file and folder
    # identity, then use the complete scan stamp to guard the actual read.
    observed = [str(path), root.id, root.path, root.is_enabled, info.st_dev, info.st_ino]
    return hashlib.sha256(json.dumps(observed).encode()).hexdigest()


def _candidate_analysis(
    occupied: dict[Path, int],
    item: AudioItem,
    candidate: Path,
    root: LibraryRoot,
) -> dict:
    stat = candidate.stat()
    metadata = read_audio_metadata(candidate)
    size_match = item.file_size == stat.st_size if item.file_size is not None else None
    duration = metadata.get("duration_seconds")
    duration_match = None
    if item.duration_seconds is not None and duration is not None:
        tolerance = max(2.0, float(item.duration_seconds) * 0.02)
        duration_match = abs(float(item.duration_seconds) - float(duration)) <= tolerance
    comparable_metadata = [
        _normalized(stored) == _normalized(metadata[key])
        for stored, key in (
            (item.title_original, "title_original"),
            (item.author_original, "author_original"),
            (item.album_original, "album_original"),
        )
        if stored and metadata.get(key)
    ]
    metadata_match = all(comparable_metadata) if comparable_metadata else None
    fingerprint = None
    hash_match = None
    if item.file_hash:
        strategy = "sampled" if item.file_hash.startswith(SAMPLED_HASH_PREFIX) else "full"
        try:
            fingerprint = calculate_file_fingerprint(
                candidate, strategy=strategy, file_size=stat.st_size
            )
            hash_match = fingerprint == item.file_hash
        except OSError:
            hash_match = False
    conflict_id = occupied.get(candidate)
    checks = {
        "size": size_match,
        "duration": duration_match,
        "metadata": metadata_match,
        "fingerprint": hash_match,
    }
    mismatch = any(value is False for value in checks.values())
    eligible = (
        size_match is True
        and (hash_match is True or (duration_match is True and metadata_match is True))
        and not mismatch
        and conflict_id is None
    )
    return {
        "path": str(candidate),
        "library_root_id": root.id,
        "library_root_path": root.path,
        "file_size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "duration_seconds": duration,
        "title": metadata.get("title_original"),
        "author": metadata.get("author_original"),
        "album": metadata.get("album_original"),
        "checks": checks,
        "eligible": eligible,
        "confidence": "high" if hash_match is True else "medium" if eligible else "rejected",
        "conflict_audio_id": conflict_id,
        "_stat": stat,
        "_metadata": metadata,
        "_fingerprint": fingerprint,
    }


def _public_candidate(candidate: dict) -> dict:
    return {key: value for key, value in candidate.items() if not key.startswith("_")}


# Bound expensive metadata and fingerprint checks independently of the UI page.
RELINK_CHECK_BUDGET = 100


def _candidate_files(session: Session, item: AudioItem):
    roots = configured_media_roots(session)
    seen = set()
    for root in roots:
        try:
            base = Path(root.path).expanduser().resolve(strict=True)
            if base != Path(root.path):
                continue
            for directory, subdirs, files in base.walk():
                subdirs.sort()
                for name in sorted(files):
                    try:
                        path = (directory / name).resolve(strict=True)
                        path.relative_to(base)
                        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTS:
                            continue
                        if same_path(item.file_path, path):
                            continue
                        if item.file_size is not None and path.stat().st_size != item.file_size:
                            continue
                        if path in seen:
                            continue
                        owner = next(r for r in roots if path.is_relative_to(r.path))
                        seen.add(path)
                        yield owner, path
                    except (OSError, RuntimeError, ValueError):
                        continue
        except (OSError, RuntimeError):
            continue


def find_relink_candidates(session: Session, audio_id: int, limit: int = 20, offset: int = 0) -> dict:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    if not _absent(item.file_path):
        raise ServiceError(409, "Audio file is not missing", "health.audio_not_missing")
    candidates = []
    occupied = None
    eligible = 0
    next_offset = None
    for index, (root, path) in enumerate(_candidate_files(session, item)):
        if index < offset:
            continue
        if eligible >= limit or index - offset >= RELINK_CHECK_BUDGET:
            next_offset = index
            break
        if occupied is None:
            occupied = _occupied_paths(session, item)
        try:
            row = _public_candidate(_candidate_analysis(occupied, item, path, root))
        except (OSError, RuntimeError, ValueError):
            continue
        candidates.append(row)
        eligible += int(row["eligible"])
    candidates.sort(
        key=lambda row: (
            0 if row["eligible"] else 1,
            0 if row["confidence"] == "high" else 1,
            row["path"],
        )
    )
    return {
        "audio": {
            "id": item.id,
            "title": audio_title(item),
            "file_path": item.file_path,
            "file_size": item.file_size,
            "duration_seconds": item.duration_seconds,
            "updated_at": item.updated_at,
        },
        "candidates": candidates[:limit],
        "next_offset": next_offset,
    }


def _relink_impacts(session: Session, item: AudioItem) -> dict:
    transcript = session.exec(
        select(Transcript)
        .where(Transcript.audio_id == item.id)
        .where(Transcript.is_current.is_(True))
    ).first()
    segment_count = (
        int(
            session.exec(
                select(func.count(TranscriptSegment.id)).where(
                    TranscriptSegment.transcript_id == transcript.id
                )
            ).one()
            or 0
        )
        if transcript and transcript.id is not None
        else 0
    )
    tag_count = int(
        session.exec(select(func.count(AudioTag.tag_id)).where(AudioTag.audio_id == item.id)).one()
        or 0
    )
    playlist_count = int(
        session.exec(
            select(func.count(PlaylistItem.id))
            .join(Playlist, Playlist.id == PlaylistItem.playlist_id)
            .where(PlaylistItem.audio_id == item.id)
            .where(Playlist.kind == "manual")
        ).one()
        or 0
    )
    return {
        "transcript_preserved": transcript is not None,
        "transcript_segments": segment_count,
        "tags_preserved": tag_count,
        "manual_playlists_preserved": playlist_count,
        "cover_preserved": bool(item.cover_path),
        "cover_source": item.cover_source,
        "play_count_preserved": item.play_count,
        "playback_position_preserved": item.last_position_seconds,
        "user_metadata_preserved": True,
        "files_deleted": 0,
        "database_records_deleted": 0,
    }


def _validated_candidate(
    session: Session, item: AudioItem, candidate_path: str
) -> tuple[Path, LibraryRoot, dict]:
    if not _absent(item.file_path):
        raise ServiceError(409, "Audio file is not missing", "health.audio_not_missing")
    candidate, root = path_within_configured_root(session, candidate_path)
    if candidate.suffix.lower() not in SUPPORTED_EXTS:
        raise ServiceError(400, "Unsupported audio format")
    analysis = _candidate_analysis(_occupied_paths(session, item), item, candidate, root)
    if not analysis["eligible"]:
        raise ServiceError(
            409,
            "Relink candidate did not pass safety checks",
            "health.candidate_rejected",
            {"checks": analysis["checks"]},
        )
    return candidate, root, analysis


def preview_safe_relink(session: Session, audio_id: int, candidate_path: str) -> dict:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    candidate, root, analysis = _validated_candidate(session, item, candidate_path)
    return {
        "audio": {
            "id": item.id,
            "title": audio_title(item),
            "old_path": item.file_path,
            "updated_at": item.updated_at,
        },
        "candidate": _public_candidate(analysis),
        "impacts": _relink_impacts(session, item),
        "confirmation": {
            "expected_audio_updated_at": item.updated_at,
            "expected_candidate_revision": _candidate_revision(candidate, root, analysis["_stat"]),
            "expected_file_size": analysis["file_size"],
            "expected_mtime_ns": str(analysis["mtime_ns"]),
        },
    }


def commit_safe_relink(
    session: Session,
    audio_id: int,
    candidate_path: str,
    *,
    expected_audio_updated_at: str,
    expected_candidate_revision: str,
    expected_file_size: int,
    expected_mtime_ns: str,
) -> dict:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")
    connection = session.connection()
    version = connection.exec_driver_sql("PRAGMA data_version").scalar_one()
    candidate, root, analysis = _validated_candidate(session, item, candidate_path)
    if (item.updated_at != expected_audio_updated_at
            or _candidate_revision(candidate, root, analysis["_stat"]) != expected_candidate_revision
            or analysis["file_size"] != expected_file_size or str(analysis["mtime_ns"]) != expected_mtime_ns):
        raise ServiceError(409, "Relink candidate changed after preview", "health.preview_stale")
    impacts = _relink_impacts(session, item)
    metadata = analysis["_metadata"]
    fingerprint = analysis["_fingerprint"] or calculate_file_fingerprint(
        candidate, strategy="sampled", file_size=expected_file_size
    )
    try:
        digest = verified_digest(candidate)
        # An unrelated writer (e.g. canceling a scan) need not invalidate this
        # operation. Repeat the alias check outside the writer on a newer snapshot.
        latest = connection.exec_driver_sql("PRAGMA data_version").scalar_one()
        if latest != version:
            version = latest
            session.expire(root)
            if candidate in _occupied_paths(session, item):
                raise ServiceError(409, "Candidate already in library", "health.preview_stale")
        current, owner = path_within_configured_root(session, candidate_path)
        stat = current.stat()
    except (OSError, RuntimeError, ServiceError) as error:
        raise ServiceError(409, "Relink paths changed", "health.preview_stale") from error
    if (not _absent(item.file_path)
            or scan_stamp(stat) != scan_stamp(analysis["_stat"])
            or _candidate_revision(current, owner, stat) != expected_candidate_revision):
        raise ServiceError(409, "Relink paths changed", "health.preview_stale")

    try:
        lock_media(session, item)
        # SQLite's data_version is comparable only on this same connection.
        # The preflight already checked canonical aliases and folder ownership.
        if connection.exec_driver_sql("PRAGMA data_version").scalar_one() != version:
            raise ServiceError(409, "Library changed during relink", "health.preview_stale")
        if session.exec(select(AudioItem.id).where(AudioItem.file_path == str(candidate))).first() is not None:
            raise ServiceError(409, "Candidate already in library", "health.preview_stale")
        if item.updated_at != expected_audio_updated_at or (item.content_sha256 and item.content_sha256 != digest):
            raise ServiceError(409, "File content differs from verified media", "health.preview_stale")
        item.content_sha256 = digest
        bind_location(item, candidate, root.id, stat)
        item.file_hash = fingerprint
        for key, value in metadata.items():
            if value is not None:
                setattr(item, key, value)
        session.add(item)
        session.flush()
        stage_index_refresh(session, int(item.id))
        session.commit()
        session.refresh(item)
    except Exception:
        session.rollback()
        raise
    return {"audio": item.model_dump(), "impacts": impacts, "preserved": True}
