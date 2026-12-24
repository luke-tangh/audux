from sqlalchemy import delete, insert, update
from sqlmodel import Session, select

from ..db import id_values, reserve_writer
from ..modules.library.media import require_media
from ..modules.library.membership import find_tag, resolve_tag, tag_names
from ..logger import get_logger
from ..models import AudioItem, AudioTag, Tag, now_iso
from ..modules.retrieval.indexes import stage_index_refresh
from . import deletion_preview
from .errors import ServiceError


logger = get_logger(__name__)


def list_tags(session: Session) -> list[Tag]:
    return session.exec(select(Tag).order_by(Tag.name)).all()


def update_tag(session: Session, tag_id: int, name_value: str | None) -> Tag:
    reserve_writer(session)
    tag = session.get(Tag, tag_id)
    if not tag:
        raise ServiceError(404, "Tag not found")

    name = " ".join((name_value or "").split())
    if not name:
        raise ServiceError(400, "Tag name is required")

    exists = find_tag(session, name, excluding=tag_id)

    if exists:
        raise ServiceError(409, "Tag name already exists")

    audio_ids = session.exec(
        select(AudioTag.audio_id).where(AudioTag.tag_id == tag_id)
    ).all()

    tag.name = name
    session.add(tag)
    try:
        session.flush()
        stage_index_refresh(session, audio_ids)
        session.commit()
        session.refresh(tag)
    except Exception:
        session.rollback()
        raise
    logger.info("Tag renamed id=%s name=%s", tag_id, name)
    return tag


def delete_tag(session: Session, tag_id: int, force: bool = False, *, expected_revision: str) -> dict:
    reserve_writer(session)
    deletion_preview.check_revision(deletion_preview.tag(session, tag_id), expected_revision)
    tag = session.get(Tag, tag_id)
    if not tag:
        raise ServiceError(404, "Tag not found")

    links = session.exec(
        select(AudioTag).where(AudioTag.tag_id == tag_id)
    ).all()

    if links and not force:
        raise ServiceError(400, "Tag is still used by audio items")

    affected_audio_ids = [link.audio_id for link in links]

    for link in links:
        session.delete(link)

    session.delete(tag)
    try:
        session.flush()
        stage_index_refresh(session, affected_audio_ids)
        session.commit()
    except Exception:
        session.rollback()
        raise

    logger.info("Tag deleted id=%s force=%s", tag_id, force)
    return {
        "ok": True,
        "affected_audio_items": len(affected_audio_ids),
    }


def merge_tag(session: Session, source_tag_id: int, target_tag_id: int, *,
              expected_source_name: str, expected_target_name: str) -> dict:
    reserve_writer(session)
    if source_tag_id == target_tag_id:
        raise ServiceError(400, "Source and target tags must be different")

    source = session.get(Tag, source_tag_id)
    if not source:
        raise ServiceError(404, "Source tag not found")

    target = session.get(Tag, target_tag_id)
    if not target:
        raise ServiceError(404, "Target tag not found")
    if source.name != expected_source_name or target.name != expected_target_name:
        raise ServiceError(409, "Tags changed. Review before merging.", "tag.merge_changed")

    affected_audio_ids = set(session.exec(
        select(AudioTag.audio_id).where(AudioTag.tag_id == source_tag_id)
    ))
    already_linked = set(session.exec(
        select(AudioTag.audio_id).where(AudioTag.tag_id == target_tag_id,
                                        AudioTag.audio_id.in_(id_values(affected_audio_ids)))
    ))
    missing = affected_audio_ids - already_linked
    created_links = len(missing)
    try:
        if missing:
            session.execute(insert(AudioTag), [
                {"audio_id": aid, "tag_id": target_tag_id} for aid in missing
            ])
        session.execute(delete(AudioTag).where(AudioTag.tag_id == source_tag_id))
        session.execute(update(AudioItem).where(AudioItem.id.in_(id_values(affected_audio_ids)))
                        .values(updated_at=now_iso()).execution_options(synchronize_session=False))
        session.delete(source)
        session.flush()
        stage_index_refresh(session, affected_audio_ids)
        session.commit()
        session.refresh(target)
    except Exception:
        session.rollback()
        raise

    logger.info(
        "Tag merged source_id=%s target_id=%s affected_audio=%s",
        source_tag_id,
        target_tag_id,
        len(affected_audio_ids),
    )
    return {
        "ok": True,
        "target_tag": target,
        "affected_audio_items": len(affected_audio_ids),
        "created_links": created_links,
    }


def add_tags_to_audio(
    session: Session,
    audio_id: int,
    tags: list[str],
    source: str = "user",
    *, media_version: str,
) -> list[Tag]:
    reserve_writer(session)
    require_media(session, audio_id, media_version)
    try:
        result = add_tags_to_audio_no_commit(session, audio_id, tags, source)
        stage_index_refresh(session, audio_id)
        session.commit()
        for tag in result:
            session.refresh(tag)
    except Exception:
        session.rollback()
        raise
    return result


def add_tags_to_audio_no_commit(
    session: Session,
    audio_id: int,
    tags: list[str],
    source: str = "user",
) -> list[Tag]:
    """Attach normalized tags without committing, for larger atomic workflows."""
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")

    result = []

    for name in tag_names(tags):
        tag = resolve_tag(session, name, source)
        exists = session.exec(
            select(AudioTag).where(
                AudioTag.audio_id == audio_id,
                AudioTag.tag_id == tag.id,
            )
        ).first()

        if not exists:
            link = AudioTag(audio_id=audio_id, tag_id=tag.id)
            session.add(link)

        result.append(tag)

    item.updated_at = now_iso()
    session.add(item)
    session.flush()
    return result


def remove_audio_tag(session: Session, audio_id: int, tag_id: int, *, media_version: str) -> dict:
    reserve_writer(session)
    require_media(session, audio_id, media_version)
    link = session.get(AudioTag, (audio_id, tag_id))
    if not link:
        raise ServiceError(404, "Audio tag relation not found")

    session.delete(link)

    item = session.get(AudioItem, audio_id)
    if item:
        item.updated_at = now_iso()
        session.add(item)

    try:
        session.flush()
        stage_index_refresh(session, audio_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return {"ok": True}
