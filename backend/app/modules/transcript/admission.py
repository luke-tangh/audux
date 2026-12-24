"""Transcription admission shared by HTTP, batch, organization and Agent commands."""

import hashlib
import json
import time
from pathlib import Path

from sqlalchemy import delete
from sqlmodel import Session, select, col

from ...asr_config import (
    build_asr_task_payload,
    check_asr_destination,
    resolve_asr_task_config,
)
from ...local_security import ensure_asr_endpoint_allowed
from ...logger import get_logger
from ...db import reserve_writer
from ...models import AITask, AudioItem, BatchTarget, LibraryRoot, TaskBatch, Transcript, now_iso, audio_title
from ...schemas import UploadPreviewRequest
from ...services.errors import ServiceError
from ...services.media_paths import (
    path_within_configured_root,
    resolve_in_roots,
    set_audio_availability,
)
from ...services.task_state import BUSY_AUDIO_TASK_STATUSES, parse_task_payload
from ...settings_reader import ProviderSettings
from ...task_repository import get_active_task
from ..jobs.confirmations import PREVIEW_LIFETIME
from ..jobs.inputs import check_media, file_stamp, task_inputs

logger = get_logger(__name__)


def _fingerprint(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


UPLOAD_KIND = "single_upload"


def current_revision_id(session: Session, audio: AudioItem) -> int | None:
    return session.exec(select(Transcript.id).where(
        Transcript.audio_id == audio.id, col(Transcript.is_current).is_(True),
        Transcript.media_version == audio.media_version
    )).first()


def _binding(audio: AudioItem, digest: str, revision: int | None, payload: dict,
             task: AITask | None) -> str:
    return _fingerprint({
        "file": digest, "source_revision_id": revision, "config": payload,
        "title": audio_title(audio),
        "retry": [task.id, task.retry_count] if task else None,
    })


def preview_upload(session: Session, request: UploadPreviewRequest) -> dict:
    """A one-item batch whose confirmation is consumed only by enqueue or retry."""
    reserve_writer(session)
    task = None
    audio_id = request.audio_id
    if request.task_id is not None:
        task = session.get(AITask, request.task_id)
        if not task or task.task_type != "transcribe":
            raise ServiceError(404, "Transcription task not found")
        if task.status not in {"failed", "canceled"}:
            raise ServiceError(409, "Task is no longer retryable", "asr.destination_changed")
        audio_id = task.audio_id
    assert audio_id is not None
    audio, path = check_target(session, audio_id)
    saved = parse_task_payload(task.input_payload) if task else None
    if saved is not None:
        check_media(audio, saved)
    elif audio.media_version != request.media_version:
        raise ServiceError(409, "Recording changed. Reload first.", "audio.media_changed")
    payload = validated_payload(session, saved)
    config = payload["asr"]
    revision = current_revision_id(session, audio)
    digest = upload_digest(audio, file_stamp(path))
    now = int(time.time())
    session.execute(delete(TaskBatch).where(col(TaskBatch.created_at) < now - PREVIEW_LIFETIME))
    batch = TaskBatch(kind=UPLOAD_KIND, created_at=now, provider_revision=payload["provider_revision"])
    session.add(batch)
    session.flush()
    session.add(BatchTarget(batch_id=batch.id, audio_id=audio_id, media_version=audio.media_version,
                            source_digest=_binding(audio, digest, revision, payload, task)))
    result = {
        **{k: config[k] for k in ("endpoint", "model_name", "chunking_enabled")},
        "fingerprint": batch.id, "audio_id": audio_id, "revision_id": revision,
        "title": audio_title(audio),
    }
    session.commit()
    return result


def upload_digest(audio: AudioItem, stamp: list[int]) -> str:
    return _fingerprint(
        {"audio": audio.public_id, "media": audio.media_version, "file": stamp}
    )


def matches_upload(
    task: AITask, audio: AudioItem, revision: str, expected: str, *, config: dict | None = None
) -> bool:
    """Reuse only an active, uncanceled attempt for this file and provider."""
    inputs = parse_task_payload(task.input_payload)
    stamp = inputs.get("file_stamp")
    return (
        task.status in {"pending", "running"}
        and isinstance(stamp, list) and len(stamp) == 5 and all(type(part) is int for part in stamp)
        and (config is None or inputs.get("asr") == config)
        and inputs.get("provider_revision") == revision
        and inputs.get("media_version") == audio.media_version
        and inputs.get("public_id") == audio.public_id
        and upload_digest(audio, stamp) == expected
    )


def preview_file(roots: tuple[LibraryRoot, ...], audio: AudioItem) -> str:
    """Unreachable paths cannot later become authorized just by appearing on disk."""
    try:
        path, _ = resolve_in_roots(roots, audio.file_path)
        return upload_digest(audio, file_stamp(path))
    except (ServiceError, OSError):
        return ""


def require_preview(
    session: Session,
    audio: AudioItem,
    path: Path,
    payload: dict,
    fingerprint: str | None,
    task: AITask | None = None,
) -> str:
    """The caller holds the writer until both consumption and task admission commit."""
    digest = upload_digest(audio, file_stamp(path))
    batch = session.get(TaskBatch, fingerprint) if fingerprint else None
    target = session.get(BatchTarget, (fingerprint, audio.id)) if batch else None
    if (not batch or batch.kind != UPLOAD_KIND or batch.created_at < time.time() - PREVIEW_LIFETIME
            or not target or target.state != "ready"
            or target.source_digest != _binding(audio, digest, current_revision_id(session, audio), payload, task)):
        raise ServiceError(409, "Preview expired, consumed or changed. Preview again.", "asr.destination_changed")
    target.state = "consumed"
    session.add(target)
    return digest


def transcription_inputs(
    session: Session,
    audio: AudioItem,
    payload: dict,
    expected: str,
    *,
    path: Path,
) -> dict:
    inputs = task_inputs(
        session,
        audio,
        "transcribe",
        payload,
        path=path,
        revision=payload["provider_revision"],
    )
    if upload_digest(audio, inputs["file_stamp"]) != expected:
        raise ServiceError(409, "Media changed after preview", "audio.media_changed")
    return inputs


def validated_payload(
    session: Session | ProviderSettings, saved: dict | None = None
) -> dict:
    """Retries keep their original provider configuration, including the endpoint."""
    if isinstance(session, Session):
        session = ProviderSettings.read(session, "asr")
    try:
        payload = (
            build_asr_task_payload(session)
            if saved is None
            else {"asr": resolve_asr_task_config(saved)}
        )
    except ValueError as error:
        raise ServiceError(400, str(error)) from error
    payload["provider_revision"] = session.revision
    config = payload["asr"]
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


def check_target(session: Session, audio_id: int) -> tuple[AudioItem, Path]:
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio not found")
    if audio.transcript_status in BUSY_AUDIO_TASK_STATUSES or get_active_task(
        session, audio_id, "transcribe"
    ):
        raise ServiceError(
            409, "Transcribe task is already pending, running or canceling"
        )
    return audio, checked_media_path(session, audio)


def stage_transcription(
    session: Session, audio_id: int, payload: dict | None = None, *, expected: str
) -> AITask:
    """Stage the task and its audio state in the caller's transaction."""
    audio, path = check_target(session, audio_id)
    if payload is None:
        payload = validated_payload(session)
    task = stage_checked_transcription(session, audio, payload, expected, path)
    session.flush()
    return task


def stage_checked_transcription(
    session: Session, audio: AudioItem, payload: dict, expected: str, path: Path
) -> AITask:
    """Use a target checked for active work and root containment in this transaction."""
    inputs = transcription_inputs(session, audio, payload, expected, path=path)
    return stage_transcription_inputs(session, audio, inputs)


def stage_transcription_inputs(session: Session, audio: AudioItem, payload: dict) -> AITask:
    """Persist frozen inputs after checking target identity and consent."""
    if audio.id is None:
        raise ServiceError(404, "Audio not found")
    set_audio_availability(session, audio, True)
    audio.transcript_status = "pending"
    audio.updated_at = now_iso()
    task = AITask(
        audio_id=audio.id,
        task_type="transcribe",
        status="pending",
        input_payload=json.dumps(payload, ensure_ascii=False),
        updated_at=audio.updated_at,
    )
    session.add_all([audio, task])
    return task
