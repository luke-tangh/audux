import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from sqlalchemy import text, update
from sqlmodel import Session, select

from .logger import get_logger
from .scan_moves import ObservedFile, competing_originals, file_identity as _file_identity, owner_of
from .media_probe import (
    extract_embedded_cover,
    read_audio_metadata,
    safe_calculate_file_hash,
)
from .models import AudioItem, LibraryRoot, now_iso
from .modules.library.media import bind_location, replace_content, scan_stamp, verified_digest
from .modules.retrieval.indexes import stage_index_refresh
from .services.media_paths import delete_managed_cover_file, probe_file
from .time_utils import utc_timestamp_iso

logger = get_logger(__name__)


@dataclass(frozen=True)
class CandidateReconciliation:
    resolved_path: str | None
    imported: int = 0
    updated: int = 0


def _same_audio_path(left: str, right: str) -> bool:
    if not Path(left).is_absolute():
        return False
    try:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
    except Exception:
        return left == right


def _path_points_to_available_file(path_value: str) -> bool | None:
    return probe_file(Path(path_value))


@dataclass(frozen=True)
class _CoverTarget:
    audio_id: int
    file_path: Path
    media_version: str
    previous: str | None
    source: str | None
    updated_at: str


def _publish_embedded_cover(session: Session, target: _CoverTarget) -> None:
    cover = extract_embedded_cover(target.file_path, target.audio_id)
    if not cover and not target.previous:
        return
    path = cover["cover_path"] if cover else None
    try:
        result = session.execute(
            update(AudioItem).where(
                AudioItem.id == target.audio_id,
                AudioItem.file_path == str(target.file_path),
                AudioItem.media_version == target.media_version,
                AudioItem.cover_source == target.source,
                AudioItem.cover_path == target.previous,
                AudioItem.updated_at == target.updated_at,
            ).values(cover_path=path, cover_source="embedded" if cover else None, updated_at=now_iso())
            .execution_options(synchronize_session=False)
        )
        session.commit()
    except Exception:
        session.rollback()
        if path and path != target.previous:
            delete_managed_cover_file(path)
        raise
    if path != target.previous:
        delete_managed_cover_file(target.previous if result.rowcount else path)


def _ensure_cover(session: Session, item: AudioItem, file_path: Path, force_refresh: bool = False):
    if item.id is None or item.cover_source == "user":
        return
    if not force_refresh and item.cover_path and Path(item.cover_path).exists():
        return
    _publish_embedded_cover(session, _CoverTarget(
        item.id, file_path, item.media_version, item.cover_path, item.cover_source, item.updated_at
    ))


def _commit_audio_with_search_index(session: Session, item: AudioItem) -> None:
    """Commit audio metadata and its FTS projection as one transaction."""
    session.add(item)
    try:
        session.flush()
        stage_index_refresh(session, int(item.id))
        session.commit()
        session.refresh(item)
    except Exception:
        session.rollback()
        raise


def _touch_existing_without_metadata(existing: AudioItem, root_id: int) -> bool:
    changed = False

    if existing.is_missing:
        existing.is_missing = existing.missing_on_scan = False
        changed = True

    if existing.library_root_id != root_id:
        existing.library_root_id = root_id
        changed = True

    if changed:
        existing.updated_at = now_iso()

    return changed


def _move_candidates(
    session: Session,
    digest: str,
    resolved_path: str,
    stat: os.stat_result,
    changes: dict[Path, ObservedFile] | None,
) -> list[AudioItem] | None:
    """Collect unavailable originals. Defer assignment until all new paths are known."""
    rows = session.exec(select(AudioItem).where(AudioItem.content_sha256 == digest))

    candidates: list[AudioItem] = []

    for item in rows:
        if item.id is None:
            continue

        if _same_audio_path(item.file_path, resolved_path):
            continue

        # hash 相同理论上已足够；size 作为额外保护，避免脏数据或极端碰撞。
        if item.file_size is not None and item.file_size != stat.st_size:
            continue

        # 如果旧路径还存在，视为重复副本，不当作移动。
        available = _path_points_to_available_file(item.file_path)
        if available:
            # The original location can itself now contain a different recording.
            if changes is not None and stat.st_ino and _file_identity(item.scan_stamp) == (stat.st_dev, stat.st_ino):
                changes[Path(resolved_path)] = ObservedFile(scan_stamp(stat), digest, multiple_links=stat.st_nlink > 1)
                return None
            continue
        # Defer this digest until we can distinguish a move from a copy.
        if available is None:
            return None
        if item.library_root_id is not None:
            root = session.get(LibraryRoot, item.library_root_id)
            if not root or not Path(root.path).is_dir():
                return None
        candidates.append(item)

    return candidates


@dataclass(frozen=True)
class PendingMove:
    path: Path
    stamp: str
    digest: str
    sources: dict[int, str | None]


