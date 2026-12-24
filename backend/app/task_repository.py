import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, cast

from sqlalchemy import CursorResult, select as sql_select, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from . import db
from .logger import get_logger
from .models import AITask, AudioItem, TaskAttempt, Transcript, now_iso
from .modules.jobs import analysis
from .modules.jobs.inputs import task_inputs
from .modules.retrieval.indexes import stage_index_refresh
from .services.errors import ServiceError
from .services.media_paths import path_within_configured_root, probe_file, set_audio_availability
from .services.task_state import (
    BUSY_AUDIO_TASK_STATUSES as ACTIVE_TASK_STATUSES,
    CANCEL_REQUEST_STATUSES,
    INTERRUPTED_AI_TASK_STATUSES as INTERRUPTED_TASK_STATUSES,
    is_unique_constraint_error,
    parse_task_payload,
)
from .task_runtime import TaskCanceled, claim_next_pending, request_cancel, transition

logger = get_logger(__name__)


class ActiveTaskConflict(Exception):
    pass


@dataclass(frozen=True)
class TaskSnapshot:
    id: int
    audio_id: int
    task_type: str
    input_payload: dict


def _snapshot_task(task: AITask) -> TaskSnapshot:
    if task.id is None:
        raise ValueError("Task id is missing")

    return TaskSnapshot(
        id=int(task.id),
        audio_id=int(task.audio_id),
        task_type=str(task.task_type),
        input_payload=parse_task_payload(task.input_payload),
    )


def create_task(
    session: Session,
    audio_id: int,
    task_type: str,
    input_payload: dict | None = None,
) -> AITask:
    audio = session.get(AudioItem, audio_id)
    if audio:
        path = None
        if task_type == "transcribe" and not audio.is_missing:
            try:
                path, _ = path_within_configured_root(session, audio.file_path)
            except ServiceError:
                # Internal bookkeeping tasks may reference detached audio. The worker rechecks paths.
                pass
        if task_type == "analyze":
            input_payload = {**(input_payload or {}), "source": analysis.current_source(session, audio)}
        input_payload = task_inputs(session, audio, task_type, input_payload, path=path)
    task = AITask(
        audio_id=audio_id,
        task_type=task_type,
        status="pending",
        input_payload=json.dumps(input_payload or {}, ensure_ascii=False),
        updated_at=now_iso(),
    )
    session.add(task)

    try:
        session.commit()
    except IntegrityError as e:
        session.rollback()

        if is_unique_constraint_error(e):
            raise ActiveTaskConflict(
                "Another active task already exists for this audio item and task type"
            ) from e

        raise

    session.refresh(task)
    return task


def get_active_task(
    session: Session,
    audio_id: int,
    task_type: str,
    exclude_task_id: Optional[int] = None,
) -> Optional[AITask]:
    stmt = (
        select(AITask)
        .where(AITask.audio_id == audio_id)
        .where(AITask.task_type == task_type)
        .where(col(AITask.status).in_(list(ACTIVE_TASK_STATUSES)))
    )

    if exclude_task_id is not None:
        stmt = stmt.where(AITask.id != exclude_task_id)

    return session.exec(stmt).first()


def _is_task_canceled_by_id(task_id: int) -> bool:
    with Session(db.engine) as session:
        status = session.exec(select(AITask.status).where(AITask.id == task_id)).first()
        return status is None or status in CANCEL_REQUEST_STATUSES


def _set_audio_task_status_no_commit(
    session: Session,
    audio_id: int,
    task_type: str,
    status: str,
):
    audio = session.get(AudioItem, audio_id)
    if not audio:
        return

    if task_type == "transcribe":
        audio.transcript_status = status

    if task_type == "analyze":
        audio.ai_status = status

    audio.updated_at = now_iso()
    session.add(audio)


