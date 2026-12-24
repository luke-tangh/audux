"""Persistence lifecycle for library-health background tasks."""

import json

from sqlalchemy import case
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..db import reserve_writer
from ..models import LibraryHealthTask, now_iso
from ..task_runtime import request_cancel, transition
from .errors import ServiceError
from .task_state import parse_task_json


ACTIVE_HEALTH_STATUSES = {"pending", "running", "cancel_requested"}


def serialize_health_task(task: LibraryHealthTask) -> dict:
    return {
        **task.model_dump(exclude={"input_json", "result_json"}),
        "input": parse_task_json(task.input_json, {}),
        "result": parse_task_json(task.result_json, None),
    }


def list_health_tasks(session: Session, limit: int = 20, detail: str = "full") -> list[dict]:
    # Running jobs do not consume the history budget. Both polling and the
    # panel must observe a job leaving the active set even for long checks.
    active = LibraryHealthTask.status.in_(ACTIVE_HEALTH_STATUSES)
    order = (LibraryHealthTask.created_at.desc(), LibraryHealthTask.id.desc())
    history = select(LibraryHealthTask.id).where(~active).order_by(*order).limit(limit)
    visible = active | LibraryHealthTask.id.in_(history) if limit else active
    if detail != "full":
        # Progress polling never fetches historical JSON, which may include
        # many thousands of missing IDs or duplicate group members.
        columns = [column for column in LibraryHealthTask.__table__.columns
                   if column.name not in {"input_json", "result_json"}]
        if detail == "panel":
            columns.append(case(
                (LibraryHealthTask.task_type == "duplicate_hash", LibraryHealthTask.result_json),
                else_=None,
            ).label("result_json"))
        stmt = select(*columns).where(visible).order_by(active.desc(), *order)
        result = []
        for row in session.execute(stmt).mappings():
            data = dict(row)
            payload = parse_task_json(data.pop("result_json", None), None)
            result.append({**data, "input": {}, "result": payload})
        return result
    rows = session.exec(
        select(LibraryHealthTask).where(visible).order_by(active.desc(), *order)
    ).all()
    return [serialize_health_task(row) for row in rows]


def _active_task(session: Session, task_type: str) -> LibraryHealthTask | None:
    return session.exec(
        select(LibraryHealthTask)
        .where(LibraryHealthTask.task_type == task_type)
        .where(LibraryHealthTask.status.in_(list(ACTIVE_HEALTH_STATUSES)))
        .order_by(LibraryHealthTask.created_at)
    ).first()


def create_health_task(
    session: Session,
    task_type: str = "health_check",
    audio_ids: list[int] | None = None,
) -> LibraryHealthTask:
    if task_type not in {"health_check", "duplicate_hash"}:
        raise ServiceError(400, "Unsupported library health task type", "health.task_type")
    active = _active_task(session, task_type)
    if active:
        raise ServiceError(
            409,
            "Library health task is already active",
            "health.task_active",
            {"task_id": active.id, "task_type": task_type},
        )
    unique_audio_ids = list(dict.fromkeys(audio_ids or []))
    if task_type == "duplicate_hash" and len(unique_audio_ids) < 2:
        raise ServiceError(400, "At least two audio items are required", "health.hash_minimum")
    task = LibraryHealthTask(
        task_type=task_type,
        input_json=json.dumps({"audio_ids": unique_audio_ids}, separators=(",", ":")),
        total_items=len(unique_audio_ids),
    )
    session.add(task)
    try:
        session.commit()
        session.refresh(task)
    except IntegrityError as error:
        session.rollback()
        raise ServiceError(
            409,
            "Library health task is already active",
            "health.task_active",
        ) from error
    return task


def cancel_health_task(session: Session, task_id: int) -> dict:
    task, _ = request_cancel(session, LibraryHealthTask, task_id)
    if not task:
        raise ServiceError(404, "Library health task not found", "health.task_not_found")
    if task.status not in {"canceled", "cancel_requested"}:
        raise ServiceError(400, "Library health task cannot be canceled", "health.cannot_cancel")
    session.commit()
    session.refresh(task)
    return serialize_health_task(task)


def retry_health_task(session: Session, task_id: int) -> LibraryHealthTask:
    source = session.get(LibraryHealthTask, task_id)
    if not source:
        raise ServiceError(404, "Library health task not found", "health.task_not_found")
    if source.status not in {"failed", "canceled"}:
        raise ServiceError(400, "Only failed or canceled health tasks can be retried", "health.cannot_retry")
    payload = parse_task_json(source.input_json, {})
    return create_health_task(
        session,
        task_type=source.task_type,
        audio_ids=payload.get("audio_ids") or [],
    )


def recover_failed_claim(session: Session, task_id: int, started_at: str) -> None:
    """A lost commit acknowledgement can leave this attempt running."""
    reserve_writer(session)
    row = session.exec(
        select(LibraryHealthTask.status, LibraryHealthTask.started_at)
        .where(LibraryHealthTask.id == task_id)
    ).first()
    if row and (row.status == "pending" or row.started_at == started_at):
        if row.status == "cancel_requested":
            transition(session, LibraryHealthTask, task_id, ("cancel_requested",),
                       status="canceled", finished_at=now_iso())
        else:
            transition(session, LibraryHealthTask, task_id, ("pending", "running"),
                       status="failed", finished_at=now_iso(), error_code="health.check_failed",
                       error_message="Could not start the health task")
    session.commit()


def recover_interrupted_health_tasks(engine) -> int:
    recovered = 0
    with Session(engine) as session:
        rows = session.exec(
            select(LibraryHealthTask).where(
                LibraryHealthTask.status.in_(["pending", "running", "cancel_requested"])
            )
        ).all()
        timestamp = now_iso()
        for task in rows:
            task.status = "canceled" if task.status == "cancel_requested" else "failed"
            task.error_code = "health.interrupted"
            task.error_message = "Library health task was interrupted by backend restart"
            task.finished_at = timestamp
            task.updated_at = timestamp
            session.add(task)
            recovered += 1
        if rows:
            session.commit()
    return recovered


def task_cancel_requested(session: Session, task_id: int) -> bool:
    bind = session.get_bind()
    engine = getattr(bind, "engine", bind)
    with Session(engine) as cancellation_session:
        status = cancellation_session.exec(
            select(LibraryHealthTask.status).where(LibraryHealthTask.id == task_id)
        ).first()
    return status in {"cancel_requested", "canceled"}


def update_task_progress(
    session: Session,
    task: LibraryHealthTask,
    *,
    processed: int,
    total: int | None = None,
) -> None:
    changes = {"processed_items": processed}
    if total is not None:
        changes["total_items"] = total
    transition(session, LibraryHealthTask, task.id, ("running",), **changes)
    session.commit()


def finish_task(
    session: Session,
    task: LibraryHealthTask,
    status: str,
    *,
    result: dict | None = None,
    error: Exception | None = None,
) -> None:
    timestamp = now_iso()
    if not transition(
        session, LibraryHealthTask, task.id, ("running",),
        status=status, finished_at=timestamp,
        result_json=json.dumps(result, ensure_ascii=False, separators=(",", ":")) if result is not None else None,
        error_message=str(error) if error else None,
        error_code="health.check_failed" if error else None,
    ):
        transition(session, LibraryHealthTask, task.id, ("cancel_requested",),
                   status="canceled", finished_at=timestamp)
    session.commit()
