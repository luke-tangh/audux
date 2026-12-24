"""Batch AI/ASR task admission and status queries for audio items."""

from sqlmodel import Session, col, select

from ..db import id_values
from ..models import AudioItem, BatchTarget, Playlist, PlaylistItem
from ..modules.jobs import analysis, batches
from ..schemas import BatchPreviewRequest
from ..search import ranked_audio_matches
from .audio_query import build_audio_items_stmt, result_identity
from .errors import ServiceError
from .playlist_service import SMART_PLAYLIST_KIND, _smart_playlist_query
from .saved_view_service import audio_query_kwargs, require_executable_view


def task_statuses(session: Session, audio_ids: list[int]) -> list[dict]:
    """Poll only the status columns of visible, busy audio items."""
    rows = session.exec(
        select(AudioItem.id, AudioItem.transcript_status, AudioItem.ai_status).where(
            col(AudioItem.id).in_(audio_ids)
        )
    )
    return [dict(row._mapping) for row in rows]


def _query(session: Session, request: BatchPreviewRequest):
    if request.saved_view_id is not None:
        require_executable_view(session, request.saved_view_id)
    filters = request.filters.model_dump()
    playlist = session.get(Playlist, request.playlist_id) if request.playlist_id else None
    if request.playlist_id and not playlist:
        raise ServiceError(404, "Playlist not found")
    if playlist and playlist.kind == SMART_PLAYLIST_KIND:
        filters = {
            **audio_query_kwargs(session, _smart_playlist_query(playlist), for_execution=True),
            "include_disabled_roots": filters["include_disabled_roots"],
        }
        playlist = None
    filters.pop("sort", None)
    q = filters.get("q")
    stmt = build_audio_items_stmt(session, **filters, matches=ranked_audio_matches(q) if q else None)
    if playlist and stmt is not None:
        stmt = stmt.join(PlaylistItem, PlaylistItem.audio_id == AudioItem.id).where(
            PlaylistItem.playlist_id == playlist.id
        )
    _, revision, _ = result_identity(session, stmt, filters, request.playlist_id)
    if revision != request.result_revision:
        raise ServiceError(409, "Results changed. Review the refreshed list.", "batch.results_changed")
    if stmt is None:
        return ()
    if request.retry_batch_id:
        stmt = stmt.where(AudioItem.id.in_(select(BatchTarget.audio_id).where(
            BatchTarget.batch_id == request.retry_batch_id,
            BatchTarget.state == "error",
        )))
    if request.audio_ids is not None:
        stmt = stmt.where(AudioItem.id.in_(id_values(request.audio_ids)))
    return session.exec(stmt.distinct().execution_options(yield_per=500))


def preview_batch(session: Session, request: BatchPreviewRequest) -> dict:
    return batches.preview(
        session, request.kind, lambda: _query(session, request),
        query_digest=analysis.digest(request.model_dump(exclude={"retry_batch_id"})),
        retry_batch_id=request.retry_batch_id,
    )
