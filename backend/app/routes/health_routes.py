from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from ..db import get_session
from ..response_schemas import (
    LibraryHealthSummaryResponse,
    LibraryHealthTaskResponse,
    SafeRelinkCandidatesResponse,
    SafeRelinkCommitResponse,
    SafeRelinkPreviewResponse,
)
from ..schemas import (
    DuplicateHashConfirmRequest,
    SafeRelinkCommitRequest,
    SafeRelinkPreviewRequest,
)
from ..services import health_service, health_task_service, relink_service


router = APIRouter()


@router.get("/library-health", response_model=LibraryHealthSummaryResponse)
def get_library_health(
    after_id: int = Query(default=0, ge=0, le=2**53 - 1),
    duplicate_offset: int = Query(default=0, ge=0, le=2**53 - 1),
    missing_snapshot: str | None = Query(default=None, max_length=32),
    session: Session = Depends(get_session),
):
    return health_service.get_library_health_summary(
        session, after_id=after_id, duplicate_offset=duplicate_offset, missing_snapshot=missing_snapshot,
    )


@router.get("/library-health/tasks", response_model=list[LibraryHealthTaskResponse])
def list_library_health_tasks(
    limit: int = Query(default=20, ge=1, le=100),
    detail: Literal["full", "panel", "status"] = "full",
    session: Session = Depends(get_session),
):
    return health_task_service.list_health_tasks(session, limit=limit, detail=detail)


@router.post("/library-health/checks", response_model=LibraryHealthTaskResponse)
def create_library_health_check(
    session: Session = Depends(get_session),
):
    task = health_task_service.create_health_task(session)
    return health_service.schedule_health_task(session, task)


@router.post(
    "/library-health/duplicates/confirm",
    response_model=LibraryHealthTaskResponse,
)
def confirm_duplicate_hashes(
    payload: DuplicateHashConfirmRequest,
    session: Session = Depends(get_session),
):
    task = health_task_service.create_health_task(
        session,
        "duplicate_hash",
        payload.audio_ids,
    )
    return health_service.schedule_health_task(session, task)


@router.post(
    "/library-health/tasks/{task_id}/cancel",
    response_model=LibraryHealthTaskResponse,
)
def cancel_library_health_task(
    task_id: int,
    session: Session = Depends(get_session),
):
    return health_task_service.cancel_health_task(session, task_id)


@router.post(
    "/library-health/tasks/{task_id}/retry",
    response_model=LibraryHealthTaskResponse,
)
def retry_library_health_task(
    task_id: int,
    session: Session = Depends(get_session),
):
    task = health_task_service.retry_health_task(session, task_id)
    return health_service.schedule_health_task(session, task)


@router.get(
    "/library-health/audio/{audio_id}/relink-candidates",
    response_model=SafeRelinkCandidatesResponse,
)
def find_relink_candidates(
    audio_id: int,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    return relink_service.find_relink_candidates(
        session,
        audio_id,
        limit, offset,
    )


@router.post(
    "/library-health/audio/{audio_id}/relink-preview",
    response_model=SafeRelinkPreviewResponse,
)
def preview_safe_relink(
    audio_id: int,
    payload: SafeRelinkPreviewRequest,
    session: Session = Depends(get_session),
):
    return relink_service.preview_safe_relink(
        session,
        audio_id,
        payload.candidate_path,
    )


@router.post(
    "/library-health/audio/{audio_id}/relink",
    response_model=SafeRelinkCommitResponse,
)
def commit_safe_relink(
    audio_id: int,
    payload: SafeRelinkCommitRequest,
    session: Session = Depends(get_session),
):
    return relink_service.commit_safe_relink(
        session,
        audio_id,
        payload.candidate_path,
        expected_audio_updated_at=payload.expected_audio_updated_at,
        expected_candidate_revision=payload.expected_candidate_revision,
        expected_file_size=payload.expected_file_size,
        expected_mtime_ns=payload.expected_mtime_ns,
    )
