"""Rank metadata once per recording and transcript evidence once per segment."""

import json
from collections.abc import Iterator
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from ...search import _build_safe_fts5_query, _escape_like_query

_METADATA = ("title", "author", "description", "tags")
_FIELDS = (*_METADATA, "transcript")
_TITLE = "COALESCE(NULLIF(a.title_user, ''), NULLIF(a.title_original, ''), a.file_name)"
_SCOPE = "SELECT value FROM json_each(:scope)"


def _hit_position(table: str, column: int, field: str, fts: bool) -> str:
    if fts:
        return f"instr(highlight({table},{column},:marker,''), :marker)"
    return f"instr(lower(s.{field}), lower(:literal))"


def evidence_text(row: dict) -> str:
    """Keep the first actual match per field visible even in the shorter citation quote."""
    fields = row["matched_fields"]
    width = 1000 // max(1, len(fields)) - 3
    parts = []
    for key in fields:
        value = row[key] or ""
        offset = max(0, row[f"pos_{key}"] - 1)
        start = max(0, min(offset - width // 4, len(value) - width))
        parts.append(value[start : start + width])
    return " · ".join(parts)


def _metadata_rows(
    session: Session, params: dict, *, fts: bool, mixed: bool = False
) -> list[dict]:
    # Use SQLite's tokenizer for offsets, including accent folding and punctuation.
    fields = _FIELDS if mixed else _METADATA
    positions = ", ".join(
        f"{_hit_position('search_index', i, key, fts)} AS pos_{key}"
        for i, key in enumerate(fields, 1)
    )
    where = (
        "search_index MATCH :query"
        if fts
        else " OR ".join(f"s.{key} LIKE :pattern ESCAPE '\\'" for key in fields)
    )
    query = params["query"]
    metadata = "{title author description tags}: (" + query + ")"
    # A mixed match has no single timestamp. Bind it to the full current revision.
    expr = f"({query}) NOT ({metadata} OR transcript: ({query}))" if mixed else metadata
    # SQLite otherwise restarts the FTS posting-list scan for each scoped rowid.
    # Unary + keeps the membership filter but prevents a rowid seek per recording.
    rowid = "+s.rowid" if fts and not params["narrow"] else "s.rowid"
    rows = session.execute(
        text(f"""
        SELECT s.audio_id, {"t.id" if mixed else "0"} AS transcript_id, 0 AS segment_id,
               0 AS segment_index, 0 AS start_seconds, 0 AS end_seconds,
               s.title, s.author, s.description, s.tags, {"s.transcript" if mixed else "''"} AS transcript,
               {_TITLE} AS audio_title, {positions},
               {"bm25(search_index,0,8,5,3,6,1)" if fts else "0"} AS score
        FROM search_index AS s JOIN audio_items AS a ON a.id=s.audio_id
        {"JOIN transcripts AS t ON t.audio_id=a.id AND t.is_current=1 AND t.media_version=a.media_version" if mixed else ""}
        WHERE {rowid} IN ({_SCOPE}) AND ({where})
        ORDER BY score, s.rowid LIMIT :limit
    """),
        {**params, "query": expr},
    ).mappings()
    return [
        {**row, "matched_fields": [k for k in fields if row[f"pos_{k}"]]}
        for row in rows
    ]


def _segment_rows(session: Session, params: dict, *, fts: bool) -> list[dict]:
    # LIKE has no postings to seek. Use the projection map for small selections.
    if not fts and params["narrow"]:
        match_ids = f"s.rowid IN (SELECT doc_id FROM segment_index_rows WHERE audio_id IN ({_SCOPE}))"
    else:
        match_ids = f"s.audio_id IN ({_SCOPE})"
    match = (
        "segment_search_index MATCH :query"
        if fts
        else "s.transcript LIKE :pattern ESCAPE '\\'"
    )
    rows = session.execute(
        text(f"""
        SELECT s.audio_id, s.transcript_id, s.segment_id, s.segment_index,
               s.start_seconds, s.end_seconds, '' AS title, '' AS author, '' AS description,
               '' AS tags, s.transcript, {_TITLE} AS audio_title,
               {_hit_position("segment_search_index", 6, "transcript", fts)} AS pos_transcript,
               {"bm25(segment_search_index)" if fts else "0"} AS score
        FROM segment_search_index AS s
        JOIN audio_items AS a ON a.id=s.audio_id
        JOIN transcripts AS t ON t.id=s.transcript_id AND t.audio_id=a.id
             AND t.is_current=1 AND t.media_version=a.media_version
        WHERE {match_ids} AND {match}
        ORDER BY score, s.rowid LIMIT :limit
    """),
        params,
    ).mappings()
    return [{**row, "matched_fields": ["transcript"]} for row in rows]


def ranked_candidates(
    session: Session, audio_ids: frozenset[int], query: str, limit: int
) -> Iterator[dict]:
    if not audio_ids:
        return
    params = {
        "marker": uuid4().hex,
        "literal": query,
        "scope": json.dumps(sorted(audio_ids)),
        "narrow": len(audio_ids) <= 16,
        "query": _build_safe_fts5_query(query),
        "pattern": f"%{_escape_like_query(query)}%",
        "limit": limit,
    }
    try:
        rows = _metadata_rows(session, params, fts=True)
        rows.extend(_segment_rows(session, params, fts=True))
        if len(query.split()) > 1:
            rows.extend(_metadata_rows(session, params, fts=True, mixed=True))
    except OperationalError as error:
        if "fts5" not in str(error.orig).lower():
            raise
        rows = []
    yield from sorted(rows, key=lambda r: (r["score"], r["audio_id"], r["segment_id"]))
    # The caller stops at limit. Extra slots cover duplicates of FTS hits.
    params["limit"] = 2 * limit
    yield from _metadata_rows(session, params, fts=False)
    yield from _segment_rows(session, params, fts=False)
