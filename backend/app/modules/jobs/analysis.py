"""Build the preview, worker prompt and published evidence from the same input contract."""

import hashlib
import json

from sqlmodel import Session, col, select

from ...local_security import ensure_llm_endpoint_allowed
from ...models import AITask, AudioItem, Transcript, now_iso, audio_title
from ...services.errors import ServiceError
from ...settings_reader import ProviderSettings
from . import confirmations
from .inputs import task_inputs

LIMITS = {
    "title": 500,
    "author": 500,
    "album": 500,
    "existing_description": 20000,
    "language": 64,
    "transcript": 12000,
}


def destination(session: Session, *, expected_revision: str | None = None) -> dict:
    settings = ProviderSettings.read(session, "llm")
    if expected_revision is not None:
        settings.require(expected_revision)
    endpoint = settings.values.get("llm.endpoint")
    model = settings.values.get("llm.model_name")
    if not endpoint or not model:
        raise ServiceError(
            400, "Configure the LLM before analysis", "ai.not_configured"
        )
    ensure_llm_endpoint_allowed(settings, endpoint)
    return {
        "llm": {"endpoint": endpoint, "model_name": model},
        "provider_revision": settings.revision,
    }


def metadata(audio: AudioItem) -> dict:
    values = {
        "title": audio_title(audio),
        "author": audio.author_user or audio.author_original or "",
        "album": audio.album_user or audio.album_original or "",
        "existing_description": audio.description_user
        or audio.description_original
        or "",
        "language": audio.language or "",
    }
    return {
        **{key: value[: LIMITS[key]] for key, value in values.items()},
        "duration_seconds": audio.duration_seconds,
    }


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def source(audio: AudioItem, revision: tuple[int, str] | None) -> dict:
    return {
        "source_revision_id": revision[0] if revision else None,
        "source_revision_created_at": revision[1] if revision else None,
        "metadata_sha256": digest(metadata(audio)),
    }


def sources(session: Session, items: list[AudioItem]) -> dict[int, dict]:
    revisions = {
        aid: (rid, created)
        for aid, rid, created in session.exec(
            select(Transcript.audio_id, Transcript.id, Transcript.generated_at).where(
                col(Transcript.audio_id).in_([a.id for a in items]),
                col(Transcript.is_current).is_(True),
            )
        )
        if rid is not None
    }
    return {a.id: source(a, revisions.get(a.id)) for a in items if a.id is not None}


def current_source(session: Session, audio: AudioItem) -> dict:
    assert audio.id is not None
    return sources(session, [audio])[audio.id]


def require_source(expected: dict | None, actual: dict) -> None:
    if expected != actual:
        raise ServiceError(
            409, "Analysis source changed. Preview again.", "ai.source_changed"
        )


def fingerprint(audio: AudioItem, payload: dict) -> str:
    return digest([audio.public_id, audio.media_version, payload, LIMITS])


def preview(session: Session, audio_id: int, media_version: str) -> dict:
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio not found")
    if audio.media_version != media_version:
        raise ServiceError(409, "Recording changed. Reload first.", "audio.media_changed")
    payload = {**destination(session), "source": current_source(session, audio)}
    return {
        **payload["llm"],
        "limits": LIMITS,
        "fingerprint": confirmations.issue(session, "single_analysis", fingerprint(audio, payload)),
    }


def stage(session: Session, audio: AudioItem, payload: dict) -> AITask:
    assert audio.id is not None
    inputs = task_inputs(
        session, audio, "analyze", payload, revision=payload["provider_revision"]
    )
    task = AITask(
        task_type="analyze", audio_id=audio.id, input_payload=json.dumps(inputs)
    )
    audio.ai_status, audio.updated_at = "pending", now_iso()
    session.add_all([audio, task])
    return task