def planned_moves(session, root_id, groups: dict[str, list[PendingMove]], canceled):
    """Resolve both sides before assigning an old record to a new path."""
    unverified = {}
    for group in groups.values():
        if len(group) == 1 and len(group[0].sources) == 1:
            entry = group[0]
            source_id, old_stamp = next(iter(entry.sources.items()))
            identity = _file_identity(old_stamp)
            if identity and identity != _file_identity(entry.stamp):
                unverified[(identity, entry.digest)] = (entry, source_id)
            elif identity or old_stamp is None:
                # Portable archives intentionally have no local filesystem identity.
                yield entry, source_id
            continue
        # With multiple paths, only a one-to-one file identity can disambiguate
        # a rename. Revisit copies after the genuine moves have been applied.
        by_identity = {}
        for entry in group:
            by_identity.setdefault(_file_identity(entry.stamp), []).append(entry)
        unmatched = []
        for identity, entries in by_identity.items():
            if identity and len(entries) == 1:
                entry = entries[0]
                matches = [aid for aid, stamp in entry.sources.items() if _file_identity(stamp) == identity]
                if len(matches) == 1:
                    yield entry, matches[0]
                    continue
            unmatched.extend(entries)
        for entry in unmatched:
            yield entry, None

    # A cross-volume move can have a new inode. Prefer a surviving original
    # anywhere in the configured library over a unique local digest match.
    competing = competing_originals(session, root_id, set(unverified), canceled)
    for key, decision in unverified.items():
        if key not in competing:
            yield decision


def _relocate_audio_item_by_hash(
    session: Session,
    item: AudioItem,
    file_path: Path,
    stat,
    root_id: int,
    file_hash: str | None,
):
    """
    将旧 AudioItem 记录迁移到新路径。

    保留：
    - 用户编辑字段
    - tags
    - playlist 关系
    - transcript
    - AI task 历史
    - 播放计数和播放位置
    """

    bind_location(item, file_path, root_id, stat)
    item.file_hash = file_hash

    meta = read_audio_metadata(file_path)
    for key, value in meta.items():
        setattr(item, key, value)

    _commit_audio_with_search_index(session, item)

    # 同一 hash 通常表示同一文件，封面无需强制刷新；
    # 但如果旧封面缺失，则尝试重新提取。
    _ensure_cover(session, item, file_path, force_refresh=False)

    logger.info("Detected moved audio id=%s", item.id)


def reconcile_audio_candidate(
    session: Session,
    *,
    root_path: Path,
    candidate: Path,
    owners: dict[Path, int],
    hash_strategy: str,
    moves: dict[str, list[PendingMove]] | None = None,
    decision: tuple[PendingMove, int | None] | None = None,
    pending: list[AudioItem] | None = None,
    changes: dict[Path, ObservedFile] | None = None,
) -> CandidateReconciliation:
    try:
        file_path = candidate.resolve(strict=True)
        file_path.relative_to(root_path)
        stat = file_path.stat()
    except ValueError:
        logger.warning(
            "Skipping audio candidate outside library root root=%s candidate=%s",
            root_path,
            candidate,
        )
        return CandidateReconciliation(None)
    except OSError as error:
        logger.warning("Skipping unavailable audio file %s: %s", candidate, error)
        return CandidateReconciliation(None)

    root_id = owner_of(file_path, owners)
    resolved = str(file_path)
    existing = session.exec(
        select(AudioItem).where(AudioItem.file_path == resolved)
    ).first()
    mtime = utc_timestamp_iso(stat.st_mtime)

    stamp = scan_stamp(stat)
    if decision and (existing or decision[0].stamp != stamp or decision[0].path != file_path):
        return CandidateReconciliation(resolved)
    # The sampled fingerprint is a relink hint. Establish a full digest once,
    # then reuse it on unchanged files unless a full verification was requested.
    changed = not existing or existing.scan_stamp != stamp or not existing.content_sha256
    digest = (verified_digest(file_path) if changed or hash_strategy == "full"
              else existing.content_sha256)
    file_hash = digest if hash_strategy == "full" else (
        safe_calculate_file_hash(file_path, strategy=hash_strategy, file_size=stat.st_size)
        if changed or not existing.file_hash else existing.file_hash
    )
    if scan_stamp(file_path.stat()) != stamp:
        return CandidateReconciliation(resolved)

    if existing:
        if (changed and changes is not None and existing.content_sha256
                and _file_identity(existing.scan_stamp) != _file_identity(stamp)):
            changes[file_path] = ObservedFile(
                stamp, digest, existing.scan_stamp, existing.content_sha256, existing.id, stat.st_nlink > 1
            )
            return CandidateReconciliation(resolved)
        if changed or existing.content_sha256 != digest:
            replace_content(session, existing, digest)
            bind_location(existing, file_path, root_id, stat)
            existing.file_hash = file_hash
            for key, value in read_audio_metadata(file_path).items():
                setattr(existing, key, value)
            _commit_audio_with_search_index(session, existing)
            _ensure_cover(session, existing, file_path, force_refresh=True)
            return CandidateReconciliation(resolved, updated=1)

        touched = _touch_existing_without_metadata(existing, root_id)
        if file_hash and existing.file_hash != file_hash:
            existing.file_hash = file_hash
            existing.updated_at = now_iso()
            touched = True
        if touched:
            session.add(existing)
            session.commit()
        if (
            existing.cover_source != "user"
            and (not existing.cover_path or not Path(existing.cover_path).exists())
        ):
            _ensure_cover(session, existing, file_path)
        return CandidateReconciliation(resolved, updated=int(touched))

    candidates = _move_candidates(session, digest, resolved, stat, changes)
    if candidates is None or (decision and decision[0].digest != digest):
        return CandidateReconciliation(resolved)
    # Another root may still contain the renamed original. A matching digest
    # alone cannot settle that until the other root has confirmed its absence.
    if candidates and any(
        row.library_root_id not in (None, root_id) and not row.missing_on_scan
        and (not _file_identity(stamp) or _file_identity(row.scan_stamp) != _file_identity(stamp))
        for row in candidates
    ):
        return CandidateReconciliation(resolved)
    # Neither a digest nor an inode selects one of multiple live directory entries.
    # Leave the prior record available for manual relinking until only one remains.
    if candidates and stat.st_nlink > 1:
        return CandidateReconciliation(resolved)
    if candidates and moves is not None:
        sources = {row.id: row.scan_stamp for row in candidates}
        moves.setdefault(digest, []).append(PendingMove(file_path, stamp, digest, sources))
        return CandidateReconciliation(resolved)
    if decision and decision[1] is not None:
        original, source_id = decision
        moved_item = next((row for row in candidates if row.id == source_id
                           and row.scan_stamp == original.sources[source_id]), None)
        if moved_item is None:
            return CandidateReconciliation(resolved)
        replace_content(session, moved_item, digest)
        _relocate_audio_item_by_hash(
            session=session,
            item=moved_item,
            file_path=file_path,
            stat=stat,
            root_id=root_id,
            file_hash=file_hash,
        )
        return CandidateReconciliation(resolved, updated=1)

    if candidates:
        # An ambiguous path must remain unoccupied for manual relinking.
        return CandidateReconciliation(resolved)
    item = AudioItem(
        content_sha256=digest,
        scan_stamp=stamp,
        file_path=resolved,
        file_name=file_path.name,
        file_ext=file_path.suffix.lower(),
        file_size=stat.st_size,
        file_mtime=mtime,
        file_hash=file_hash,
        library_root_id=root_id,
        **read_audio_metadata(file_path),
    )
    if pending is None:
        flush_imports(session, [item])
    elif not any(other.file_path == resolved for other in pending):
        pending.append(item)
    else:
        return CandidateReconciliation(resolved)
    return CandidateReconciliation(resolved, imported=1)


