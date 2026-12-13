import asyncio
import json

from sqlmodel import Session

from . import db
from .logger import get_logger
from .models import AITask, AudioItem, now_iso
from .services.errors import ServiceError, error_code_for_detail
from .settings_reader import get_setting, get_setting_float, get_setting_int
from .task_handlers import _build_analyze_prompt, handle_analyze_task, handle_transcribe_task
from .task_repository import (
    ActiveTaskConflict,
    CANCEL_REQUEST_STATUSES,
    TaskCanceled,
    TaskSnapshot,
    _snapshot_task,
    _set_audio_task_status_no_commit,
    claim_next_pending_task,
    create_task,
    finalize_canceled_task,
    get_active_task,
    is_task_canceled,
    recover_interrupted_tasks,
    set_audio_task_status,
)
from .task_runtime import run_blocking, transition
from .worker_supervisor import PersistentWorker


logger = get_logger(__name__)
engine = db.engine
_worker = PersistentWorker("ai_asr", 1.0)


def _mark_task_failed_or_canceled_after_exception(task_id: int, exc: Exception):
    with Session(db.engine) as session:
        if not transition(session, AITask, task_id, ("running", "cancel_requested")):
            return
        fresh = session.get(AITask, task_id, populate_existing=True)

        if fresh and fresh.status in CANCEL_REQUEST_STATUSES:
            finalize_canceled_task(session, task_id)
            return

        if not fresh:
            return

        fresh.status = "failed"
        fresh.error_message = str(exc)
        fresh.error_code = (
            exc.code if isinstance(exc, ServiceError) else error_code_for_detail(str(exc))
        )
        fresh.error_params = json.dumps(
            exc.params if isinstance(exc, ServiceError) else {}, ensure_ascii=False
        )
        fresh.finished_at = now_iso()
        fresh.updated_at = now_iso()
        session.add(fresh)

        audio = session.get(AudioItem, fresh.audio_id)
        if audio:
            if fresh.task_type == "transcribe":
                audio.transcript_status = "failed"
                if fresh.error_code == "audio.file_missing":
                    audio.is_missing = True
            if fresh.task_type == "analyze":
                audio.ai_status = "failed"

            audio.updated_at = now_iso()
            session.add(audio)

        session.commit()


def _claim_snapshot() -> TaskSnapshot | None:
    with Session(db.engine) as session:
        task = claim_next_pending_task(session)
        return _snapshot_task(task) if task else None


def _finalize_canceled(task_id: int) -> None:
    with Session(db.engine) as session:
        finalize_canceled_task(session, task_id)


async def _worker_iteration() -> None:
    snapshot = await run_blocking(_claim_snapshot)
    if not snapshot:
        return

    try:
        if snapshot.task_type == "transcribe":
            await handle_transcribe_task(snapshot)
        elif snapshot.task_type == "analyze":
            await handle_analyze_task(snapshot)
        else:
            raise ValueError(f"Unknown task type: {snapshot.task_type}")
    except TaskCanceled:
        await run_blocking(_finalize_canceled, snapshot.id)
    except Exception as error:
        logger.exception("AI/ASR task failed id=%s", snapshot.id)
        await run_blocking(_mark_task_failed_or_canceled_after_exception, snapshot.id, error)


def start_worker_once() -> asyncio.Task[None]:
    return _worker.start(_worker_iteration, recover_interrupted_tasks)


async def stop_worker() -> None:
    await _worker.stop()
