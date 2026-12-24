from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlmodel import Session

from ..db import get_session
from ..response_schemas import (
    DeletionPreview,
    CountResponse,
    OkResponse,
    PaginatedAudioItemsResponse,
    PlaylistDeleteResponse,
    PlaylistDetailResponse,
    PlaylistItemResponse,
    PlaylistResponse,
)
from ..schemas import (
    DeleteRequest,
    AudioSortMode,
    PlaylistCreate,
    PlaylistItemAdd,
    PlaylistItemMove,
    PlaylistItemsReorder,
    PlaylistUpdate,
    SmartPlaylistCreate,
)
from ..services import deletion_preview, playlist_service


router = APIRouter()


@router.post("/playlists", response_model=PlaylistResponse)
def create_playlist(
    payload: PlaylistCreate,
    session: Session = Depends(get_session),
):
    return playlist_service.create_playlist(session, payload.name, payload.description)


@router.get("/playlists", response_model=list[PlaylistResponse])
def list_playlists(session: Session = Depends(get_session)):
    return playlist_service.list_playlists(session)


@router.post("/playlists/smart", response_model=PlaylistResponse)
def create_smart_playlist(
    payload: SmartPlaylistCreate,
    session: Session = Depends(get_session),
):
    return playlist_service.create_smart_playlist(
        session,
        payload.saved_view_id,
        payload.name,
        payload.description,
    )


@router.patch("/playlists/{playlist_id}", response_model=PlaylistResponse)
def update_playlist(
    playlist_id: int,
    payload: PlaylistUpdate,
    session: Session = Depends(get_session),
):
    return playlist_service.update_playlist(
        session,
        playlist_id,
        payload.name,
    )


@router.get("/playlists/{playlist_id}/deletion-preview", response_model=DeletionPreview)
def preview_playlist_deletion(playlist_id: int, session: Session = Depends(get_session)):
    return deletion_preview.playlist(session, playlist_id)


@router.delete("/playlists/{playlist_id}", response_model=PlaylistDeleteResponse)
def delete_playlist(
    playlist_id: int,
    payload: DeleteRequest,
    session: Session = Depends(get_session),
):
    return playlist_service.delete_playlist(session, playlist_id, payload.expected_revision)


@router.get("/playlists/{playlist_id}", response_model=PlaylistDetailResponse)
def get_playlist(
    playlist_id: int,
    include_disabled_roots: bool = False,
    session: Session = Depends(get_session),
):
    return playlist_service.get_playlist(
        session,
        playlist_id,
        include_disabled_roots,
    )


@router.get(
    "/playlists/{playlist_id}/items",
    response_model=PaginatedAudioItemsResponse,
)
def list_playlist_audio_items(
    playlist_id: int,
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
    return playlist_service.list_playlist_audio_items(
        session=session,
        playlist_id=playlist_id,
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


@router.post(
    "/playlists/{playlist_id}/items",
    response_model=PlaylistItemResponse,
)
def add_audio_to_playlist(
    playlist_id: int,
    payload: PlaylistItemAdd,
    session: Session = Depends(get_session),
):
    return playlist_service.add_audio_to_playlist(
        session,
        playlist_id,
        payload.audio_id,
        payload.media_version,
    )


@router.patch(
    "/playlists/{playlist_id}/items/reorder",
    response_model=CountResponse,
)
def reorder_playlist_items(
    playlist_id: int,
    payload: PlaylistItemsReorder,
    session: Session = Depends(get_session),
):
    return playlist_service.reorder_playlist_items(
        session,
        playlist_id,
        payload.item_ids,
    )


@router.patch("/playlists/{playlist_id}/items/{item_id}/position", response_model=OkResponse)
def move_playlist_item(
    playlist_id: int, item_id: int, payload: PlaylistItemMove,
    session: Session = Depends(get_session),
):
    return playlist_service.move_playlist_item(session, playlist_id, item_id, payload)


@router.delete(
    "/playlists/{playlist_id}/items/{item_id}",
    response_model=OkResponse,
)
def remove_playlist_item(
    playlist_id: int,
    item_id: int,
    session: Session = Depends(get_session),
):
    return playlist_service.remove_playlist_item(
        session,
        playlist_id,
        item_id,
    )


@router.get("/playlists/{playlist_id}/export", response_class=Response)
def export_playlist(
    playlist_id: int,
    format: str = "json",
    include_disabled_roots: bool = False,
    session: Session = Depends(get_session),
):
    return playlist_service.export_playlist_response(
        session,
        playlist_id,
        format,
        include_disabled_roots,
    )
