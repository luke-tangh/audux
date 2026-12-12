"""Transaction-scoped changes to the two SQLite search projections."""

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


# Both projections use exactly the same current revision and display fields.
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
        LEFT JOIN transcripts AS r ON r.audio_id = a.id AND r.is_current = 1
        WHERE a.id IN (SELECT value FROM json_each(:ids))
    )
"""


def refresh_indexes(session: Session, audio_ids: Iterable[int]) -> None:
    """Flush source writes first. A failed projection aborts the same transaction."""
    session.flush()
    params = {"ids": json.dumps(sorted(set(audio_ids)))}
    for table in ("search_index", "segment_search_index"):
        session.execute(
            text(
                f"DELETE FROM {table} WHERE audio_id IN (SELECT value FROM json_each(:ids))"
            ),
            params,
        )
    session.execute(
        text(
            _SOURCE
            + """
        INSERT INTO search_index(audio_id, title, author, description, tags, transcript)
        SELECT audio_id, title, author, description, tags, transcript FROM source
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
            audio_id, transcript_id, segment_id, segment_index, start_seconds, end_seconds,
            title, author, description, tags, transcript
        )
        SELECT a.audio_id, COALESCE(a.transcript_id, 0), COALESCE(s.id, 0),
               COALESCE(s.segment_index, 0), COALESCE(s.start_seconds, 0),
               COALESCE(s.end_seconds, a.duration_seconds, 0),
               a.title, a.author, a.description, a.tags, COALESCE(s.text, a.transcript)
        FROM source AS a
        LEFT JOIN transcript_segments AS s ON s.transcript_id = a.transcript_id
        ORDER BY a.audio_id, s.segment_index
    """
        ),
        params,
    )
