"""Immutable task inputs. Never copy a credential or local path to a task."""

import os
from pathlib import Path

from sqlmodel import Session

from ...models import AudioItem
from ...services.errors import ServiceError
from ...settings_reader import ProviderSettings


def provider_revision(session: Session, kind: str) -> str:
    return ProviderSettings.read(session, kind).revision


def file_stamp(path: Path) -> list[int]:
    return stat_identity(path.stat())


def stat_identity(stat: os.stat_result) -> list[int]:
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def task_inputs(
    session: Session,
    audio: AudioItem,
    kind: str,
    payload: dict | None = None,
    *,
    path: Path | None = None,
    revision: str | None = None,
) -> dict:
    provider = "asr" if kind == "transcribe" else "llm"
    values = dict(payload or {})
    if revision is None:
        settings = ProviderSettings.read(session, provider)
        revision = settings.revision
        if provider == "llm":
            values["llm"] = {
                key: settings.values.get("llm." + key)
                for key in ("endpoint", "model_name")
            }
    values.update(
        public_id=audio.public_id,
        media_version=audio.media_version,
        provider_revision=revision,
    )
    if path is not None:
        values["file_stamp"] = file_stamp(path)
    return values


def check_media(audio: AudioItem, inputs: dict) -> None:
    if (
        inputs.get("public_id") != audio.public_id
        or inputs.get("media_version") != audio.media_version
    ):
        raise ServiceError(
            409,
            "Media changed. Review the file and start a new task.",
            "audio.media_changed",
        )
