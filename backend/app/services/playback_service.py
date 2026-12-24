"""Playback position and listening-event persistence."""

from typing import Optional

from sqlalchemy import update
from sqlmodel import Session

from ..db import reserve_writer
from ..models import AudioItem, PlaybackEvent, now_iso
from .errors import ServiceError


def _record_playback(
    session: Session, audio_id: int, timestamp: str, media_version: str, **fields
) -> None:
    result = session.execute(
        update(AudioItem)
        .where(AudioItem.id == audio_id, AudioItem.media_version == media_version)
        .values(last_played_at=timestamp, **fields)
    )
    if not result.rowcount:
        if session.get(AudioItem, audio_id) is not None:
            raise ServiceError(
                409, "Media changed during playback", "audio.media_changed"
            )
        raise ServiceError(404, "Audio item not found")


def update_playback_position(
    session: Session, audio_id: int, last_position_seconds: float, media_version: str
) -> dict:
    _record_playback(
        session,
        audio_id,
        now_iso(),
        media_version,
        last_position_seconds=last_position_seconds,
    )
    session.commit()
    return {"ok": True}


def increment_play_count(session: Session, audio_id: int, media_version: str) -> dict:
    _record_playback(
        session, audio_id, now_iso(), media_version, play_count=AudioItem.play_count + 1
    )
    session.commit()
    return {"ok": True}


def start_playback_event(
    session: Session,
    audio_id: int,
    start_position_seconds: float,
    media_version: str,
) -> PlaybackEvent:
    timestamp = now_iso()
    _record_playback(
        session, audio_id, timestamp, media_version, play_count=AudioItem.play_count + 1
    )
    event = PlaybackEvent(
        audio_id=audio_id,
        media_version=media_version,
        started_at=timestamp,
        start_position_seconds=start_position_seconds,
        end_position_seconds=start_position_seconds,
    )
    session.add(event)
    session.commit()
    session.refresh(event)
    return event


def update_playback_event(
    session: Session,
    event_id: int,
    *,
    listened_seconds: float,
    end_position_seconds: float,
    completed: bool,
    finish: bool,
    end_reason: Optional[str],
) -> PlaybackEvent:
    reserve_writer(session)
    event = session.get(PlaybackEvent, event_id)
    if not event:
        raise ServiceError(404, "Playback event not found")
    if event.ended_at is not None:
        return event
    if listened_seconds >= event.listened_seconds:
        event.listened_seconds = listened_seconds
        event.end_position_seconds = end_position_seconds
    event.completed = event.completed or completed
    if finish:
        event.ended_at = now_iso()
        event.end_reason = end_reason or ("ended" if completed else "closed")
    session.add(event)
    session.commit()
    session.refresh(event)
    return event
