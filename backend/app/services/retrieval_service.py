from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import tuple_
from sqlmodel import Session, select

from ..models import (
    AudioItem,
    LibraryRoot,
    Playlist,
    PlaylistItem,
    SavedView,
    Tag,
    TranscriptSegment,
)
from ..schemas import AgentScope
from ..modules.retrieval.candidates import ranked_candidates
from .audio_query import build_audio_items_stmt
from .errors import ServiceError
from .saved_view_service import audio_query_kwargs, decode_saved_view_query


@dataclass(frozen=True)
class ResolvedScope:
    scope: AgentScope
    audio_ids: frozenset[int]
    label: str


def scope_payload(scope: AgentScope) -> dict:
    return {
        "kind": scope.kind,
        **scope.model_dump(
            exclude={"kind"},
            exclude_none=True,
            exclude_defaults=True,
        ),
    }


def _ids_from_stmt(session: Session, stmt) -> frozenset[int]:
    if stmt is None:
        return frozenset()
    values = session.execute(stmt.with_only_columns(AudioItem.id)).scalars().all()
    return frozenset(int(value) for value in values if value is not None)


def _query_scope_ids(session: Session, query) -> frozenset[int]:
    kwargs = audio_query_kwargs(session, query)
    kwargs.pop("sort", None)
    stmt = build_audio_items_stmt(session=session, **kwargs)
    return _ids_from_stmt(session, stmt)


def resolve_scope(session: Session, scope: AgentScope) -> ResolvedScope:
    if scope.kind == "library":
        return ResolvedScope(
            scope=scope,
            audio_ids=_ids_from_stmt(session, build_audio_items_stmt(session=session)),
            label="整个资料库",
        )

    if scope.kind == "audio":
        audio = session.get(AudioItem, scope.audio_id)
        if not audio:
            raise ServiceError(404, "Audio not found", "agent.scope_not_found")
        return ResolvedScope(scope, frozenset({int(audio.id)}), audio.title_user or audio.title_original or audio.file_name)

    if scope.kind == "selection":
        unique_ids = list(dict.fromkeys(scope.audio_ids))
        existing = session.exec(select(AudioItem.id).where(AudioItem.id.in_(unique_ids))).all()
        if len(existing) != len(unique_ids):
            raise ServiceError(404, "One or more selected audio items were not found", "agent.scope_not_found")
        return ResolvedScope(scope, frozenset(int(value) for value in existing), f"已选 {len(existing)} 条音频")

    if scope.kind == "tag":
        tag = session.get(Tag, scope.tag_id)
        if not tag:
            raise ServiceError(404, "Tag not found", "agent.scope_not_found")
        ids = _ids_from_stmt(
            session,
            build_audio_items_stmt(session=session, tag_ids=[int(tag.id)]),
        )
        return ResolvedScope(scope, ids, f"标签：{tag.name}")

    if scope.kind == "library_root":
        root = session.get(LibraryRoot, scope.library_root_id)
        if not root:
            raise ServiceError(404, "Library root not found", "agent.scope_not_found")
        ids = _ids_from_stmt(
            session,
            build_audio_items_stmt(session=session, library_root_id=int(root.id)),
        )
        return ResolvedScope(scope, ids, f"目录：{root.path}")

    if scope.kind == "saved_view":
        view = session.get(SavedView, scope.saved_view_id)
        if not view:
            raise ServiceError(404, "Saved view not found", "agent.scope_not_found")
        query, error = decode_saved_view_query(view.query_json, view.schema_version)
        if not query:
            raise ServiceError(409, "Saved view definition is invalid", "agent.scope_invalid", {"reason": error or "invalid definition"})
        return ResolvedScope(scope, _query_scope_ids(session, query), f"保存视图：{view.name}")

    if scope.kind == "playlist":
        playlist = session.get(Playlist, scope.playlist_id)
        if not playlist:
            raise ServiceError(404, "Playlist not found", "agent.scope_not_found")
        if playlist.kind == "smart":
            query, error = decode_saved_view_query(playlist.query_json, playlist.query_schema_version)
            if not query:
                raise ServiceError(409, "Playlist definition is invalid", "agent.scope_invalid", {"reason": error or "invalid definition"})
            ids = _query_scope_ids(session, query)
        else:
            stmt = build_audio_items_stmt(session=session)
            if stmt is None:
                ids = frozenset()
            else:
                ids = _ids_from_stmt(
                    session,
                    stmt.where(
                        AudioItem.id.in_(
                            select(PlaylistItem.audio_id).where(
                                PlaylistItem.playlist_id == playlist.id
                            )
                        )
                    ),
                )
        return ResolvedScope(scope, ids, f"播放列表：{playlist.name}")

    raise ServiceError(400, "Unsupported Agent scope", "agent.scope_invalid")


