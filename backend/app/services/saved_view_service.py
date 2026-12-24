import hashlib
import json
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..db import id_values, reserve_writer
from ..modules.library.portable import is_archive_root
from ..models import LibraryRoot, SavedView, Tag, now_iso
from ..schemas import SavedViewMove, SavedViewQuery
from .errors import ServiceError


def normalize_view_name(name: str) -> str:
    normalized = " ".join(name.split())
    if not normalized:
        raise ServiceError(
            400,
            "Saved view name is required",
            "saved_view.name_required",
        )
    if len(normalized) > 80:
        raise ServiceError(
            400,
            "Saved view name is too long",
            "saved_view.name_too_long",
        )
    return normalized


def _get_view(session: Session, view_id: int) -> SavedView:
    row = session.get(SavedView, view_id)
    if not row:
        raise ServiceError(404, "Saved view not found", "saved_view.not_found")
    return row


def _ensure_name_available(
    session: Session,
    name: str,
    *,
    excluding_id: int | None = None,
) -> None:
    stmt = select(SavedView).where(func.lower(SavedView.name) == name.lower())
    if excluding_id is not None:
        stmt = stmt.where(SavedView.id != excluding_id)
    if session.exec(stmt).first():
        raise ServiceError(
            409,
            "Saved view name already exists",
            "saved_view.name_exists",
        )


