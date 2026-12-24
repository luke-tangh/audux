from sqlalchemy import case, func, union_all
from sqlmodel import Session, select

from ..models import (
    audio_title,
    AgentRun,
    AITask,
    AudioItem,
    LibraryHealthTask,
    LibraryRoot,
    OrganizationRun,
    ScanTask,
)
from ..modules.organization.review import can_retry, run_attempt
from .task_state import BUSY_AUDIO_TASK_STATUSES

ACTIVE_STATUSES = BUSY_AUDIO_TASK_STATUSES | {"awaiting_review"}
FAILED_STATUSES = {"failed", "canceled", "interrupted"}


def _progress(current: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(min(1.0, max(0.0, current / total)), 4)


def list_activities(session: Session, limit: int = 40) -> dict:
    models = (AITask, ScanTask, LibraryHealthTask, OrganizationRun, AgentRun)
    statuses = union_all(*(select(model.status) for model in models)).subquery()
    counts = dict(session.execute(select(statuses.c.status, func.count()).group_by(statuses.c.status)).all())

    def recent(model):
        priority = case((model.status.in_(ACTIVE_STATUSES), 0), else_=1)
        return session.exec(
            select(model).order_by(priority, model.updated_at.desc(), model.id.desc()).limit(limit)
        ).all()

    ai_tasks, scan_tasks, health_tasks, organization_runs, agents = map(recent, models)
    audio_ids = {task.audio_id for task in ai_tasks}
    root_ids = {task.root_id for task in scan_tasks}
    audio_by_id = {
        row.id: row
        for row in session.exec(select(AudioItem).where(AudioItem.id.in_(audio_ids))).all()
    } if audio_ids else {}
    root_by_id = {
        row.id: row
        for row in session.exec(select(LibraryRoot).where(LibraryRoot.id.in_(root_ids))).all()
    } if root_ids else {}

    items: list[dict] = []
    for task in ai_tasks:
        audio = audio_by_id.get(task.audio_id)
        title = (
            audio_title(audio)
            if audio
            else f"Audio #{task.audio_id}"
        )
        items.append({
            "id": f"ai:{task.id}",
            "source": "ai",
            "retry_count": task.retry_count,
            "source_id": task.id,
            "kind": task.task_type,
            "status": task.status,
            "title": title,
            "detail": None,
            "current": None,
            "total": None,
            "progress": None,
            "error_message": task.error_message,
            "error_code": task.error_code,
            "error_params": task.error_params,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "can_cancel": task.status in {"pending", "running"},
            "can_retry": task.status in {"failed", "canceled", "interrupted"},
        })

    for task in scan_tasks:
        root = root_by_id.get(task.root_id)
        items.append({
            "id": f"scan:{task.id}",
            "source": "scan",
            "source_id": task.id,
            "target_id": task.root_id,
            "kind": "scan",
            "status": task.status,
            "title": root.path if root else f"Library #{task.root_id}",
            "detail": {
                "imported": task.imported,
                "updated": task.updated,
                "missing": task.missing,
            },
            "current": task.processed_files,
            "total": task.total_files,
            "progress": _progress(task.processed_files, task.total_files),
            "error_message": task.error_message,
            "error_code": task.error_code,
            "error_params": task.error_params,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "can_cancel": task.status in {"pending", "running"},
            "can_retry": task.status in {"failed", "canceled", "interrupted"},
        })

    for task in health_tasks:
        items.append({
            "id": f"health:{task.id}",
            "source": "health",
            "source_id": task.id,
            "kind": task.task_type,
            "status": task.status,
            "title": "Library health check",
            "detail": None,
            "current": task.processed_items,
            "total": task.total_items,
            "progress": _progress(task.processed_items, task.total_items),
            "error_message": task.error_message,
            "error_code": task.error_code,
            "error_params": None,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "can_cancel": task.status in {"pending", "running"},
            "can_retry": task.status in {"failed", "canceled", "interrupted"},
        })

    for run in organization_runs:
        items.append({
            "id": f"organization:{run.id}",
            "source": "organization",
            "source_id": run.id,
            "kind": "organization_run",
            "attempt": run_attempt(run),
            "status": run.status,
            "title": f"Organization run #{run.id}",
            "detail": {
                "stage": run.current_stage,
                "failed": run.failed_count,
                "pending_review": run.pending_review_count,
                "remote_characters": run.remote_characters,
            },
            "current": run.processed_count,
            "total": run.target_count,
            "progress": _progress(run.processed_count, run.target_count),
            "error_message": run.error_message,
            "error_code": run.error_code,
            "error_params": None,
            "created_at": run.created_at,
            "updated_at": run.updated_at,
            "can_cancel": run.status in {"pending", "running", "awaiting_review"},
            "can_retry": can_retry(run),
        })

    for run in agents:
        items.append(
            {
                "id": f"agent:{run.id}",
                "source": "agent",
                "source_id": run.id,
                "kind": "agent_run",
                "status": run.status,
                "title": f"Agent #{run.id}",
                "created_at": run.created_at,
                "updated_at": run.updated_at,
                "error_code": run.error_code,
                "error_message": run.error_message,
                "can_cancel": run.status in {"pending", "running"},
                "can_retry": False,
            }
        )

    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    items.sort(key=lambda item: item["status"] not in ACTIVE_STATUSES)
    active_count = sum(counts.get(status, 0) for status in ACTIVE_STATUSES)
    failed_count = sum(counts.get(status, 0) for status in FAILED_STATUSES)
    return {
        "items": items[:limit],
        "active_count": active_count,
        "failed_count": failed_count,
    }
