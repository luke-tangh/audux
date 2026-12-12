"""Rank only eligible, current evidence. Fetch more only when deduplication needs it."""

import json
from collections.abc import Iterator

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from ...search import _build_safe_fts5_query, _escape_like_query


_FIELDS = ("title", "author", "description", "tags", "transcript")
_FTS_RANK = "bm25(segment_search_index, 0, 0, 0, 0, 0, 0, 8, 5, 3, 6, 1)"
_LIKE = " OR ".join(f"s.{field} LIKE :query ESCAPE '\\'" for field in _FIELDS)


def _ranked_rows(
    session: Session, audio_ids: frozenset[int], query: str, limit: int, *, fts: bool
) -> Iterator:
    # A single JSON parameter also handles whole-library scopes larger than
    # SQLite's host parameter limit. All interpolated SQL fragments are constants.
    statement = text(f"""
        SELECT s.audio_id, s.transcript_id, s.segment_id, s.segment_index,
               s.start_seconds, s.end_seconds, s.title, s.author, s.description,
               s.tags, s.transcript, {_FTS_RANK if fts else "0"} AS score,
               COALESCE(NULLIF(a.title_user, ''), NULLIF(a.title_original, ''), a.file_name) AS audio_title
        FROM segment_search_index AS s
        JOIN audio_items AS a ON a.id = s.audio_id
        WHERE s.audio_id IN (SELECT value FROM json_each(:scope))
          AND (s.transcript_id = 0 OR EXISTS (
              SELECT 1 FROM transcripts AS t
              WHERE t.id = s.transcript_id AND t.audio_id = s.audio_id AND t.is_current = 1
          ))
          AND ({"segment_search_index MATCH :query" if fts else _LIKE})
        ORDER BY score, s.rowid
        LIMIT :limit OFFSET :offset
    """)
    offset = 0
    params = {
        "scope": json.dumps(sorted(audio_ids)),
        "query": _build_safe_fts5_query(query)
        if fts
        else f"%{_escape_like_query(query)}%",
    }
    while True:
        rows = (
            session.execute(statement, {**params, "limit": limit, "offset": offset})
            .mappings()
            .all()
        )
        yield from rows
        if len(rows) < limit:
            return
        offset += limit
        limit = min(limit * 2, 512)


def ranked_candidates(
    session: Session, audio_ids: frozenset[int], query: str, limit: int
) -> Iterator:
    if not audio_ids:
        return
    matched = False
    try:
        for row in _ranked_rows(session, audio_ids, query, limit, fts=True):
            matched = True
            yield row
    except OperationalError as error:
        if matched or "fts5" not in str(error.orig).lower():
            raise
    if not matched:
        yield from _ranked_rows(session, audio_ids, query, limit, fts=False)
