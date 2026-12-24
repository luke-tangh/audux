import json
from pathlib import Path
from typing import Optional

from sqlalchemy import func, update
from sqlmodel import Session, select

from ..db import reserve_writer
from ..schemas import SuggestionAcceptance
from ..logger import get_logger
from ..media_probe import (
    SUPPORTED_EXTS,
    calculate_file_fingerprint,
    extract_embedded_cover,
    get_scan_hash_strategy,
    read_audio_metadata,
)
from ..models import (
    AITask,
    AudioItem,
    AudioTag,
    LibraryRoot,
    Tag,
    now_iso,
)
from ..modules.jobs import analysis
from ..modules.library.media import bind_location, replace_content, verified_digest
from ..modules.retrieval.indexes import stage_index_refresh
from ..search import ranked_audio_matches
from .tag_service import add_tags_to_audio
from .audio_query import (
    audio_rows_with_tags_dicts,
    audio_order,
    result_identity,
    build_audio_items_stmt,
    tags_for_audio,
)
from .errors import ServiceError
from .media_paths import (
    delete_managed_cover_file,
    probe_media,
    set_audio_availability,
    path_within_configured_root,
)
from .task_state import parse_task_payload

logger = get_logger(__name__)


def _calculate_audio_item_file_hash(
    session: Session,
    file_path: Path,
    file_size: Optional[int] = None,
) -> Optional[str]:
    try:
        return calculate_file_fingerprint(
            file_path,
            strategy=get_scan_hash_strategy(session),
            file_size=file_size,
        )
    except Exception as e:
        logger.warning("Failed to calculate relocated file hash for %s: %s", file_path, e)
        return None


def list_audio_items(
    session: Session,
    q: Optional[str] = None,
    tag: Optional[str] = None,
    tag_ids: Optional[list[int]] = None,
    excluded_tag_ids: Optional[list[int]] = None,
    tag_mode: str = "and",
    library_root_id: Optional[int] = None,
    has_transcript: Optional[bool] = None,
    transcript_status: Optional[str] = None,
    ai_status: Optional[str] = None,
    favorite: Optional[bool] = None,
    missing: Optional[bool] = None,
    missing_description: Optional[bool] = None,
    include_disabled_roots: bool = False,
    sort: str = "default",
    limit: int = 100,
    offset: int = 0,
    *,
    scope_playlist_id: int | None = None,
) -> dict:
    # SQLite legacy mode needs an explicit snapshot even for read-only pages.
    with session.connection().begin_nested():
        matches = ranked_audio_matches(q) if q else None

        filters = dict(
            q=q,
            tag=tag,
            tag_ids=tag_ids,
            excluded_tag_ids=excluded_tag_ids,
            tag_mode=tag_mode,
            library_root_id=library_root_id,
            has_transcript=has_transcript,
            transcript_status=transcript_status,
            ai_status=ai_status,
            favorite=favorite,
            missing=missing,
            missing_description=missing_description,
            include_disabled_roots=include_disabled_roots,
        )

        base_stmt = build_audio_items_stmt(session, **filters, matches=matches)
        ordering = audio_order(matches, sort)
        total, revision, page_revision = result_identity(
            session, base_stmt, filters, scope_playlist_id, ordering=ordering
        )
        if base_stmt is None:
            return {
                "result_revision": revision, "page_revision": page_revision,
                "items": [],
                "total": 0,
                "limit": limit,
                "offset": offset,
                "has_more": False,
                "search_limited": False,
                "search_limit": None,
                "facets": {"tags": [], "roots": []},
            }

        ordered = base_stmt.order_by(*ordering)
        rows = session.exec(ordered.offset(offset).limit(limit)).all()

        filtered = base_stmt.subquery()
        tag_facets = session.execute(
            select(Tag.id, Tag.name, func.count(AudioTag.audio_id))
            .join(AudioTag, AudioTag.tag_id == Tag.id)
            .where(AudioTag.audio_id.in_(select(filtered.c.id)))
            .group_by(Tag.id, Tag.name)
            .order_by(func.count(AudioTag.audio_id).desc(), Tag.name.asc())
        ).all()
        root_facets = session.execute(
            select(LibraryRoot.id, LibraryRoot.path, func.count(AudioItem.id))
            .join(AudioItem, AudioItem.library_root_id == LibraryRoot.id)
            .where(AudioItem.id.in_(select(filtered.c.id)))
            .group_by(LibraryRoot.id, LibraryRoot.path)
            .order_by(LibraryRoot.path.asc())
        ).all()

        return {
            "items": audio_rows_with_tags_dicts(session, rows, search_query=q),
            "total": total,
            "result_revision": revision,
            "page_revision": page_revision,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(rows) < int(total or 0),
            "search_limited": False,
            "search_limit": None,
            "facets": {
                "tags": [
                    {"id": int(tag_id), "name": name, "count": int(count)}
                    for tag_id, name, count in tag_facets
                ],
                "roots": [
                    {"id": int(root_id), "path": path, "count": int(count)}
                    for root_id, path, count in root_facets
                ],
            },
        }


