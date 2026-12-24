from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import Response
from sqlmodel import Session

from ..modules.jobs import batches
from ..db import get_session
from ..schemas import (
    AudioDeleteRequest,
    AudioPatch,
    SuggestionAcceptance,
    MediaVersion,
    AudioSortMode,
    BatchAudioRequest,
    BatchPreviewRequest,
    BatchOrganizationRequest,
    PlaybackEventCreate,
    PlaybackEventUpdate,
    PlaybackPositionUpdate,
    PlaybackQueueResolveRequest,
    RelocateAudioRequest,
)
from ..response_schemas import (
    AudioDeletionPreview,
    AISuggestionsResponse,
    AudioDetailResponse,
    AudioItemResponse,
    AudioTaskStatusResponse,
    BatchOrganizationResponse,
    BatchTaskResponse,
    BatchPreviewResponse,
    OkResponse,
    PaginatedAudioItemsResponse,
    PlaybackEventResponse,
    PlaybackQueueResponse,
)
from ..services import (
    deletion_preview,
    audio_media_service,
    audio_deletion_service,
    audio_service,
    audio_task_service,
    organization_service,
    playback_service,
)


router = APIRouter()


@router.get("/audio-items", response_model=PaginatedAudioItemsResponse)
def list_audio_items(
    q: Optional[str] = None,
    tag: Optional[str] = None,
    tag_ids: Optional[list[int]] = Query(default=None),
    excluded_tag_ids: Optional[list[int]] = Query(default=None),
    tag_mode: Literal["and", "or"] = "and",
    library_root_id: Optional[int] = None,
    has_transcript: Optional[bool] = None,
    transcript_status: Optional[str] = None,
    ai_status: Optional[str] = None,
    favorite: Optional[bool] = None,
    missing: Optional[bool] = None,
    missing_description: Optional[bool] = None,
    include_disabled_roots: bool = False,
    sort: AudioSortMode = "default",
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    return audio_service.list_audio_items(
        session=session,
        q=q,
        tag=tag,
        tag_ids=tag_ids,
        excluded_tag_ids=excluded_tag_ids,
        tag_mode=tag_mode,
        library_root_id=library_root_id,
        has_transcript=has_transcript,
        transcript_status=transcript_status,
        ai_status=ai_status,
        favorite=favorite,
        missing=missing,
        missing_description=missing_description,
        include_disabled_roots=include_disabled_roots,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@router.post("/task-batches/preview", response_model=BatchPreviewResponse)
def preview_batch(payload: BatchPreviewRequest, session: Session = Depends(get_session)):
    return audio_task_service.preview_batch(session, payload)


@router.post("/task-batches/{batch_id}/submit", response_model=BatchTaskResponse)
def submit_batch(batch_id: str, session: Session = Depends(get_session)):
    return batches.submit(session, batch_id)


@router.post("/audio-items/batch/task-status", response_model=list[AudioTaskStatusResponse])
def batch_task_status(payload: BatchAudioRequest, session: Session = Depends(get_session)):
    return audio_task_service.task_statuses(session, payload.audio_ids)


@router.post("/audio-items/batch/organize", response_model=BatchOrganizationResponse)
def batch_organize_audio(
    payload: BatchOrganizationRequest,
    session: Session = Depends(get_session),
):
    return organization_service.batch_organize_audio(
        session,
        payload.model_dump(),
    )


@router.post("/audio-items/playback-queue/resolve", response_model=PlaybackQueueResponse)
def resolve_playback_queue(
    payload: PlaybackQueueResolveRequest,
    session: Session = Depends(get_session),
):
    return audio_service.resolve_playback_queue(
        session,
        payload.audio_ids,
    )


@router.get("/audio-items/{audio_id}", response_model=AudioDetailResponse)
def get_audio_item(audio_id: int, session: Session = Depends(get_session)):
    return audio_service.get_audio_item(session, audio_id)


@router.patch("/audio-items/{audio_id}", response_model=AudioItemResponse)
def update_audio_item(
    audio_id: int,
    payload: AudioPatch,
    session: Session = Depends(get_session),
):
    return audio_service.update_audio_item(
        session,
        audio_id,
        payload.changes.model_dump(exclude_unset=True),
        media_version=payload.media_version,
        expected=payload.expected.model_dump(exclude_unset=True),
    )


@router.get("/audio-items/{audio_id}/deletion-preview", response_model=AudioDeletionPreview)
def preview_audio_deletion(audio_id: int, session: Session = Depends(get_session)):
    return deletion_preview.audio(session, audio_id)


@router.delete("/audio-items/{audio_id}", response_model=OkResponse)
def delete_audio_item(
    audio_id: int,
    payload: AudioDeleteRequest,
    session: Session = Depends(get_session),
):
    return audio_deletion_service.delete_audio_item(session, audio_id, payload.media_version, payload.expected_revision)


@router.post("/audio-items/{audio_id}/relocate", response_model=AudioItemResponse)
def relocate_audio_item(
    audio_id: int,
    payload: RelocateAudioRequest,
    session: Session = Depends(get_session),
):
    return audio_service.relocate_audio_item(session, audio_id, payload.file_path,
                                             media_version=payload.media_version, expected_file_path=payload.expected_file_path)


@router.post("/audio-items/{audio_id}/playback-position", response_model=OkResponse)
def update_playback_position(
    audio_id: int,
    payload: PlaybackPositionUpdate,
    session: Session = Depends(get_session),
):
    return playback_service.update_playback_position(
        session,
        audio_id,
        payload.last_position_seconds,
        payload.media_version,
    )


@router.post("/audio-items/{audio_id}/play-count", response_model=OkResponse)
def increment_play_count(audio_id: int, payload: MediaVersion, session: Session = Depends(get_session)):
    return playback_service.increment_play_count(session, audio_id, payload.media_version)


@router.post("/audio-items/{audio_id}/playback-events", response_model=PlaybackEventResponse)
def start_playback_event(
    audio_id: int,
    payload: PlaybackEventCreate,
    session: Session = Depends(get_session),
):
    return playback_service.start_playback_event(
        session,
        audio_id,
        payload.start_position_seconds,
        payload.media_version,
    )


@router.patch("/playback-events/{event_id}", response_model=PlaybackEventResponse)
def update_playback_event(
    event_id: int,
    payload: PlaybackEventUpdate,
    session: Session = Depends(get_session),
):
    return playback_service.update_playback_event(
        session,
        event_id,
        **payload.model_dump(),
    )


@router.head("/audio-items/{audio_id}/file", response_class=Response)
@router.get("/audio-items/{audio_id}/file", response_class=Response)
def get_audio_file(audio_id: int, media_version: str, session: Session = Depends(get_session)):
    return audio_media_service.get_audio_file_response(session, audio_id, media_version)


@router.get("/audio-items/{audio_id}/cover", response_class=Response)
def get_audio_cover(audio_id: int, session: Session = Depends(get_session)):
    return audio_media_service.get_audio_cover_response(session, audio_id)


@router.post("/audio-items/{audio_id}/cover", response_model=AudioItemResponse)
async def upload_audio_cover(
    audio_id: int,
    media_version: str,
    expected_cover_revision: str,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
):
    data = await file.read(audio_media_service.MAX_COVER_BYTES + 1)
    return audio_media_service.upload_audio_cover_data(
        session=session,
        audio_id=audio_id,
        media_version=media_version,
        expected_cover_revision=expected_cover_revision,
        original_name=file.filename or "",
        content_type=file.content_type or "",
        data=data,
    )


@router.delete("/audio-items/{audio_id}/cover", response_model=AudioItemResponse)
def delete_audio_cover(
    audio_id: int, media_version: str, expected_cover_revision: str, session: Session = Depends(get_session)
):
    return audio_media_service.delete_audio_cover(
        session, audio_id, media_version=media_version, expected_cover_revision=expected_cover_revision
    )


@router.post("/audio-items/{audio_id}/ai-suggestions/accept", response_model=AudioItemResponse)
def accept_suggestion(audio_id: int, payload: SuggestionAcceptance, session: Session = Depends(get_session)):
    return audio_service.accept_suggestion(session, audio_id, payload)


@router.get("/audio-items/{audio_id}/ai-suggestions", response_model=AISuggestionsResponse)
def get_audio_ai_suggestions(audio_id: int, session: Session = Depends(get_session)):
    return audio_service.get_audio_ai_suggestions(session, audio_id)
