"""Membership rules shared by manual, batch and approved writes."""

from collections.abc import Iterable
from string import ascii_lowercase, ascii_uppercase

from sqlalchemy import func
from sqlmodel import Session, col, select

from ...models import PlaylistItem, Tag

# Match SQLite's built-in NOCASE collation, including for mixed-language names.
_ASCII_FOLD = str.maketrans(ascii_uppercase, ascii_lowercase)


def tag_key(name: str) -> str:
    return name.translate(_ASCII_FOLD)


def tag_names(values: Iterable[str]) -> list[str]:
    names: dict[str, str] = {}
    for value in values:
        name = " ".join(value.split())
        if name:
            names.setdefault(tag_key(name), name)
    return list(names.values())


def find_tag(session: Session, name: str, *, excluding: int | None = None) -> Tag | None:
    query = select(Tag).where(col(Tag.name).collate("NOCASE") == name)
    if excluding is not None:
        query = query.where(Tag.id != excluding)
    return session.exec(query.order_by(col(Tag.id))).first()


def resolve_tag(session: Session, name: str, source: str) -> Tag:
    tag = find_tag(session, name)
    if not tag:
        tag = Tag(name=name, source=source)
        session.add(tag)
        session.flush()
    return tag


def next_playlist_order(session: Session, playlist_id: int) -> int:
    """Call after reserving the writer for the entire membership change."""
    last = session.exec(select(func.max(PlaylistItem.order_index)).where(
        PlaylistItem.playlist_id == playlist_id
    )).one()
    return 0 if last is None else last + 1


def repair_tied_positions(session: Session, playlist_id: int) -> None:
    member = PlaylistItem.playlist_id == playlist_id
    order = col(PlaylistItem.order_index)
    tied = session.exec(select(order).where(member).group_by(order).having(func.count() > 1).limit(1)).first()
    if tied is None:
        return
    items = session.exec(select(PlaylistItem).where(member).order_by(order, col(PlaylistItem.id)))
    for index, item in enumerate(items):
        item.order_index = index
    session.flush()
