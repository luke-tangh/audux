import json
import time
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..ai_client import (
    call_openai_compatible_chat,
    get_ai_message_content,
    list_openai_compatible_models,
    probe_openai_compatible_capabilities,
)
from ..db import reserve_writer
from ..local_security import (
    _llm_privacy_warning,
    ensure_llm_endpoint_allowed,
)
from ..models import AITask, AudioItem
from ..modules.jobs import analysis, confirmations
from ..modules.jobs.inputs import check_media
from ..modules.transcript.admission import (
    check_target,
    require_preview,
    transcription_inputs,
    validated_payload,
)
from ..schemas import LLMModelDiscoveryConfig
from ..settings_reader import ProviderSettings
from ..task_repository import (
    ActiveTaskConflict,
    get_active_task,
    request_task_cancel,
    stage_retry,
)
from .errors import ServiceError
from .settings_service import validate_llm_endpoint
from .task_state import BUSY_AUDIO_TASK_STATUSES, is_unique_constraint_error, parse_task_payload


def _probe_endpoint(session: ProviderSettings, requested: str) -> str:
    endpoint = validate_llm_endpoint(requested)
    if not endpoint:
        raise ServiceError(400, "endpoint is required", "ai.endpoint_required")
    if not ensure_llm_endpoint_allowed(session, endpoint):
        return endpoint

    # Remote probes must use the exact provider authorized in settings.
    saved = session.values.get("llm.endpoint")
    allowed = validate_llm_endpoint(saved) if saved else ""
    if not allowed or allowed != endpoint:
        raise ServiceError(
            400, "Save and allow the remote LLM endpoint before testing it.",
            "security.remote_llm_not_allowed",
        )
    return allowed


def _probe_key(session: ProviderSettings, endpoint: str, supplied: str | None) -> str | None:
    if supplied:
        return supplied
    return session.values.get("llm.api_key") if session.values.get("llm.endpoint") == endpoint else None


async def discover_llm_models(session: Session, payload: LLMModelDiscoveryConfig) -> dict:
    settings = ProviderSettings.read(session, "llm")
    endpoint = _probe_endpoint(settings, payload.endpoint)
    warning = _llm_privacy_warning(endpoint)

    try:
        models = await list_openai_compatible_models(
            endpoint=endpoint,
            api_key=_probe_key(settings, endpoint, payload.api_key),
            timeout=payload.timeout,
        )
    except Exception as error:
        raise ServiceError(
            400,
            "Failed to discover LLM models",
            "ai.model_discovery_failed",
            {"error": "Model discovery failed"},
        ) from error

    return {
        "models": models,
        "is_local_endpoint": warning is None,
        "privacy_warning": warning,
        "privacy_warning_code": "llm.remote" if warning else None,
    }


def enqueue_analyze(session: Session, audio_id: int, fingerprint: str) -> dict:
    reserve_writer(session)
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio not found")

    if audio.ai_status in BUSY_AUDIO_TASK_STATUSES:
        raise ServiceError(409, "Analyze task is already pending, running or canceling")

    if get_active_task(session, audio_id, "analyze"):
        raise ServiceError(409, "Analyze task is already pending, running or canceling")

    payload = {**analysis.destination(session), "source": analysis.current_source(session, audio)}
    confirmations.consume(
        session, "single_analysis", fingerprint, analysis.fingerprint(audio, payload), "ai.provider_changed"
    )
    warning = _llm_privacy_warning(payload["llm"]["endpoint"])
    task = analysis.stage(session, audio, payload)
    try:
        session.commit()
    except IntegrityError as e:
        session.rollback()

        if is_unique_constraint_error(e):
            raise ServiceError(
                409,
                "Analyze task is already pending, running or canceling",
            ) from e

        raise

    session.refresh(task)

    return {
        **task.model_dump(),
        "privacy_warning": warning,
        "privacy_warning_code": "llm.remote" if warning else None,
    }


