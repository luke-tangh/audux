"""Validated Lite UI state in the existing per-library SQLite settings table."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, delete, select

from ..models import Setting, now_iso
from .errors import ServiceError


PREFIX = "ui.lite."
CHOICES = {
    "audux-theme": {"light", "dark", "system"},
    "audux-language": {"zh-CN", "en", "system"},
    "audux-list-density": {"compact", "comfortable"},
    "audux.sidebar.collapsed": {"true", "false"},
    "playbackRate": {"0.75", "1", "1.25", "1.5", "2"},
}
AudioId = Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]


class PlaybackSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[2]
    media_versions: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(max_length=500)
    audio_ids: list[AudioId] = Field(max_length=500)
    current_audio_id: AudioId | None
    current_index: int | None = Field(default=None, strict=True, ge=0, lt=500)

    @model_validator(mode="after")
    def validate_position(self):
        if len(self.media_versions) != len(self.audio_ids):
            raise ValueError("Every occurrence requires a media version")
        index = self.current_index
        if index is not None and (index >= len(self.audio_ids) or self.audio_ids[index] != self.current_audio_id):
            raise ValueError("Playback position does not match the selected recording")
        return self


class ActivityPosition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    x: float
    y: float


JSON_VALUES = {
    "audux-playback-session": PlaybackSession,
    "audux.activity-center.position.v1": ActivityPosition,
}
KEYS = CHOICES.keys() | JSON_VALUES.keys() | {"volume"}


def _valid(key: str, value: str) -> bool:
    if len(value) > (81_920 if key == "audux-playback-session" else 16_384):
        return False
    if key in CHOICES:
        return value in CHOICES[key]
    try:
        if key == "volume":
            return 0 <= float(value) <= 1
        JSON_VALUES[key].model_validate_json(value)
        return True
    except (ValueError, ValidationError):
        return False


def read_preferences(session: Session) -> dict[str, str]:
    rows = session.exec(select(Setting).where(Setting.key.in_([PREFIX + key for key in KEYS])))
    return {
        key: row.value
        for row in rows
        if _valid(key := row.key.removeprefix(PREFIX), row.value)
    }


def update_preferences(session: Session, changes: dict[str, str | None]) -> None:
    if not changes or any(
        key not in KEYS or (value is not None and not _valid(key, value))
        for key, value in changes.items()
    ):
        raise ServiceError(422, "Invalid Lite preference", "lite.invalid_preference")

    # Patch individual keys so two tabs changing different controls cannot
    # overwrite each other's preferences with stale snapshots.
    for key, value in changes.items():
        if value is None:
            session.exec(delete(Setting).where(Setting.key == PREFIX + key))
        else:
            statement = insert(Setting).values(key=PREFIX + key, value=value, updated_at=now_iso())
            session.exec(statement.on_conflict_do_update(
                index_elements=[Setting.key],
                set_={"value": value, "updated_at": statement.excluded.updated_at},
            ))
    session.commit()