def resolve_playback_queue(session: Session, audio_ids: list[int]) -> dict:
    """Resolve a persisted ID-only queue without trusting stale client rows."""
    unique_ids = list(dict.fromkeys(audio_ids))
    items = session.exec(select(AudioItem).where(AudioItem.id.in_(unique_ids))).all()
    items_by_id = {item.id: item for item in items}
    root_ids = {
        item.library_root_id
        for item in items
        if item.library_root_id is not None
    }
    roots_by_id = (
        {
            root.id: root
            for root in session.exec(
                select(LibraryRoot).where(LibraryRoot.id.in_(root_ids))
            ).all()
        }
        if root_ids
        else {}
    )

    resolved: list[AudioItem] = []
    skipped: list[dict] = []
    seen: set[int] = set()
    # All filesystem work precedes the first conditional update. A slow volume
    # must not prevent an unrelated session from canceling a task.
    observations = {
        item.id: probe_media(Path(item.file_path), item.scan_stamp)
        for item in items
        if item.library_root_id is None or (
            item.library_root_id in roots_by_id and roots_by_id[item.library_root_id].is_enabled
        )
    }
    availability_changed = False

    for audio_id in audio_ids:
        if audio_id in seen:
            skipped.append({"audio_id": audio_id, "reason": "duplicate"})
            continue

        seen.add(audio_id)
        item = items_by_id.get(audio_id)
        if item is None:
            skipped.append({"audio_id": audio_id, "reason": "deleted"})
            continue

        if item.library_root_id is not None:
            root = roots_by_id.get(item.library_root_id)
            if root is None or not root.is_enabled:
                skipped.append({"audio_id": audio_id, "reason": "disabled_root"})
                continue

        observation = observations[audio_id]
        available = False if observation == "changed" else observation
        if available is not None and available == item.is_missing:
            availability_changed = True
            if not set_audio_availability(session, item, available):
                available = None
        if not available:
            reason = "media_changed" if observation == "changed" else "missing"
            skipped.append({"audio_id": audio_id, "reason": reason})
            continue
        resolved.append(item)

    items_with_tags = audio_rows_with_tags_dicts(session, resolved)
    if availability_changed:
        session.commit()

    return {
        "items": items_with_tags,
        "skipped": skipped,
    }


def get_audio_item(session: Session, audio_id: int) -> dict:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")

    tags = tags_for_audio(session, audio_id)

    return {
        "audio": item,
        "tags": tags,
    }


