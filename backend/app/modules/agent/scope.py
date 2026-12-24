"""Authoritative scope snapshots survive deletion of the referenced media."""

import json
from collections.abc import Iterable

from sqlalchemy import text
from sqlmodel import Session, col, select

from ...db import id_values
from ...models import AgentScopeMember, AudioItem


def freeze_scope(session: Session, run_id: int, ids: Iterable[int]) -> None:
    session.execute(
        text("""
        INSERT INTO agent_scope_members(run_id,audio_id,public_id,media_version)
        SELECT :run_id, id, public_id, media_version FROM audio_items
        WHERE id IN (SELECT value FROM json_each(:ids))
    """),
        {"run_id": run_id, "ids": json.dumps(sorted(ids))},
    )


def current_scope(
    session: Session, run_id: int, *, audio_ids: Iterable[int] | None = None
) -> set[int]:
    member = AgentScopeMember
    query = (
        select(member.audio_id)
        .join(AudioItem, col(AudioItem.id) == member.audio_id)
        .where(
            member.run_id == run_id,
            AudioItem.public_id == member.public_id,
            AudioItem.media_version == member.media_version,
        )
    )
    if audio_ids is not None:
        query = query.where(col(member.audio_id).in_(id_values(audio_ids)))
    return set(session.exec(query))