def flush_imports(session: Session, pending: list[AudioItem]) -> None:
    """Probe files before taking the SQLite write lock, refresh both indexes once."""
    if not pending:
        return
    try:
        session.add_all(pending)
        session.flush()
        targets = [
            _CoverTarget(int(item.id), Path(item.file_path), item.media_version, item.cover_path, item.cover_source, item.updated_at)
            for item in pending
        ]
        stage_index_refresh(session, (target.audio_id for target in targets))
        session.commit()
        pending.clear()
    except Exception:
        session.rollback()
        raise
    for target in targets:
        if target.source != "user":
            _publish_embedded_cover(session, target)


def missing_candidates(session: Session, root_id: int) -> dict[str, tuple[int, str, str, bool]]:
    """Only rows visible at scan start can become missing in this pass."""
    rows = session.exec(
        select(AudioItem.file_path, AudioItem.id, AudioItem.media_version, AudioItem.updated_at, AudioItem.is_missing)
        .where(AudioItem.library_root_id == root_id, AudioItem.missing_on_scan.is_(False))
    )
    return {path: (aid, version, stamp, missing) for path, aid, version, stamp, missing in rows}


def reconcile_missing_items(
    session: Session,
    *,
    root_id: int,
    candidates: dict[str, tuple[int, str, str, bool]],
    should_cancel: Callable[[int], bool],
    complete: bool = True,
) -> tuple[int, bool]:
    # Apply only after successful enumeration. A cancellation rolls this whole
    # update back, without expiring unflushed ORM objects every 25 rows.
    if should_cancel(0):
        return 0, True
    # Confirming a prior failed read must not increment the newly missing count.
    statement = text("""
        UPDATE audio_items SET is_missing = 1, missing_on_scan = :complete, updated_at = :stamp
        WHERE library_root_id = :root AND missing_on_scan = 0 AND is_missing = :previous
          AND (id, file_path, media_version, updated_at) IN (
              SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'),
                     json_extract(value, '$[2]'), json_extract(value, '$[3]')
              FROM json_each(:candidates)
          )
    """)
    count = 0
    for previous in (False, True) if complete else (False,):
        targets = [(aid, path, version, stamp)
                   for path, (aid, version, stamp, missing) in candidates.items() if missing == previous]
        if targets:
            result = session.execute(statement, {
                "root": root_id, "complete": complete, "previous": previous,
                "candidates": json.dumps(targets), "stamp": now_iso(),
            })
            if not previous:
                count = result.rowcount
    canceled = should_cancel(0)
    return (0 if canceled else count), canceled