def update_audio_item(
    session: Session, audio_id: int, data: dict, *, media_version: str | None = None, expected: dict | None = None
) -> AudioItem:
    command = update(AudioItem).where(AudioItem.id == audio_id)
    if media_version is not None:
        command = command.where(AudioItem.media_version == media_version)
    for key, value in (expected or {}).items():
        field = getattr(AudioItem, key)
        command = command.where(
            field == value if key == "is_favorite" else func.coalesce(field, "") == (value or "")
        )
    try:
        changed = session.execute(
            command.values(**data, updated_at=now_iso()).execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            current = session.get(AudioItem, audio_id, populate_existing=True)
            if current is None:
                raise ServiceError(404, "Audio item not found")
            if media_version is not None and current.media_version != media_version:
                raise ServiceError(409, "Media changed. Reload before saving.", "audio.media_changed")
            raise ServiceError(
                409, "A field you edited has changed. Reload before saving.", "audio.metadata_conflict"
            )
        stage_index_refresh(session, audio_id)
        session.commit()
        return session.get(AudioItem, audio_id, populate_existing=True)
    except Exception:
        session.rollback()
        raise


def relocate_audio_item(
    session: Session,
    audio_id: int,
    file_path_value: str,
    *, media_version: str, expected_file_path: str,
) -> AudioItem:
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")

    if item.media_version != media_version or item.file_path != expected_file_path:
        raise ServiceError(409, "Recording changed. Reload first.", "audio.media_changed")
    new_path, root = path_within_configured_root(session, file_path_value)
    if new_path.suffix.lower() not in SUPPORTED_EXTS:
        raise ServiceError(400, "Unsupported audio format")
    library_root_id = root.id

    exists = session.exec(
        select(AudioItem).where(
            AudioItem.file_path == str(new_path),
            AudioItem.id != audio_id,
        )
    ).first()

    if exists:
        raise ServiceError(409, "Another audio item already uses this file path")

    stat = new_path.stat()
    file_hash = _calculate_audio_item_file_hash(session, new_path, stat.st_size)
    meta = read_audio_metadata(new_path)

    digest = verified_digest(new_path)
    previous = None
    if not item.content_sha256 and item.file_path != str(new_path):
        try:
            old, _ = path_within_configured_root(session, item.file_path)
            previous = verified_digest(old)
        except (OSError, ServiceError):
            pass
    replace_content(session, item, digest, previous=previous)
    bind_location(item, new_path, library_root_id, stat)
    item.file_hash = file_hash

    for key, value in meta.items():
        setattr(item, key, value)

    old_cover = item.cover_path
    if item.cover_source != "user":
        extracted = extract_embedded_cover(new_path, item.id)
        item.cover_path = extracted["cover_path"] if extracted else None
        item.cover_source = "embedded" if extracted else None
    next_cover = item.cover_path
    session.add(item)
    try:
        session.flush()
        stage_index_refresh(session, int(item.id))
        session.commit()
    except Exception:
        session.rollback()
        if next_cover != old_cover:
            delete_managed_cover_file(next_cover)
        raise
    if next_cover != old_cover:
        delete_managed_cover_file(old_cover)
    session.refresh(item)
    logger.info("Audio item relocated id=%s", audio_id)

    return item


def accept_suggestion(session: Session, audio_id: int, payload: SuggestionAcceptance) -> AudioItem:
    # Resolve the published value again while holding the writer. The client selects
    # a result, it cannot supply a replacement description or arbitrary AI tags.
    reserve_writer(session)
    result = get_audio_ai_suggestions(session, audio_id)
    if (result["media_version"] != payload.media_version
            or result["task_id"] != payload.task_id or result.get("attempt") != payload.attempt
            or not result["description"] or not set(payload.tags).issubset(result["tags"])):
        raise ServiceError(409, "Suggestion no longer available", "ai.suggestion_changed")
    if payload.kind == "description":
        audio = session.get(AudioItem, audio_id)
        if (audio.description_user or "") != payload.expected_description:
            raise ServiceError(409, "Description changed. Reload first.", "audio.metadata_conflict")
        task = session.get(AITask, payload.task_id)
        output = parse_task_payload(task.output_payload)
        audio.description_user = result["description"]
        audio.updated_at = now_iso()
        # The metadata trigger clears analysis on all description edits. Reattach
        # only this verified result, in the same writer transaction.
        status = audio.ai_status
        session.flush()
        session.refresh(audio)
        audio.description_ai = result["description"]
        audio.analysis_task_id = task.id
        audio.analysis_attempt = task.retry_count
        audio.ai_status = status
        output["accepted_metadata"] = analysis.digest(analysis.metadata(audio))
        task.output_payload = json.dumps(output, ensure_ascii=False)
        session.add_all([audio, task])
        stage_index_refresh(session, audio_id)
        session.commit()
        session.refresh(audio)
        return audio
    add_tags_to_audio(session, audio_id, payload.tags, "ai", media_version=payload.media_version)
    return session.get(AudioItem, audio_id, populate_existing=True)


def get_audio_ai_suggestions(session: Session, audio_id: int) -> dict:
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio item not found")

    task = session.get(AITask, audio.analysis_task_id) if audio.analysis_task_id else None
    if (task and task.audio_id == audio_id and task.task_type == "analyze"
            and task.status == "done" and task.retry_count == audio.analysis_attempt and audio.description_ai):
        payload = parse_task_payload(task.output_payload)
        expected = analysis.current_source(session, audio)
        if expected["metadata_sha256"] in (payload.get("published_metadata"), payload.get("accepted_metadata")) and all(
            payload.get(key) == value for key, value in {
            "source_revision_id": expected["source_revision_id"],
            "source_revision_created_at": expected["source_revision_created_at"],
            "description": audio.description_ai,
        }.items()):
            tags = payload.get("tags", [])
            return {
                "media_version": audio.media_version,
                "attempt": task.retry_count,
                "task_id": task.id,
                "description": audio.description_ai,
                "tags": [str(x).strip() for x in tags if str(x).strip()] if isinstance(tags, list) else [],
                "language": payload.get("language") or audio.language,
                "raw_content": payload.get("raw_content"),
            }

    return {
        "task_id": None,
        "media_version": audio.media_version,
        "description": None,
        "tags": [],
        "language": audio.language,
        "raw_content": None,
    }
