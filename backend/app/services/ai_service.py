import json
import time
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..asr_config import parse_task_input_payload
from ..modules.transcript.admission import check_target, validated_payload
from ..ai_client import (
    call_openai_compatible_chat,
    get_ai_message_content,
    list_openai_compatible_models,
    probe_openai_compatible_capabilities,
)
from ..local_security import (
    _llm_privacy_warning,
    ensure_llm_endpoint_allowed,
)
from ..logger import get_logger
from ..models import AITask, AudioItem, Setting, now_iso
from ..schemas import LLMModelDiscoveryConfig
from ..task_repository import ActiveTaskConflict, get_active_task, request_task_cancel, stage_retry
from .errors import ServiceError
from .settings_service import validate_llm_endpoint
from .task_state import BUSY_AUDIO_TASK_STATUSES, is_unique_constraint_error


logger = get_logger(__name__)


def _probe_endpoint(session: Session, requested: str) -> str:
    endpoint = validate_llm_endpoint(requested)
    if not endpoint:
        raise ServiceError(400, "endpoint is required", "ai.endpoint_required")
    if not ensure_llm_endpoint_allowed(session, endpoint):
        return endpoint

    # Remote probes must use the exact provider authorized in settings.
    saved = session.get(Setting, "llm.endpoint")
    allowed = validate_llm_endpoint(saved.value) if saved and saved.value else ""
    if not allowed or allowed != endpoint:
        raise ServiceError(
            400, "Save and allow the remote LLM endpoint before testing it.",
            "security.remote_llm_not_allowed",
        )
    return allowed


async def discover_llm_models(session: Session, payload: LLMModelDiscoveryConfig) -> dict:
    endpoint = _probe_endpoint(session, payload.endpoint)
    warning = _llm_privacy_warning(endpoint)

    try:
        models = await list_openai_compatible_models(
            endpoint=endpoint,
            api_key=payload.api_key or None,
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


def enqueue_analyze(session: Session, audio_id: int) -> dict:
    audio = session.get(AudioItem, audio_id)
    if not audio:
        raise ServiceError(404, "Audio not found")

    if audio.ai_status in BUSY_AUDIO_TASK_STATUSES:
        raise ServiceError(409, "Analyze task is already pending, running or canceling")

    if get_active_task(session, audio_id, "analyze"):
        raise ServiceError(409, "Analyze task is already pending, running or canceling")

    endpoint = session.get(Setting, "llm.endpoint")
    model_name = session.get(Setting, "llm.model_name")

    if not endpoint or not endpoint.value or not model_name or not model_name.value:
        raise ServiceError(400, "LLM endpoint or model_name is not configured")

    warning = ensure_llm_endpoint_allowed(session, endpoint.value)
    if warning:
        logger.warning("Analyze uses non-local LLM endpoint: %s", endpoint.value)

    task = AITask(
        audio_id=audio_id,
        task_type="analyze",
        status="pending",
        input_payload=json.dumps({}, ensure_ascii=False),
        updated_at=now_iso(),
    )

    audio.ai_status = "pending"
    audio.updated_at = now_iso()

    session.add(audio)
    session.add(task)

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

    endpoint = _probe_endpoint(session, payload.endpoint)
    warning = _llm_privacy_warning(endpoint)

    try:
        started_at = time.perf_counter()
        response = await call_openai_compatible_chat(
            endpoint=endpoint,
            model_name=payload.model_name,
            api_key=payload.api_key or None,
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
        capabilities = await probe_openai_compatible_capabilities(
            endpoint=endpoint,
            model_name=payload.model_name,
            api_key=payload.api_key or None,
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


def retry_ai_task(session: Session, task_id: int) -> AITask:
    task = session.get(AITask, task_id)
    if not task:
        raise ServiceError(404, "Task not found")

    if task.status not in ["failed", "canceled"]:
        raise ServiceError(400, "Only failed/canceled task can be retried")

    if get_active_task(session, task.audio_id, task.task_type, exclude_task_id=task.id):
        raise ServiceError(409, "Another task is already active")

    if task.task_type == "analyze":
        endpoint = session.get(Setting, "llm.endpoint")
        model_name = session.get(Setting, "llm.model_name")

        if not endpoint or not endpoint.value or not model_name or not model_name.value:
            raise ServiceError(400, "LLM endpoint or model_name is not configured")

        warning = ensure_llm_endpoint_allowed(session, endpoint.value)
        if warning:
            logger.warning("Retry analyze uses non-local LLM endpoint: %s", endpoint.value)

    input_payload = task.input_payload
    if task.task_type == "transcribe":
        check_target(session, task.audio_id)
        payload = validated_payload(session, parse_task_input_payload(input_payload))
        input_payload = json.dumps(payload, ensure_ascii=False)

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


def cancel_ai_task(session: Session, task_id: int) -> AITask:
    initial = session.get(AITask, task_id)
    if initial and initial.status not in BUSY_AUDIO_TASK_STATUSES:
        raise ServiceError(400, "Task cannot be canceled")
    task = request_task_cancel(session, task_id)
    if not task:
        raise ServiceError(404, "Task not found")
    if task.status not in {"canceled", "cancel_requested"}:
        raise ServiceError(400, "Task cannot be canceled")
    session.commit()
    session.refresh(task)
    return task
