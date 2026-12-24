from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..db import get_session
from ..response_schemas import OkResponse, SavedViewResponse
from ..schemas import (
    SavedViewDelete,
    SavedViewCopy,
    SavedViewCreate,
    SavedViewMove,
    SavedViewUpdate,
)
from ..services import saved_view_service


router = APIRouter(prefix="/saved-views")


@router.get("", response_model=list[SavedViewResponse])
def list_saved_views(session: Session = Depends(get_session)):
    return saved_view_service.list_saved_views(session)


@router.post("", response_model=SavedViewResponse)
def create_saved_view(
    payload: SavedViewCreate,
    session: Session = Depends(get_session),
):
    return saved_view_service.create_saved_view(
        session,
        payload.name,
        payload.query,
    )


@router.patch("/{view_id}/position", response_model=OkResponse)
def move_saved_view(
    view_id: int,
    payload: SavedViewMove,
    session: Session = Depends(get_session),
):
    return saved_view_service.move_saved_view(session, view_id, payload)


@router.patch("/{view_id}", response_model=SavedViewResponse)
def update_saved_view(
    view_id: int,
    payload: SavedViewUpdate,
    session: Session = Depends(get_session),
):
    return saved_view_service.update_saved_view(
        session,
        view_id,
        name=payload.name,
        query=payload.query,
        expected_name=payload.expected_name,
        expected_query_revision=payload.expected_query_revision,
    )


@router.post("/{view_id}/copy", response_model=SavedViewResponse)
def copy_saved_view(
    view_id: int,
    payload: SavedViewCopy,
    session: Session = Depends(get_session),
):
    return saved_view_service.copy_saved_view(
        session,
        view_id,
        payload.name,
    )


@router.delete("/{view_id}", response_model=OkResponse)
def delete_saved_view(
    view_id: int,
    payload: SavedViewDelete,
    session: Session = Depends(get_session),
):
    return saved_view_service.delete_saved_view(session, view_id, payload.expected_name, payload.expected_query_revision)
