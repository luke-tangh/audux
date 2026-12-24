"""Freeze tag identity and membership for a complete operation plan."""

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import insert
from sqlmodel import Session, col, select

from ...db import id_values
from ...models import AudioTag, Tag
from ...services.errors import ServiceError
from ..library.membership import tag_key, tag_names
from ..retrieval.indexes import stage_index_refresh


def requested_tags(arguments: dict) -> list[tuple[int, str]]:
    names = [name for name in tag_names(arguments["tag_names"]) if len(name) <= 80]
    if not names:
        raise ServiceError(400, "Tag proposal is empty", "agent.operation_empty")
    return [(int(aid), name) for aid in arguments["audio_ids"] for name in names]


def _lookup(session: Session, keys: set[str]) -> dict[str, Tag]:
    rows = session.exec(
        select(Tag)
        .where(col(Tag.name).collate("NOCASE").in_(keys))
        .order_by(col(Tag.id))
        .execution_options(populate_existing=True)
    )
    tags: dict[str, Tag] = {}
    for tag in rows:
        tags.setdefault(tag_key(tag.name), tag)
    return tags


@dataclass
class TagState:
    tags: dict[str, Tag]
    linked: set[tuple[int, int]]

    @classmethod
    def load(cls, session: Session, pairs: Iterable[tuple[int, str]]) -> "TagState":
        audio_ids, keys = set(), set()
        for aid, name in pairs:
            audio_ids.add(aid)
            keys.add(tag_key(name))
        tags = _lookup(session, keys) if keys else {}
        if not tags:
            return cls({}, set())
        rows = session.exec(
            select(AudioTag.audio_id, AudioTag.tag_id).where(
                col(AudioTag.audio_id).in_(id_values(audio_ids)),
                col(AudioTag.tag_id).in_([tag.id for tag in tags.values()]),
            )
        )
        return cls(tags, {(aid, tid) for aid, tid in rows})

    def before(self, aid: int, name: str) -> dict:
        tag = self.tags.get(tag_key(name))
        return {
            "tag_name": tag.name if tag else name,
            "tag_id": tag.id if tag else None,
            "matches_existing": tag is not None,
            "present": bool(
                tag and tag.id is not None and (aid, tag.id) in self.linked
            ),
        }

    def apply(self, session: Session, pairs: list[tuple[int, str]]) -> None:
        new: dict[str, str] = {}
        for _, name in pairs:
            key = tag_key(name)
            if key not in self.tags:
                new.setdefault(key, name)
        if new:
            session.execute(
                insert(Tag),
                [{"name": name, "source": "agent"} for name in new.values()],
            )
            self.tags.update(_lookup(session, set(new)))
        links = {
            (aid, self.tags[tag_key(name)].id) for aid, name in pairs
        } - self.linked
        if links:
            session.execute(
                insert(AudioTag),
                [{"audio_id": aid, "tag_id": tid} for aid, tid in links],
            )
            stage_index_refresh(session, {aid for aid, _ in links})