async def test_llm_config(session: Session, payload) -> dict:
    if not payload.endpoint or not payload.model_name:
        raise ServiceError(400, "endpoint and model_name are required")

    settings = ProviderSettings.read(session, "llm")
    endpoint = _probe_endpoint(settings, payload.endpoint)
    warning = _llm_privacy_warning(endpoint)

    revision = settings.revision
    try:
        started_at = time.perf_counter()
        response = await call_openai_compatible_chat(
            endpoint=endpoint,
            model_name=payload.model_name,
            api_key=_probe_key(settings, endpoint, payload.api_key),
            timeout=payload.timeout,
            max_tokens=payload.max_tokens or 64,
            temperature=payload.temperature if payload.temperature is not None else 0,
            messages=[
                {
                    "role": "system",
                    "content": "You are a connection test assistant. Reply briefly.",
                },
                {
                    "role": "user",
                    "content": "Return exactly: ok",
                },
            ],
        )

        content = get_ai_message_content(response)
        settings = ProviderSettings.read(session, "llm")
        settings.require(revision)
        _probe_endpoint(settings, endpoint)
        capabilities = await probe_openai_compatible_capabilities(
            endpoint=endpoint,
            model_name=payload.model_name,
            api_key=_probe_key(settings, endpoint, payload.api_key),
            timeout=payload.timeout,
        )
        latency_ms = round((time.perf_counter() - started_at) * 1000)

        return {
            "ok": True,
            "content": content,
            "latency_ms": latency_ms,
            "model_name": payload.model_name,
            "is_local_endpoint": warning is None,
            "privacy_warning": warning,
            "privacy_warning_code": "llm.remote" if warning else None,
            "capabilities": {
                "structured_output": capabilities.structured_output,
                "tool_calling": capabilities.tool_calling,
                "streaming_tool_calling": capabilities.streaming_tool_calling,
                "agent_execution": capabilities.agent_execution,
            },
        }

    except Exception as e:
        raise ServiceError(400, "LLM connection test failed") from e


def list_ai_tasks(
    session: Session,
    status: Optional[str] = None,
    task_type: Optional[str] = None,
    audio_id: Optional[int] = None,
    limit: int = 100,
    offset: int = 0,
) -> list[AITask]:
    stmt = select(AITask)

    if status:
        stmt = stmt.where(AITask.status == status)

    if task_type:
        stmt = stmt.where(AITask.task_type == task_type)

    if audio_id is not None:
        stmt = stmt.where(AITask.audio_id == audio_id)

    stmt = stmt.order_by(AITask.created_at.desc()).offset(offset).limit(limit)
    return session.exec(stmt).all()


def get_ai_task(session: Session, task_id: int) -> AITask:
    task = session.get(AITask, task_id)
    if not task:
        raise ServiceError(404, "Task not found")
    return task


def _current_attempt(session: Session, task_id: int, expected_attempt: int) -> AITask:
    reserve_writer(session)
    task = get_ai_task(session, task_id)
    if task.retry_count != expected_attempt:
        raise ServiceError(409, "Task attempt changed", "ai.attempt_changed")
    return task


def retry_ai_task(
    session: Session, task_id: int, fingerprint: str | None = None, *, expected_attempt: int
) -> AITask:
    task = _current_attempt(session, task_id, expected_attempt)

    if task.status not in ["failed", "canceled"]:
        raise ServiceError(400, "Only failed/canceled task can be retried")

    if get_active_task(session, task.audio_id, task.task_type, exclude_task_id=task.id):
        raise ServiceError(409, "Another task is already active")

    input_payload = task.input_payload
    if task.task_type == "transcribe":
        audio, path = check_target(session, task.audio_id)
        saved = parse_task_payload(input_payload)
        payload = validated_payload(session, saved)
        check_media(audio, saved)
        expected = require_preview(session, audio, path, payload, fingerprint, task)
        input_payload = json.dumps(transcription_inputs(session, audio, payload, expected, path=path), ensure_ascii=False)
    else:
        previous = parse_task_payload(input_payload)
        audio = session.get(AudioItem, task.audio_id)
        check_media(audio, previous)
        analysis.require_source(previous.get("source"), analysis.current_source(session, audio))
        analysis.destination(session, expected_revision=previous.get("provider_revision", ""))

    try:
        stage_retry(session, task, input_payload)
        session.commit()
    except (ActiveTaskConflict, IntegrityError) as error:
        session.rollback()
        if isinstance(error, ActiveTaskConflict) or is_unique_constraint_error(error):
            raise ServiceError(409, "Another task is already active") from error
        raise

    session.refresh(task)
    return task


def cancel_ai_task(session: Session, task_id: int, expected_attempt: int) -> AITask:
    _current_attempt(session, task_id, expected_attempt)
    task = request_task_cancel(session, task_id)
    if not task:
        raise ServiceError(404, "Task not found")
    if task.status not in {"canceled", "cancel_requested"}:
        raise ServiceError(400, "Task cannot be canceled")
    session.commit()
    session.refresh(task)
    return task
