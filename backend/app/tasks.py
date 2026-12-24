import asyncio
import json

from sqlmodel import Session

from . import db
from .logger import get_logger
from .models import AITask, now_iso
from .services.errors import ServiceError, error_code_for_detail
from .task_handlers import handle_analyze_task, handle_transcribe_task
from .task_repository import (
    CANCEL_REQUEST_STATUSES,
    TaskSnapshot,
    _snapshot_task,
    publish_task_status,
    claim_next_pending_task,
    finalize_canceled_task,
    recover_interrupted_tasks,
)
from .task_runtime import TaskCanceled, finalize_with_retry, run_blocking, transition
from .worker_supervisor import PersistentWorker


logger = get_logger(__name__)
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

        publish_task_status(session, fresh)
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
        await finalize_with_retry(_finalize_canceled, snapshot.id)
    except Exception as error:
        logger.exception("AI/ASR task failed id=%s", snapshot.id)
        await finalize_with_retry(_mark_task_failed_or_canceled_after_exception, snapshot.id, error)


def start_worker_once() -> asyncio.Task[None]:
    return _worker.start(_worker_iteration, recover_interrupted_tasks)


async def stop_worker() -> None:
    await _worker.stop()
