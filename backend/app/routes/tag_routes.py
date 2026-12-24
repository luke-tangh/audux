from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..response_schemas import (
    OkResponse,
    DeletionPreview,
    TagDeleteResponse,
    TagMergeResponse,
    TagResponse,
)
from ..schemas import DeleteRequest, TagMergeRequest, TagUpdate, TagsAddRequest
from ..services import deletion_preview, tag_service


router = APIRouter()


@router.get("/tags", response_model=list[TagResponse])
def list_tags(session: Session = Depends(get_session)):
    return tag_service.list_tags(session)


@router.patch("/tags/{tag_id}", response_model=TagResponse)
def update_tag(
    tag_id: int,
    payload: TagUpdate,
    session: Session = Depends(get_session),
):
    return tag_service.update_tag(session, tag_id, payload.name)


@router.get("/tags/{tag_id}/deletion-preview", response_model=DeletionPreview)
def preview_delete_tag(tag_id: int, session: Session = Depends(get_session)):
    return deletion_preview.tag(session, tag_id)


@router.delete("/tags/{tag_id}", response_model=TagDeleteResponse)
def delete_tag(
    tag_id: int,
    payload: DeleteRequest,
    force: bool = False,
    session: Session = Depends(get_session),
):
    return tag_service.delete_tag(session, tag_id, force, expected_revision=payload.expected_revision)


@router.post("/tags/{tag_id}/merge", response_model=TagMergeResponse)
def merge_tag(
    tag_id: int,
    payload: TagMergeRequest,
    session: Session = Depends(get_session),
):
    return tag_service.merge_tag(
        session,
        tag_id,
        payload.target_tag_id,
        expected_source_name=payload.expected_source_name,
        expected_target_name=payload.expected_target_name,
    )


@router.post("/audio-items/{audio_id}/tags", response_model=list[TagResponse])
def add_tags_to_audio(
    audio_id: int,
    payload: TagsAddRequest,
    session: Session = Depends(get_session),
):
    return tag_service.add_tags_to_audio(
        session,
        audio_id,
        payload.tags,
        payload.source,
        media_version=payload.media_version,
    )


@router.delete(
    "/audio-items/{audio_id}/tags/{tag_id}",
    response_model=OkResponse,
)
def remove_audio_tag(
    audio_id: int,
    media_version: str,
    tag_id: int,
    session: Session = Depends(get_session),
):
    return tag_service.remove_audio_tag(session, audio_id, tag_id, media_version=media_version)
