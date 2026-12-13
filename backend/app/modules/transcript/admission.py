"""Transcription admission shared by HTTP, batch, organization and Agent commands."""

import hashlib
import json
from pathlib import Path

from sqlmodel import Session

from ...asr_config import (
    check_asr_destination,
    parse_task_input_payload,
    build_asr_task_payload,
    resolve_asr_task_config,
)
from ...local_security import ensure_asr_endpoint_allowed
from ...logger import get_logger
from ...models import AITask, AudioItem, now_iso
from ...services.errors import ServiceError
from ...services.media_paths import path_within_configured_root, set_audio_availability
from ...services.task_state import BUSY_AUDIO_TASK_STATUSES
from ...task_repository import get_active_task


logger = get_logger(__name__)


def _fingerprint(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def preview_upload(session: Session, task_id: int | None = None) -> dict:
    saved = None
    if task_id is not None:
        task = session.get(AITask, task_id)
        if not task or task.task_type != "transcribe":
            raise ServiceError(404, "Transcription task not found")
        saved = parse_task_input_payload(task.input_payload)
    config = validated_payload(session, saved)["asr"]
    return {**{k: config[k] for k in ("endpoint", "model_name", "chunking_enabled")},
            "fingerprint": _fingerprint(config)}


def validated_payload(session: Session, saved: dict | None = None, *, fingerprint: str | None = None) -> dict:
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
    if fingerprint is not None and fingerprint != _fingerprint(config):
        raise ServiceError(409, "ASR settings changed. Preview again.", "asr.destination_changed")
    check_asr_destination(session, config["endpoint"])
    if ensure_asr_endpoint_allowed(session, config["endpoint"]):
        logger.warning("Transcribe uses a non-local ASR endpoint")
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
