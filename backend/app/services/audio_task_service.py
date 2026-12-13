"""Batch AI/ASR task admission and status queries for audio items."""

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from ..modules.transcript.admission import stage_transcription, validated_payload
from ..local_security import ensure_llm_endpoint_allowed
from ..logger import get_logger
from ..models import AITask, AudioItem, Setting, now_iso
from ..task_repository import get_active_task
from .errors import ServiceError
from .task_state import BUSY_AUDIO_TASK_STATUSES, is_unique_constraint_error


logger = get_logger(__name__)


def task_statuses(session: Session, audio_ids: list[int]) -> list[dict]:
    """Poll only the status columns of visible, busy audio items."""
    rows = session.exec(
        select(AudioItem.id, AudioItem.transcript_status, AudioItem.ai_status)
        .where(col(AudioItem.id).in_(audio_ids))
    )
    return [dict(row._mapping) for row in rows]


def _enqueue_tasks(
    session: Session,
    audio_ids: list[int],
    *,
    asr_payload: dict | None = None,
) -> dict:
    task_type = "transcribe" if asr_payload is not None else "analyze"
    created_task_ids: list[int] = []
    skipped: list[int] = []
    errors: list[dict] = []
    seen_audio_ids: set[int] = set()

    for audio_id in audio_ids:
        if audio_id in seen_audio_ids:
            skipped.append(audio_id)
            continue
        seen_audio_ids.add(audio_id)

        try:
            with session.begin_nested():
                if asr_payload is not None:
                    try:
                        task = stage_transcription(session, audio_id, asr_payload)
                    except ServiceError as error:
                        if error.code == "transcript.task_active":
                            skipped.append(audio_id)
                        else:
                            errors.append({"audio_id": audio_id, "error": error.detail})
                        continue
                else:
                    audio = session.get(AudioItem, audio_id)
                    if not audio:
                        errors.append({"audio_id": audio_id, "error": "Audio not found"})
                        continue
                    if audio.ai_status in BUSY_AUDIO_TASK_STATUSES or get_active_task(session, audio_id, task_type):
                        skipped.append(audio_id)
                        continue
                    audio.ai_status = "pending"
                    audio.updated_at = now_iso()
                    task = AITask(audio_id=audio_id, task_type=task_type, input_payload="{}", updated_at=audio.updated_at)
                    session.add_all([audio, task])
                    session.flush()
                if task.id is not None:
                    created_task_ids.append(int(task.id))
        except IntegrityError as error:
            if is_unique_constraint_error(error):
                skipped.append(audio_id)
                continue
            raise

    session.commit()
    logger.info(
        "Batch %s created=%s skipped=%s",
        task_type,
        len(created_task_ids),
        len(skipped),
    )
    return {
        "created": len(created_task_ids),
        "skipped": len(skipped),
        "errors": errors,
        "task_ids": created_task_ids,
    }


def batch_transcribe(session: Session, audio_ids: list[int], fingerprint: str | None = None) -> dict:
    return _enqueue_tasks(session, audio_ids, asr_payload=validated_payload(session, fingerprint=fingerprint))


def batch_analyze(session: Session, audio_ids: list[int]) -> dict:
    endpoint = session.get(Setting, "llm.endpoint")
    model_name = session.get(Setting, "llm.model_name")
    if not endpoint or not endpoint.value or not model_name or not model_name.value:
        raise ServiceError(400, "LLM endpoint or model_name is not configured")

    warning = ensure_llm_endpoint_allowed(session, endpoint.value)
    if warning:
        logger.warning("Batch analyze uses non-local LLM endpoint: %s", endpoint.value)

    result = _enqueue_tasks(session, audio_ids)
    return {
        **result,
        "privacy_warning": warning,
        "privacy_warning_code": "llm.remote" if warning else None,
    }