def _release_stale_status(session: Session, audio: AudioItem, task: AITask) -> None:
    """Rebuild only a busy indicator left by a retired attempt."""
    transcribing = task.task_type == "transcribe"
    status = audio.transcript_status if transcribing else audio.ai_status
    if status not in ACTIVE_TASK_STATUSES or task.status in ACTIVE_TASK_STATUSES:
        return
    if get_active_task(session, task.audio_id, task.task_type, exclude_task_id=task.id):
        return
    if transcribing:
        has_output = session.exec(
            select(Transcript.id).where(
                Transcript.audio_id == task.audio_id,
                Transcript.media_version == audio.media_version,
                col(Transcript.is_current).is_(True),
                Transcript.status == "done",
            )
        ).first() is not None
    else:
        has_output = audio.analysis_task_id is not None
    _set_audio_task_status_no_commit(
        session, task.audio_id, task.task_type, "done" if has_output else "none"
    )


def _matches_recording(inputs: dict, audio: AudioItem) -> bool:
    return (
        inputs.get("media_version", audio.media_version) == audio.media_version
        and inputs.get("public_id", audio.public_id) == audio.public_id
    )


def reconcile_restored_tasks(session: Session, timestamp: str) -> None:
    """Reconcile only active indicators, before retiring the snapshot's tasks."""
    rows = (
        sql_select(AudioItem, col(AITask.task_type), col(AITask.input_payload),
                   col(Transcript.id), col(Transcript.generated_at), col(Transcript.status))
        .join(AITask, col(AITask.audio_id) == col(AudioItem.id))
        .outerjoin(Transcript, (col(Transcript.audio_id) == col(AudioItem.id))
                   & (col(Transcript.media_version) == col(AudioItem.media_version))
                   & col(Transcript.is_current).is_(True))
        .where(col(AITask.status).in_(ACTIVE_TASK_STATUSES))
    )
    updates = []
    for audio, kind, payload, rid, generated, status in session.execute(rows.execution_options(yield_per=500)):
        inputs = parse_task_payload(payload)
        valid = _matches_recording(inputs, audio)
        if kind == "transcribe":
            column = "transcript_status"
            has_result = status == "done"
        elif kind == "analyze":
            column = "ai_status"
            has_result = audio.analysis_task_id is not None
            if "source" in inputs:
                valid = valid and inputs["source"] == analysis.source(audio, (rid, generated) if rid else None)
        else:
            continue
        if valid or getattr(audio, column) in ACTIVE_TASK_STATUSES:
            value = "canceled" if valid else "done" if has_result else "none"
            updates.append({"id": audio.id, column: value, "updated_at": timestamp})
    if updates:
        session.execute(update(AudioItem), updates)


def publish_task_status(session: Session, task: AITask) -> None:
    """Keep the task audit even when its failure no longer describes the recording."""
    audio = session.get(AudioItem, task.audio_id, populate_existing=True)
    if audio is None:
        return
    inputs = parse_task_payload(task.input_payload)
    if not _matches_recording(inputs, audio):
        _release_stale_status(session, audio, task)
        return
    if task.status == "failed" and task.error_code == "audio.file_missing":
        available = probe_file(Path(audio.file_path))
        if available is not None:
            set_audio_availability(session, audio, available)
        if available:
            # The file was restored or relinked before the worker published its error.
            _release_stale_status(session, audio, task)
            return
    _set_audio_task_status_no_commit(session, task.audio_id, task.task_type, task.status)


def complete_task(session: Session, task_id: int, output: dict) -> None:
    """Publish task output in the same transaction as its business result."""
    if not transition(
        session, AITask, task_id, ("running",), status="done",
        output_payload=json.dumps(output, ensure_ascii=False), finished_at=now_iso(),
    ):
        # A cancellation won the race. The caller rolls back the entire result.
        raise TaskCanceled()
    task = session.get(AITask, task_id, populate_existing=True)
    if task is None:
        raise TaskCanceled()
    _set_audio_task_status_no_commit(session, task.audio_id, task.task_type, "done")