def encode_saved_view_query(query: SavedViewQuery) -> str:
    return json.dumps(
        query.model_dump(),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _commit_name_change(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ServiceError(
            409,
            "Saved view name already exists",
            "saved_view.name_exists",
        ) from error


def decode_saved_view_query(
    query_json: str | None,
    schema_version: int | None,
) -> tuple[SavedViewQuery | None, str | None]:
    query: SavedViewQuery | None = None
    try:
        raw_query = json.loads(query_json or "")
        if not isinstance(raw_query, dict):
            raise ValueError("definition must be an object")
        if raw_query.get("schema_version") != 1 or schema_version != 1:
            raise ValueError("unsupported schema version")
        query = SavedViewQuery.model_validate(raw_query)
    except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as error:
        return None, str(error)
    return query, None


@dataclass
class QueryReferences:
    tags: dict[int, str]
    roots: dict[int, str]

    @classmethod
    def load(cls, session: Session, queries: list[SavedViewQuery]) -> "QueryReferences":
        tags = {tid for q in queries for tid in [q.tag_id, *q.tag_ids, *q.excluded_tag_ids] if tid is not None}
        roots = {q.library_root_id for q in queries if q.library_root_id is not None}
        return cls(
            dict(session.exec(select(Tag.id, Tag.name).where(Tag.id.in_(id_values(tags)))).all()) if tags else {},
            dict(session.exec(select(LibraryRoot.id, LibraryRoot.path).where(
                LibraryRoot.id.in_(id_values(roots))
            )).all()) if roots else {},
        )


def resolve_saved_view_query(session: Session, query: SavedViewQuery, *,
                             lookup: QueryReferences | None = None) -> dict:
    lookup = lookup or QueryReferences.load(session, [query])

    tag_name: str | None = None
    tag_names: list[str] = []
    excluded_tag_names: list[str] = []
    library_root_path: str | None = None
    invalid_references: list[str] = []
    included_ids = list(dict.fromkeys([
        *query.tag_ids,
        *([query.tag_id] if query.tag_id is not None else []),
    ]))
    for tag_id in included_ids:
        tag = lookup.tags.get(tag_id)
        if tag is not None:
            tag_names.append(tag)
        elif "tag" not in invalid_references:
            invalid_references.append("tag")
    tag_name = tag_names[0] if len(tag_names) == 1 else None
    for tag_id in dict.fromkeys(query.excluded_tag_ids):
        tag = lookup.tags.get(tag_id)
        if tag is not None:
            excluded_tag_names.append(tag)
        elif "tag" not in invalid_references:
            invalid_references.append("tag")
    if query.library_root_id is not None:
        root = lookup.roots.get(query.library_root_id)
        if root and not is_archive_root(root):
            library_root_path = root
        else:
            invalid_references.append("library_root")

    return {
        "tag_name": tag_name,
        "tag_names": tag_names,
        "excluded_tag_names": excluded_tag_names,
        "library_root_path": library_root_path,
        "invalid_references": invalid_references,
    }


def require_executable_view(session: Session, view_id: int) -> None:
    """A displayed view can have temporary filter edits, but its references must still exist."""
    view = _get_view(session, view_id)
    query, error = decode_saved_view_query(view.query_json, view.schema_version)
    if error or not query or resolve_saved_view_query(session, query)["invalid_references"]:
        raise ServiceError(409, "Repair missing query references before continuing", "scope.invalid_references")


def audio_query_kwargs(session: Session, query: SavedViewQuery, *, for_execution: bool = False,
                       lookup: QueryReferences | None = None) -> dict:
    lookup = lookup or QueryReferences.load(session, [query])
    references = resolve_saved_view_query(session, query, lookup=lookup)
    if for_execution and references["invalid_references"]:
        raise ServiceError(409, "Repair missing query references before continuing",
                           "scope.invalid_references", {"references": references["invalid_references"]})
    transcript_filter = query.transcript_filter
    missing_filter = query.missing_filter
    return {
        "q": query.q or None,
        "tag": None,
        "tag_ids": [
            tag_id
            for tag_id in dict.fromkeys([
                *query.tag_ids,
                *([query.tag_id] if query.tag_id is not None else []),
            ])
            if tag_id in lookup.tags
        ],
        "excluded_tag_ids": [
            tag_id
            for tag_id in dict.fromkeys(query.excluded_tag_ids)
            if tag_id in lookup.tags
        ],
        "tag_mode": query.tag_mode,
        "library_root_id": (
            query.library_root_id
            if "library_root" not in references["invalid_references"]
            else None
        ),
        "favorite": True if query.view == "favorites" else None,
        "missing_description": True if query.view == "missingDescription" else None,
        "has_transcript": (
            True
            if query.view == "transcribed"
            else True
            if transcript_filter == "yes"
            else False
            if transcript_filter == "no"
            else None
        ),
        "missing": (
            True
            if query.view == "missing"
            else True
            if missing_filter == "missing"
            else False
            if missing_filter == "available"
            else None
        ),
        "ai_status": (
            "failed"
            if query.view == "aiFailed" or missing_filter == "aiFailed"
            else None
        ),
        "sort": query.sort,
    }


def serialize_saved_view_definition(
    session: Session,
    query_json: str | None,
    schema_version: int | None,
    *, lookup: QueryReferences | None = None,
) -> dict:
    query, error = decode_saved_view_query(query_json, schema_version)
    return _definition(session, query, error, lookup)


def _definition(session: Session, query: SavedViewQuery | None, definition_error: str | None,
                lookup: QueryReferences | None) -> dict:
    references = (
        resolve_saved_view_query(session, query, lookup=lookup)
        if query
        else {
            "tag_name": None,
            "tag_names": [],
            "excluded_tag_names": [],
            "library_root_path": None,
            "invalid_references": [],
        }
    )
    return {
        "query": query.model_dump() if query else None,
        **references,
        "definition_error": definition_error,
    }


def _query_revision(row: SavedView) -> str:
    return hashlib.sha256(f"{row.schema_version}:{row.query_json}".encode()).hexdigest()


def _view_fields(row: SavedView) -> dict:
    return {**row.model_dump(exclude={"query_json"}), "query_revision": _query_revision(row)}


def _serialize_view(session: Session, row: SavedView) -> dict:
    return {
        **_view_fields(row),
        **serialize_saved_view_definition(session, row.query_json, row.schema_version),
    }


def list_saved_views(session: Session) -> list[dict]:
    rows = session.exec(
        select(SavedView).order_by(SavedView.sort_order, SavedView.id)
    ).all()
    definitions = [decode_saved_view_query(row.query_json, row.schema_version) for row in rows]
    lookup = QueryReferences.load(session, [query for query, _ in definitions if query])
    return [
        {**_view_fields(row), **_definition(session, query, error, lookup)}
        for row, (query, error) in zip(rows, definitions, strict=True)
    ]


def create_saved_view(
    session: Session,
    name: str,
    query: SavedViewQuery,
) -> dict:
    normalized_name = normalize_view_name(name)
    reserve_writer(session)
    _ensure_name_available(session, normalized_name)
    max_order = session.exec(select(func.max(SavedView.sort_order))).one()
    row = SavedView(
        name=normalized_name,
        query_json=encode_saved_view_query(query),
        schema_version=query.schema_version,
        sort_order=0 if max_order is None else max_order + 1,
    )
    session.add(row)
    _commit_name_change(session)
    session.refresh(row)
    return _serialize_view(session, row)


def update_saved_view(
    session: Session,
    view_id: int,
    *,
    name: str | None = None,
    query: SavedViewQuery | None = None,
    expected_name: str | None = None,
    expected_query_revision: str | None = None,
) -> dict:
    reserve_writer(session)
    row = _get_view(session, view_id)
    if query is not None and expected_query_revision != _query_revision(row):
        raise ServiceError(409, "Saved filters changed. Reload or save a new view.", "saved_view.query_changed")
    if name is not None and expected_name != row.name:
        raise ServiceError(409, "Saved view renamed. Reload and try again.", "saved_view.name_changed")
    if name is not None:
        normalized_name = normalize_view_name(name)
        _ensure_name_available(session, normalized_name, excluding_id=view_id)
        row.name = normalized_name
    if query is not None:
        row.query_json = encode_saved_view_query(query)
        row.schema_version = query.schema_version
    row.updated_at = now_iso()
    session.add(row)
    _commit_name_change(session)
    session.refresh(row)
    return _serialize_view(session, row)


def _default_copy_name(session: Session, source_name: str) -> str:
    suffix = " 副本"
    base = f"{source_name[:80 - len(suffix)]}{suffix}"
    candidate = base
    index = 2
    while session.exec(
        select(SavedView.id).where(func.lower(SavedView.name) == candidate.lower())
    ).first() is not None:
        numbered_suffix = f" {index}"
        candidate = f"{base[:80 - len(numbered_suffix)]}{numbered_suffix}"
        index += 1
    return candidate


def copy_saved_view(
    session: Session,
    view_id: int,
    name: str | None = None,
) -> dict:
    reserve_writer(session)
    source = _get_view(session, view_id)
    normalized_name = (
        normalize_view_name(name)
        if name is not None
        else _default_copy_name(session, source.name)
    )
    _ensure_name_available(session, normalized_name)
    max_order = session.exec(select(func.max(SavedView.sort_order))).one()
    row = SavedView(
        name=normalized_name,
        query_json=source.query_json,
        schema_version=source.schema_version,
        sort_order=0 if max_order is None else max_order + 1,
    )
    session.add(row)
    _commit_name_change(session)
    session.refresh(row)
    return _serialize_view(session, row)


def move_saved_view(session: Session, view_id: int, move: SavedViewMove) -> dict:
    """Move one step only if the neighbor shown to the user is still adjacent."""
    reserve_writer(session)
    row = _get_view(session, view_id)
    order = SavedView.sort_order
    # Imported views can share a position. Restore the list's deterministic tie break.
    tied = session.exec(select(order).group_by(order).having(func.count() > 1).limit(1)).first()
    if tied is not None:
        for index, item in enumerate(session.exec(select(SavedView).order_by(order, SavedView.id))):
            item.sort_order = index
        session.flush()
    up = move.direction == "up"
    neighbor = session.exec(
        select(SavedView)
        .where(order < row.sort_order if up else order > row.sort_order)
        .order_by(order.desc() if up else order.asc()).limit(1)
    ).first()
    if neighbor is None or neighbor.id != move.expected_neighbor_id:
        session.rollback()
        raise ServiceError(409, "Saved view order changed. Refresh and try again.", "saved_view.items_mismatch")
    row.sort_order, neighbor.sort_order = neighbor.sort_order, row.sort_order
    row.updated_at = neighbor.updated_at = now_iso()
    session.commit()
    return {"ok": True}


def delete_saved_view(session: Session, view_id: int, expected_name: str, expected_query_revision: str) -> dict:
    reserve_writer(session)
    row = _get_view(session, view_id)
    if expected_name != row.name or expected_query_revision != _query_revision(row):
        raise ServiceError(409, "View changed. Review before deleting.", "library.delete_changed")
    session.delete(row)
    session.commit()
    return {"ok": True}
