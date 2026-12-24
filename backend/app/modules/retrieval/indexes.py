"""Transaction-scoped changes to the two SQLite search projections."""

import hashlib
import json
from collections.abc import Iterable

from sqlalchemy import event, text
from sqlmodel import Session

_PENDING = "audux_pending_indexes"


def stage_index_refresh(session: Session, audio_ids: int | Iterable[int]) -> None:
    """Coalesce changes within one transaction or SAVEPOINT, never across rollbacks."""
    transaction = session.get_nested_transaction() or session.get_transaction()
    if transaction is None:
        transaction = session.begin()
    pending = session.info.setdefault(_PENDING, {}).setdefault(transaction, set())
    if isinstance(audio_ids, int):
        pending.add(audio_ids)
    else:
        pending.update(audio_ids)


@event.listens_for(Session, "after_transaction_end")
def _discard_changes(session: Session, transaction) -> None:
    session.info.get(_PENDING, {}).pop(transaction, None)


@event.listens_for(Session, "before_commit")
def _refresh_pending(session: Session) -> None:
    transaction = session.get_nested_transaction() or session.get_transaction()
    pending = session.info.get(_PENDING, {}).get(transaction)
    if pending:
        refresh_indexes(session, pending)


# The audio and segment projections share the same current revision.
_SOURCE = """
    WITH source AS (
        SELECT a.id AS audio_id, a.duration_seconds,
               COALESCE(NULLIF(a.title_user, ''), NULLIF(a.title_original, ''), a.file_name) AS title,
               COALESCE(NULLIF(a.author_user, ''), a.author_original, '') AS author,
               COALESCE(NULLIF(a.description_user, ''), NULLIF(a.description_ai, ''),
                        a.description_original, '') AS description,
               COALESCE((SELECT group_concat(t.name, ' ') FROM audio_tags AS at
                         JOIN tags AS t ON t.id = at.tag_id WHERE at.audio_id = a.id), '') AS tags,
               r.id AS transcript_id, COALESCE(r.full_text, '') AS transcript
        FROM audio_items AS a
        LEFT JOIN transcripts AS r ON r.audio_id = a.id AND r.is_current = 1 AND r.media_version = a.media_version
        WHERE a.id IN (SELECT value FROM json_each(:ids))
    )
"""


def refresh_indexes(session: Session, audio_ids: Iterable[int]) -> None:
    """Flush source writes first. A failed projection aborts the same transaction."""
    session.flush()
    params = {"ids": json.dumps(sorted(set(audio_ids)))}
    # Audio and segment rowids have separate namespaces. Negative segment
    # rowids represent audio without segments. The map survives source deletes.
    ids = "SELECT value FROM json_each(:ids)"
    session.execute(text(f"DELETE FROM search_index WHERE rowid IN ({ids})"), params)
    session.execute(
        text(f"""
        DELETE FROM segment_search_index WHERE rowid IN (
            SELECT doc_id FROM segment_index_rows WHERE audio_id IN ({ids})
        )
    """),
        params,
    )
    session.execute(text(f"DELETE FROM segment_index_rows WHERE audio_id IN ({ids})"), params)
    session.execute(
        text(f"""
        INSERT INTO segment_index_rows(audio_id, doc_id)
        SELECT a.id, COALESCE(s.id, -a.id)
        FROM audio_items a
        LEFT JOIN transcripts t ON t.audio_id = a.id AND t.is_current = 1 AND t.media_version = a.media_version
        LEFT JOIN transcript_segments s ON s.transcript_id = t.id
        WHERE a.id IN ({ids})
    """),
        params,
    )
    session.execute(
        text(
            _SOURCE
            + """
        INSERT INTO search_index(rowid, audio_id, title, author, description, tags, transcript)
        SELECT audio_id, audio_id, title, author, description, tags, transcript FROM source
        ORDER BY audio_id
    """
        ),
        params,
    )
    # A left join preserves metadata-only audio and revisions without a timeline.
    session.execute(
        text(
            _SOURCE
            + """
        INSERT INTO segment_search_index(
            rowid, audio_id, transcript_id, segment_id, segment_index, start_seconds, end_seconds,
            transcript
        )
        SELECT COALESCE(s.id, -a.audio_id), a.audio_id, COALESCE(a.transcript_id, 0), COALESCE(s.id, 0),
               COALESCE(s.segment_index, 0), COALESCE(s.start_seconds, 0),
               COALESCE(s.end_seconds, a.duration_seconds, 0),
               COALESCE(s.text, a.transcript)
        FROM source AS a
        LEFT JOIN transcript_segments AS s ON s.transcript_id = a.transcript_id
        ORDER BY a.audio_id, s.segment_index
    """
        ),
        params,
    )


_METADATA = {"title", "author", "description", "tags"}


def metadata_digest(row, fields: list[str]) -> str:
    values = {key: row[key] for key in fields if key in _METADATA}
    if not values:
        return ""
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def metadata_rows(session: Session, ids: Iterable[int]) -> dict:
    rows = session.execute(
        text(_SOURCE + " SELECT audio_id, title, author, description, tags FROM source"),
        {"ids": json.dumps(list(ids))},
    ).mappings()
    return {row["audio_id"]: row for row in rows}


def citation_matches(session: Session, citation, metadata: dict | None = None) -> bool:
    try:
        fields = json.loads(citation.metadata_fields)
    except (ValueError, TypeError):
        return False
    if not isinstance(fields, list) or any(
        not isinstance(key, str) or key not in _METADATA | {"transcript"} for key in fields
    ):
        return False
    if not _METADATA.intersection(fields):
        return citation.transcript_id is not None and not citation.metadata_digest
    if metadata is not None:
        row = metadata.get(citation.audio_id)
        return row is not None and metadata_digest(row, fields) == citation.metadata_digest
    return metadata_matches(session, citation.audio_id, fields, citation.metadata_digest)


def metadata_matches(session: Session, audio_id: int, fields: list[str], digest: str) -> bool:
    row = metadata_rows(session, [audio_id]).get(audio_id)
    return row is not None and metadata_digest(row, fields) == digest