def stage_retry(session: Session, task: AITask, input_payload: str | None) -> None:
    """Retry only the observed failed attempt, even with a stale session identity map."""
    changed = session.execute(
        update(AITask)
        .where(
            col(AITask.id) == task.id,
            col(AITask.status).in_(["failed", "canceled"]),
            col(AITask.retry_count) == task.retry_count,
        )
        .values(
            status="pending",
            input_payload=input_payload,
            retry_count=task.retry_count + 1,
            error_message=None,
            error_code=None,
            error_params=None,
            output_payload=None,
            started_at=None,
            finished_at=None,
            updated_at=now_iso(),
        )
        .execution_options(synchronize_session=False)
    )
    if cast(CursorResult, changed).rowcount != 1:
        raise ActiveTaskConflict()
    assert task.id is not None
    session.add(
        TaskAttempt(
            task_id=task.id,
            attempt=task.retry_count,
            **task.model_dump(
                include={
                    "status",
                    "input_payload",
                    "output_payload",
                    "error_code",
                    "error_message",
                    "started_at",
                    "finished_at",
                }
            ),
        )
    )
    _set_audio_task_status_no_commit(session, task.audio_id, task.task_type, "pending")


def request_task_cancel(session: Session, task_id: int) -> AITask | None:
    """Never overwrite a concurrently committed completion with a stale cancel."""
    task, changed = request_cancel(session, AITask, task_id)
    if task and changed:
        publish_task_status(session, task)
    return task


def _task_has_completed_output(session: Session, task: AITask) -> bool:
    # A previous successful run may still have a current transcript/description.
    # Only an output recorded by this attempt is evidence of completion.
    payload = parse_task_payload(task.output_payload)
    if task.task_type == "transcribe":
        revision_id = payload.get("revision_id")
        if type(revision_id) is not int:
            return False
        revision = session.get(Transcript, revision_id)
        return bool(
            revision and revision.audio_id == task.audio_id
            and revision.is_current and revision.status == "done"
        )
    return task.task_type == "analyze" and bool(payload.get("description"))


def recover_interrupted_tasks() -> int:
    """
    恢复 backend 非正常退出前遗留的任务状态。

    in-process worker 无法跨进程恢复正在执行的模型调用：
    - 如果业务结果已经完整落库，恢复为 done
    - running：视为被 backend 重启中断，标记 failed，可在 UI 中 retry
    - cancel_requested：标记 canceled
    """
    recovered = 0

    with Session(db.engine) as session:
        tasks = session.exec(
            select(AITask).where(col(AITask.status).in_(list(INTERRUPTED_TASK_STATUSES)))
        ).all()

        for task in tasks:
            if task.id is None:
                continue

            if _task_has_completed_output(session, task):
                final_status = "done"
                error_message = None
                task.error_code = None
                task.error_params = None
            elif task.status == "cancel_requested":
                final_status = "canceled"
                error_message = task.error_message
            else:
                final_status = "failed"
                error_message = task.error_message or "Task interrupted by backend restart"
                task.error_code = task.error_code or "task.interrupted"
                task.error_params = task.error_params or "{}"

            task.status = final_status
            task.error_message = error_message
            task.finished_at = task.finished_at or now_iso()
            task.updated_at = now_iso()
            session.add(task)

            publish_task_status(session, task)

            if final_status == "done":
                stage_index_refresh(session, task.audio_id)

            recovered += 1

        if recovered:
            session.commit()
            logger.warning("Recovered interrupted AI/ASR tasks count=%s", recovered)

    return recovered


def finalize_canceled_task(session: Session, task_id: int):
    if not transition(session, AITask, task_id, ("cancel_requested", "running")):
        return
    task = session.get(AITask, task_id, populate_existing=True)
    if not task:
        return
    task.status = "canceled"
    task.finished_at = task.finished_at or now_iso()
    task.updated_at = now_iso()
    session.add(task)
    publish_task_status(session, task)
    session.commit()


def claim_next_pending_task(session: Session) -> AITask | None:
    return claim_next_pending(session, AITask)