def _attach_context(session: Session, items: list[dict]) -> None:
    neighbors = {
        (item["revision_id"], item["segment_index"] + offset)
        for item in items if item["segment_id"] and item["revision_id"]
        for offset in (-1, 1)
    }
    if not neighbors:
        return
    segment = TranscriptSegment
    rows = session.exec(
        select(segment.transcript_id, segment.segment_index, segment.text)
        .where(tuple_(segment.transcript_id, segment.segment_index).in_(neighbors))
    )
    by_index = {(revision, index): value[:1000] for revision, index, value in rows}
    for item in items:
        key, index = item["revision_id"], item["segment_index"]
        item["context_before"] = by_index.get((key, index - 1), "")
        item["context_after"] = by_index.get((key, index + 1), "")


def search_segments(
    session: Session,
    query: str,
    scope: AgentScope,
    *,
    limit: int = 20,
    mode: str = "auto",
) -> dict:
    normalized = query.strip()
    if not normalized:
        raise ServiceError(400, "Search query is required", "search.query_required")
    return search_resolved_segments(session, normalized, resolve_scope(session, scope), limit=limit, mode=mode)


def search_resolved_segments(
    session: Session, normalized: str, resolved: ResolvedScope, *, limit: int, mode: str = "auto",
) -> dict:
    if not normalized:
        raise ServiceError(400, "Search query is required", "search.query_required")
    scope = resolved.scope
    limit = max(1, min(limit, 100))
    rows = ranked_candidates(session, resolved.audio_ids, normalized, limit)
    tokens = [part.casefold() for part in normalized.split()]
    items: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for row in rows:
        audio_id = int(row["audio_id"])
        segment_id = int(row["segment_id"] or 0)
        transcript_id = int(row["transcript_id"] or 0)
        field_values = {
            field: str(row[field] or "")
            for field in ("title", "author", "description", "tags", "transcript")
        }
        matched_fields = [
            field for field, value in field_values.items()
            if all(token in value.casefold() for token in tokens)
        ] or ["transcript"]
        metadata_hit = any(field != "transcript" for field in matched_fields)
        result_key = (audio_id, 0 if metadata_hit else segment_id)
        if audio_id not in resolved.audio_ids or result_key in seen:
            continue
        evidence = " · ".join(
            field_values[field] for field in matched_fields if field_values[field]
        )
        transcript_evidence = "transcript" in matched_fields
        items.append(
            {
                "scope": scope_payload(scope),
                "audio_id": audio_id,
                "audio_title": row["audio_title"],
                "revision_id": transcript_id or None if transcript_evidence else None,
                "segment_id": segment_id or None if transcript_evidence else None,
                "segment_index": int(row["segment_index"] or 0),
                "start_seconds": float(row["start_seconds"] or 0) if transcript_evidence else 0.0,
                "end_seconds": float(row["end_seconds"] or 0) if transcript_evidence else 0.0,
                "matched_fields": matched_fields,
                "text": evidence[:4000],
                "context_before": "",
                "context_after": "",
                "score": float(-row["score"]) if row["score"] is not None else 0.0,
            }
        )
        seen.add(result_key)
        if len(items) >= limit:
            break

    _attach_context(session, items)
    return {
        "items": items,
        "scope": scope_payload(scope),
        "scope_label": resolved.label,
        "scope_audio_count": len(resolved.audio_ids),
        "retrieval_mode": "fts",
        "fallback_reason": "embedding_not_configured" if mode == "hybrid" else None,
    }
