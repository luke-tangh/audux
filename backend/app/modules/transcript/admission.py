"""Transcription admission shared by HTTP, batch, organization and Agent commands."""

import json
from pathlib import Path

from sqlmodel import Session

from ...asr_config import (
    ASR_PROVIDER_EXTERNAL,
    build_asr_task_payload,
    resolve_asr_task_config,
)
from ...local_security import ensure_asr_endpoint_allowed
from ...logger import get_logger
from ...models import AITask, AudioItem, now_iso
from ...services.errors import ServiceError
from ...services.media_paths import path_within_configured_root, set_audio_availability
from ...services.task_state import BUSY_AUDIO_TASK_STATUSES
from ...services.whisper_component_service import is_whisper_companion_available
from ...task_repository import get_active_task


logger = get_logger(__name__)


def validated_payload(session: Session, saved: dict | None = None) -> dict:
    """Retries keep their original provider configuration, including the endpoint."""
    try:
        payload = (
            build_asr_task_payload(session)
            if saved is None
            else {"asr": resolve_asr_task_config(saved)}
        )
    except ValueError as error:
        raise ServiceError(400, str(error)) from error
    config = payload["asr"]
    if config["provider"] == ASR_PROVIDER_EXTERNAL:
        if ensure_asr_endpoint_allowed(session, config["endpoint"]):
            logger.warning("Transcribe uses a non-local ASR endpoint")
    elif not is_whisper_companion_available():
        raise ServiceError(
            409, "Whisper component is not installed. Install it from Settings > ASR."
        )
    return payload


def checked_media_path(session: Session, audio: AudioItem) -> Path:
    try:
        path, _ = path_within_configured_root(session, audio.file_path)
    except ServiceError as error:
        if error.code == "audio.file_missing":
            set_audio_availability(session, audio, False)
        raise
    set_audio_availability(session, audio, True)
    return path


def check_target(session: Session, audio_id: int) -> AudioItem:
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio not found")
    if audio.transcript_status in BUSY_AUDIO_TASK_STATUSES or get_active_task(
        session, audio_id, "transcribe"
    ):
        raise ServiceError(
            409, "Transcribe task is already pending, running or canceling"
        )
    checked_media_path(session, audio)
    return audio


def stage_transcription(
    session: Session, audio_id: int, payload: dict | None = None
) -> AITask:
    """Stage the task and its audio state in the caller's transaction."""
    audio = check_target(session, audio_id)
    if payload is None:
        payload = validated_payload(session)
    audio.transcript_status = "pending"
    audio.updated_at = now_iso()
    task = AITask(
        audio_id=audio_id,
        task_type="transcribe",
        status="pending",
        input_payload=json.dumps(payload, ensure_ascii=False),
        updated_at=audio.updated_at,
    )
    session.add_all([audio, task])
    session.flush()
    return task
