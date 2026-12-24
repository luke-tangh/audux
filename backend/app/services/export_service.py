import csv
import io
import json

from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import text
from sqlmodel import Session, select

from ..logger import LOG_FILE, get_logger, read_log_file_redacted, read_log_tail
from ..models import AudioItem, AudioTag, Tag, audio_title
from ..modules.retrieval.indexes import stage_index_refresh
from ..search import ranked_audio_matches
from .audio_query import (
    apply_enabled_roots_filter,
    audio_rows_with_tags_dicts,
    tags_by_audio_id,
)
from .download_utils import attachment_headers
from .errors import ServiceError


logger = get_logger(__name__)


def search_audio(
    session: Session,
    q: str,
    include_disabled_roots: bool = False,
) -> list[dict]:
    if not q.strip():
        return []
    matches = ranked_audio_matches(q)
    stmt = select(AudioItem).join(matches, matches.c.audio_id == AudioItem.id)
    stmt = apply_enabled_roots_filter(stmt, include_disabled_roots=include_disabled_roots)
    rows = session.exec(stmt.order_by(matches.c.score, AudioItem.id)).all()
    return audio_rows_with_tags_dicts(session, rows, search_query=q)


def export_metadata_response(
    session: Session,
    format: str = "json",
):
    with session.connection().begin_nested():
        items = session.exec(select(AudioItem).order_by(AudioItem.updated_at.desc())).all()
        tags_by_id = tags_by_audio_id(
            session,
            [int(audio.id) for audio in items if audio.id is not None],
        )

    if format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)

        writer.writerow(
            [
                "id",
                "title",
                "author",
                "album",
                "file_path",
                "duration_seconds",
                "language",
                "tags",
                "transcript_status",
                "ai_status",
                "is_favorite",
                "is_missing",
            ]
        )

        for audio in items:
            tags = tags_by_id.get(int(audio.id), []) if audio.id is not None else []

            writer.writerow(
                [
                    audio.id,
                    audio_title(audio),
                    audio.author_user or audio.author_original or "",
                    audio.album_user or audio.album_original or "",
                    audio.file_path,
                    audio.duration_seconds or "",
                    audio.language or "",
                    ",".join(t.name for t in tags),
                    audio.transcript_status,
                    audio.ai_status,
                    audio.is_favorite,
                    audio.is_missing,
                ]
            )

        return PlainTextResponse(
            buf.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers=attachment_headers("audio_library_metadata.csv"),
        )

    data = [
        {
            **audio.model_dump(),
            "tags": [
                tag.model_dump()
                for tag in (tags_by_id.get(int(audio.id), []) if audio.id is not None else [])
            ],
        }
        for audio in items
    ]

    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers=attachment_headers("audio_library_metadata.json"),
    )


def rebuild_all_search_index(session: Session) -> dict:
    for name in ("search_index", "segment_search_index", "segment_index_rows"):
        session.execute(text(f"DELETE FROM {name}"))
    ids = session.exec(select(AudioItem.id).order_by(AudioItem.id)).all()
    count = len(ids)
    stage_index_refresh(session, ids)
    session.commit()

    logger.info("Search index rebuilt count=%s", count)
    return {"ok": True, "count": count}


def cleanup_orphan_tags(session: Session) -> dict:
    tags = session.exec(select(Tag)).all()
    deleted = 0

    for tag in tags:
        if tag.id is None:
            continue

        link = session.exec(
            select(AudioTag).where(AudioTag.tag_id == tag.id)
        ).first()

        if not link:
            session.delete(tag)
            deleted += 1

    session.commit()

    logger.info("Orphan tags cleaned count=%s", deleted)
    return {
        "ok": True,
        "deleted": deleted,
    }


def get_app_logs(lines: int = 300) -> dict:
    return {
        "file": str(LOG_FILE),
        "content": read_log_tail(lines),
    }


def get_app_log_file_response():
    if not LOG_FILE.exists():
        raise ServiceError(404, "Log file not found")

    return PlainTextResponse(
        read_log_file_redacted(),
        media_type="text/plain; charset=utf-8",
        headers=attachment_headers("app.log"),
    )
