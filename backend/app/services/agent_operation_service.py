from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, update
from sqlmodel import Session, select

from ..db import id_values
from ..models import (
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentPlanSource,
    AgentRun,
    AITask,
    AudioItem,
    Playlist,
    PlaylistItem,
    SavedView,
    Transcript,
    now_iso,
)
from ..modules.agent.tags import TagState, requested_tags
from ..modules.library.membership import tag_key
from ..modules.agent.scope import current_scope
from ..modules.agent.evidence import Evidence
from ..modules.retrieval.indexes import stage_index_refresh
from ..modules.transcript.admission import (
    matches_upload,
    preview_file,
    stage_checked_transcription,
    validated_payload,
)
from ..schemas import AudioUpdate, SavedViewQuery
from .audio_query import build_audio_items_stmt
from .errors import ServiceError
from .media_paths import configured_media_roots, resolve_in_roots
from .saved_view_service import normalize_view_name, audio_query_kwargs, encode_saved_view_query, resolve_saved_view_query
from .task_state import BUSY_AUDIO_TASK_STATUSES

MAX_PLAN_ITEMS = 200


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _loads(value: str) -> Any:
    return json.loads(value)


def _plan_sources(session: Session, plan_id: int) -> list:
    return [
        list(row)
        for row in session.exec(
            select(AgentPlanSource.audio_id, AgentPlanSource.revision_id)
            .where(AgentPlanSource.plan_id == plan_id)
            .order_by(AgentPlanSource.audio_id, AgentPlanSource.revision_id)
        )
    ]


def _fingerprint(items: list[dict[str, Any]], target_ids: list[int], sources: list, metadata: list[dict]) -> str:
    value = _json({"failure_policy": "atomic", "items": items, "target_audio_ids": target_ids, "source_revisions": sources, "source_metadata": metadata})
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _audit(session: Session, plan_id: int, event_type: str, detail: dict[str, Any]) -> None:
    session.add(
        AgentOperationAuditEvent(
            plan_id=plan_id,
            event_type=event_type,
            detail_json=_json(detail),
        )
    )


def _metadata_targets(session: Session, ids: set[int]) -> dict[int, AudioItem]:
    if not ids:
        return {}
    rows = session.exec(select(AudioItem).where(
        AudioItem.id.in_(id_values(ids))
    ).execution_options(populate_existing=True))
    targets = {row.id: row for row in rows}
    if targets.keys() != ids:
        raise ServiceError(409, "An operation target no longer exists", "agent.operation_target_stale")
    return targets


def _metadata_item(targets: dict[int, AudioItem], arguments: dict[str, Any]) -> dict[str, Any]:
    audio_id = int(arguments["audio_id"])
    audio = targets[audio_id]
    changes = AudioUpdate.model_validate(arguments).model_dump(exclude_unset=True)
    changes.pop("audio_id", None)
    if not changes:
        raise ServiceError(400, "Metadata proposal is empty", "agent.operation_empty")
    before = {name: getattr(audio, name) for name in changes}
    return {"tool_name": "update_metadata", "audio_id": audio_id, "before": before, "after": changes}


@dataclass
class _PlaylistState:
    names: dict[int, str]
    present: set[tuple[int, int]]
    next_order: dict[int, int]

    @classmethod
    def load(cls, session: Session, pairs: set[tuple[int, int]], *, approving: bool = False) -> _PlaylistState:
        if not pairs:
            return cls({}, set(), {})
        ids = {pid for pid, _ in pairs}
        playlists = session.exec(select(Playlist.id, Playlist.name, Playlist.kind).where(Playlist.id.in_(id_values(ids))))
        names = {pid: name for pid, name, kind in playlists if kind == "manual"}
        members = session.exec(select(PlaylistItem.playlist_id, PlaylistItem.audio_id).where(
            PlaylistItem.playlist_id.in_(id_values(ids)),
            PlaylistItem.audio_id.in_(id_values({aid for _, aid in pairs})),
        ).distinct())
        present = {(pid, aid) for pid, aid in members}
        orders = dict.fromkeys(ids, 0)
        if approving:
            for pid, last in session.exec(
                select(PlaylistItem.playlist_id, func.max(PlaylistItem.order_index))
                .where(PlaylistItem.playlist_id.in_(id_values(ids))).group_by(PlaylistItem.playlist_id)
            ):
                orders[pid] = last + 1
        return cls(names, present, orders)

    def before(self, playlist_id: int, audio_id: int) -> dict:
        return {"playlist_id": playlist_id, "playlist_name": self.names.get(playlist_id),
                "present": (playlist_id, audio_id) in self.present}


def _playlist_items(session: Session, arguments: dict, state: _PlaylistState) -> list[dict]:
    playlist_id = int(arguments["playlist_id"])
    if playlist_id not in state.names:
        if not session.get(Playlist, playlist_id):
            raise ServiceError(404, "Playlist not found", "agent.operation_reference_not_found")
        raise ServiceError(409, "Smart playlist membership is rule-driven", "playlist.rule_driven")
    result = []
    for audio_id in dict.fromkeys(int(value) for value in arguments["audio_ids"]):
        before = state.before(playlist_id, audio_id)
        result.append({"tool_name": "add_to_playlist", "audio_id": audio_id,
                       "before": before, "after": {**before, "present": True}})
    return result


def _require_library_scope(run: AgentRun | None) -> None:
    if not run or _loads(run.scope_json).get("kind") != "library":
        raise ServiceError(403, "Creating a saved view requires library scope", "agent.scope_violation")


def _saved_view_item(
    session: Session,
    arguments: dict[str, Any],
    allowed_ids: set[int],
) -> dict[str, Any]:
    name = normalize_view_name(str(arguments["name"]))
    query = SavedViewQuery.model_validate(arguments["query"])
    library_statement = build_audio_items_stmt(session=session)
    library_ids = set(
        int(value)
        for value in (
            session.execute(library_statement.with_only_columns(AudioItem.id)).scalars().all()
            if library_statement is not None
            else []
        )
    )
    if allowed_ids != library_ids:
        raise ServiceError(
            403,
            "Saved views can only be proposed from a whole-library Agent scope",
            "agent.scope_violation",
        )
    query_kwargs = audio_query_kwargs(session, query, for_execution=True)
    query_kwargs.pop("sort", None)
    statement = build_audio_items_stmt(session=session, **query_kwargs)
    resolved_ids = set(
        int(value)
        for value in (
            session.execute(statement.with_only_columns(AudioItem.id)).scalars().all()
            if statement is not None
            else []
        )
    )
    if not resolved_ids.issubset(allowed_ids):
        raise ServiceError(
            403,
            "Saved view proposal expands beyond the frozen Agent scope",
            "agent.scope_violation",
        )
    exists = session.exec(select(SavedView.id).where(func.lower(SavedView.name) == name.lower())).first() is not None
    if exists:
        raise ServiceError(409, "Saved view name already exists", "saved_view.name_exists")
    return {
        "tool_name": "create_saved_view",
        "audio_id": None,
        "before": {"name": name, "exists": exists},
        "after": {"name": name, "query": query.model_dump()},
    }


@dataclass
class _TranscriptionState:
    recordings: dict[int, AudioItem]
    active: dict[int, AITask]
    revisions: dict[int, int]
    roots: tuple

    @classmethod
    def load(cls, session: Session, ids: set[int]) -> _TranscriptionState:
        if not ids:
            return cls({}, {}, {}, ())
        recordings = {}
        revisions = {}
        for audio, revision in session.exec(
            select(AudioItem, Transcript.id)
            .outerjoin(Transcript, (Transcript.audio_id == AudioItem.id)
                       & (Transcript.media_version == AudioItem.media_version)
                       & Transcript.is_current.is_(True))
            .where(AudioItem.id.in_(id_values(ids))).execution_options(populate_existing=True)
        ):
            recordings[audio.id] = audio
            if revision is not None:
                revisions[audio.id] = revision
        if ids != recordings.keys():
            raise ServiceError(409, "Recording no longer exists", "agent.operation_target_stale")
        active = {task.audio_id: task for task in session.exec(select(AITask).where(
            AITask.audio_id.in_(id_values(ids)), AITask.task_type == "transcribe",
            AITask.status.in_(BUSY_AUDIO_TASK_STATUSES),
        ).execution_options(populate_existing=True))}
        return cls(recordings, active, revisions, configured_media_roots(session))

    def before(self, aid: int) -> dict:
        task = self.active.get(aid)
        return {
            "transcript_status": self.recordings[aid].transcript_status,
            "active_task": {"id": task.id, "attempt": task.retry_count, "status": task.status} if task else None,
            "revision_id": self.revisions.get(aid),
        }

    def stage(self, session: Session, aid: int, payload: dict, expected: str) -> None:
        audio = self.recordings[aid]
        if task := self.active.get(aid):
            if (not matches_upload(task, audio, payload["provider_revision"], expected, config=payload["asr"])
                    or preview_file(self.roots, audio) != expected):
                raise ServiceError(409, "Transcription attempt changed", "agent.operation_target_stale")
            return
        if audio.transcript_status in BUSY_AUDIO_TASK_STATUSES:
            raise ServiceError(409, "Transcribe task is already pending, running or canceling")
        path, _ = resolve_in_roots(self.roots, audio.file_path)
        stage_checked_transcription(session, audio, payload, expected, path)


def _transcription_items(session: Session, proposals: list[dict], allowed: set[int]) -> dict[int, dict]:
    ids = {
        int(aid) for proposal in proposals if proposal.get("tool_name") == "queue_transcription"
        and isinstance(args := proposal.get("arguments"), dict) for aid in args["audio_ids"]
    }
    if not ids:
        return {}
    if not ids <= allowed:
        raise ServiceError(403, "Operation target is outside the frozen Agent scope", "agent.scope_violation")
    if len(ids) > MAX_PLAN_ITEMS:
        raise ServiceError(400, "Operation plan is too large", "agent.operation_too_large", {"max": MAX_PLAN_ITEMS})
    state = _TranscriptionState.load(session, ids)
    payload = validated_payload(session)
    config = payload["asr"]
    digests = {aid: preview_file(state.roots, audio) for aid, audio in state.recordings.items()}
    for aid, task in state.active.items():
        if not matches_upload(task, state.recordings[aid], payload["provider_revision"], digests[aid], config=config):
            raise ServiceError(409, "Wait for the active transcription to finish", "transcript.task_active")
    return {
        aid: {
            "tool_name": "queue_transcription",
            "audio_id": aid,
            "before": state.before(aid),
            "after": {
                "upload_digest": digests[aid],
                "action": "reuse" if aid in state.active else "create",
                "transcript_status": state.active[aid].status if aid in state.active else "pending",
                "task_type": "transcribe",
                "provider_revision": payload["provider_revision"],
                **{key: config[key] for key in ("endpoint", "model_name", "chunking_enabled")},
            },
        }
        for aid in state.recordings
    }


def create_plan_from_proposals(session: Session, run_id: int, proposals: list[dict[str, Any]]) -> dict[str, Any]:
    plan = stage_plan_from_proposals(session, run_id, proposals)
    session.commit()
    return plan


def stage_plan_from_proposals(
    session: Session,
    run_id: int,
    proposals: list[dict[str, Any]],
    *, source_revisions: list[tuple[int, int]] | None = None,
    source_metadata: list[dict] | None = None,
) -> dict[str, Any]:
    run = session.get(AgentRun, run_id)
    if not run:
        raise ServiceError(404, "Agent run not found", "agent.run_not_found")
    if session.exec(select(AgentOperationPlan.id).where(AgentOperationPlan.run_id == run_id)).first() is not None:
        raise ServiceError(409, "Agent run already has an operation plan", "agent.operation_plan_exists")
    allowed_ids = current_scope(session, run_id)
    expanded: list[dict[str, Any]] = []
    # current_scope already joins the live audio rows and verifies their identity.
    playlist_state = _PlaylistState.load(session, {
        (int(args["playlist_id"]), int(aid))
        for proposal in proposals if proposal.get("tool_name") == "add_to_playlist"
        and isinstance(args := proposal.get("arguments"), dict)
        for aid in args["audio_ids"]
    })
    tag_requests = {
        index: requested_tags(proposal["arguments"])
        for index, proposal in enumerate(proposals)
        if proposal.get("tool_name") == "accept_tags" and isinstance(proposal.get("arguments"), dict)
    }
    tag_state = TagState.load(session, (pair for pairs in tag_requests.values() for pair in pairs))
    tag_links: set[tuple[int, str]] = set()
    memberships: set[tuple[int, int]] = set()
    uploads = _transcription_items(session, proposals, allowed_ids)
    metadata_ids = {
        int(args["audio_id"]) for proposal in proposals if proposal.get("tool_name") == "update_metadata"
        and isinstance(args := proposal.get("arguments"), dict)
    }
    if not metadata_ids <= allowed_ids:
        raise ServiceError(403, "Operation target is outside the frozen Agent scope", "agent.scope_violation")
    targets = _metadata_targets(session, metadata_ids)
    written_fields: set[tuple[int, str]] = set()
    for index, proposal in enumerate(proposals):
        name = proposal.get("tool_name")
        arguments = proposal.get("arguments")
        if not isinstance(arguments, dict):
            raise ServiceError(400, "Invalid operation proposal", "agent.operation_invalid")
        if name == "update_metadata":
            item = _metadata_item(targets, arguments)
            writes = {(item["audio_id"], field) for field in item["after"]}
            if written_fields.intersection(writes):
                raise ServiceError(400, "A plan may edit each metadata field only once", "agent.operation_invalid")
            written_fields.update(writes)
            rows = [item]
        elif name == "accept_tags":
            rows = []
            for aid, tag_name in tag_requests[index]:
                key = (aid, tag_key(tag_name))
                if key in tag_links:
                    continue
                tag_links.add(key)
                before = tag_state.before(aid, tag_name)
                rows.append({"tool_name": name, "audio_id": aid, "before": before,
                             "after": {**before, "present": True}})
        elif name == "add_to_playlist":
            rows = []
            for membership in _playlist_items(session, arguments, playlist_state):
                key = (membership["after"]["playlist_id"], membership["audio_id"])
                if key not in memberships:
                    memberships.add(key)
                    rows.append(membership)
        elif name == "create_saved_view":
            _require_library_scope(run)
            rows = [_saved_view_item(session, arguments, allowed_ids)]
        elif name == "queue_transcription":
            # Pop in proposal order, including when calls overlap only partially.
            rows = [uploads.pop(int(aid)) for aid in arguments["audio_ids"] if int(aid) in uploads]
        else:
            raise ServiceError(400, "Unsupported operation proposal", "agent.operation_restricted")
        if any(row["audio_id"] is not None and row["audio_id"] not in allowed_ids for row in rows):
            raise ServiceError(403, "Operation target is outside the frozen Agent scope", "agent.scope_violation")
        expanded.extend(rows)

    if not expanded:
        raise ServiceError(400, "Operation plan is empty", "agent.operation_empty")
    if len(expanded) > MAX_PLAN_ITEMS:
        raise ServiceError(400, "Operation plan is too large", "agent.operation_too_large", {"max": MAX_PLAN_ITEMS})
    target_ids = sorted({int(row["audio_id"]) for row in expanded if row["audio_id"] is not None})
    sources = sorted(set(map(tuple, source_revisions or [])))
    metadata = source_metadata or []
    Evidence(sources, metadata).require_current(session, allowed_ids)
    fingerprint = _fingerprint(expanded, target_ids, sources, metadata)
    plan = AgentOperationPlan(
        run_id=run_id,
        target_audio_ids_json=_json(target_ids),
        fingerprint=fingerprint,
        source_metadata_json=_json(metadata),
        summary=f"{len(expanded)} 项低风险资料库变更，涉及 {len(target_ids)} 条音频",
    )
    session.add(plan)
    session.flush()
    for aid, rid in sources:
        session.add(AgentPlanSource(plan_id=plan.id, audio_id=aid, revision_id=rid))
    for index, row in enumerate(expanded):
        session.add(
            AgentOperationItem(
                plan_id=int(plan.id),
                item_index=index,
                tool_name=row["tool_name"],
                audio_id=row["audio_id"],
                before_json=_json(row["before"]),
                after_json=_json(row["after"]),
            )
        )
    _audit(session, int(plan.id), "proposed", {"fingerprint": fingerprint, "item_count": len(expanded), "target_audio_ids": target_ids, "source_revisions": sources})
    session.flush()
    return get_plan(session, int(plan.id))


def _serialize_item(row: AgentOperationItem) -> dict[str, Any]:
    return {
        **row.model_dump(exclude={"before_json", "after_json"}),
        "before": _loads(row.before_json),
        "after": _loads(row.after_json),
    }


def _plans(session: Session, plans) -> dict[int, dict]:
    by_id = {
        plan.id: {
            **plan.model_dump(exclude={"target_audio_ids_json", "source_metadata_json"}),
            "target_audio_ids": _loads(plan.target_audio_ids_json),
            "source_revisions": [],
            "items": [],
        } for plan in plans
    }
    if by_id:
        for source in session.exec(
            select(AgentPlanSource).where(AgentPlanSource.plan_id.in_(id_values(by_id)))
            .order_by(AgentPlanSource.audio_id, AgentPlanSource.revision_id)
        ):
            by_id[source.plan_id]["source_revisions"].append({
                "audio_id": source.audio_id, "revision_id": source.revision_id,
            })
        for item in session.exec(
            select(AgentOperationItem).where(AgentOperationItem.plan_id.in_(id_values(by_id)))
            .order_by(AgentOperationItem.item_index)
        ):
            by_id[item.plan_id]["items"].append(_serialize_item(item))
    return by_id


def get_plan(session: Session, plan_id: int) -> dict[str, Any]:
    plan = session.get(AgentOperationPlan, plan_id)
    if not plan:
        raise ServiceError(404, "Agent operation plan not found", "agent.operation_plan_not_found")
    return _plans(session, [plan])[plan_id]


def get_plans_for_runs(session: Session, run_ids: list[int]) -> dict[int, dict]:
    plans = session.exec(select(AgentOperationPlan).where(AgentOperationPlan.run_id.in_(id_values(run_ids))))
    return {plan["run_id"]: plan for plan in _plans(session, plans).values()}


def get_plan_for_run(session: Session, run_id: int) -> dict[str, Any] | None:
    return get_plans_for_runs(session, [run_id]).get(run_id)


def _current_before(session: Session, item: AgentOperationItem, playlists: _PlaylistState, tags: TagState,
                    uploads: _TranscriptionState, targets: dict[int, AudioItem]) -> dict[str, Any]:
    before = _loads(item.before_json)
    after = _loads(item.after_json)
    if item.tool_name == "update_metadata":
        audio = targets[int(item.audio_id)]
        return {name: getattr(audio, name) for name in after}
    if item.tool_name == "accept_tags":
        return tags.before(int(item.audio_id), before["tag_name"])
    if item.tool_name == "add_to_playlist":
        return playlists.before(before["playlist_id"], int(item.audio_id))
    if item.tool_name == "create_saved_view":
        query = SavedViewQuery.model_validate(after["query"])
        if resolve_saved_view_query(session, query)["invalid_references"]:
            raise ServiceError(409, "Saved view references changed", "agent.operation_target_stale")
        exists = session.exec(select(SavedView.id).where(func.lower(SavedView.name) == before["name"].lower())).first() is not None
        return {"name": before["name"], "exists": exists}
    if item.tool_name == "queue_transcription":
        return uploads.before(int(item.audio_id))
    raise ServiceError(400, "Unsupported operation item", "agent.operation_restricted")


def _apply_item(session: Session, item: AgentOperationItem, asr_payload: dict[str, Any] | None,
                playlists: _PlaylistState, uploads: _TranscriptionState, targets: dict[int, AudioItem]) -> None:
    after = _loads(item.after_json)
    if item.tool_name == "update_metadata":
        audio = targets[int(item.audio_id)]
        for name, value in after.items():
            setattr(audio, name, value)
        audio.updated_at = now_iso()
    elif item.tool_name == "add_to_playlist":
        if _loads(item.before_json).get("present"):
            return
        playlist_id = int(after["playlist_id"])
        session.add(PlaylistItem(playlist_id=playlist_id, audio_id=int(item.audio_id),
                                 order_index=playlists.next_order[playlist_id]))
        playlists.next_order[playlist_id] += 1
    elif item.tool_name == "create_saved_view":
        query = SavedViewQuery.model_validate(after["query"])
        max_order = session.exec(select(func.max(SavedView.sort_order))).one()
        session.add(SavedView(name=normalize_view_name(after["name"]), query_json=encode_saved_view_query(query), schema_version=query.schema_version, sort_order=0 if max_order is None else int(max_order) + 1))
    elif item.tool_name == "queue_transcription":
        if asr_payload is None:
            raise ServiceError(409, "ASR configuration is unavailable", "agent.operation_asr_unavailable")
        uploads.stage(session, int(item.audio_id), asr_payload, after["upload_digest"])
    else:
        raise ServiceError(400, "Unsupported operation item", "agent.operation_restricted")


def _claim_plan(
    session: Session, plan_id: int, *, fingerprint: str | None = None,
) -> AgentOperationPlan:
    # The first statement takes the SQLite writer lock. Keep it until the
    # decision, mutations and audit records have committed together.
    statement = update(AgentOperationPlan).where(
        AgentOperationPlan.id == plan_id,
        AgentOperationPlan.status == "awaiting_approval",
    )
    timestamp = now_iso()
    if fingerprint is None:
        statement = statement.values(status="rejected", updated_at=timestamp)
    else:
        statement = statement.where(AgentOperationPlan.fingerprint == fingerprint).values(
            status="executing", approved_at=timestamp, updated_at=timestamp,
        )
    claimed = session.execute(statement.execution_options(synchronize_session=False))
    session.expire_all()
    plan = session.get(AgentOperationPlan, plan_id)
    if not plan:
        raise ServiceError(404, "Agent operation plan not found", "agent.operation_plan_not_found")
    if claimed.rowcount != 1:
        if fingerprint is None:
            raise ServiceError(409, "Operation plan is no longer awaiting approval", "agent.operation_not_pending")
        if plan.status != "awaiting_approval":
            raise ServiceError(409, "This operation approval has already been consumed", "agent.operation_approval_replayed")
        raise ServiceError(409, "Operation plan changed before approval", "agent.operation_fingerprint_mismatch")
    return plan


def approve_and_execute(session: Session, plan_id: int, fingerprint: str) -> dict[str, Any]:
    try:
        plan = _claim_plan(session, plan_id, fingerprint=fingerprint)
        items = list(session.exec(
            select(AgentOperationItem)
            .where(AgentOperationItem.plan_id == plan_id)
            .order_by(AgentOperationItem.item_index)
        ).all())
        sources = _plan_sources(session, plan_id)
        frozen = [{"tool_name": item.tool_name, "audio_id": item.audio_id,
                   "before": _loads(item.before_json), "after": _loads(item.after_json)} for item in items]
        metadata = _loads(plan.source_metadata_json)
        if _fingerprint(frozen, _loads(plan.target_audio_ids_json), sources, metadata) != fingerprint:
            raise ServiceError(409, "Preview must be regenerated", "agent.operation_target_stale")
        if any(item.tool_name == "create_saved_view" for item in items):
            _require_library_scope(session.get(AgentRun, plan.run_id))
        allowed = current_scope(session, plan.run_id)
        if not set(_loads(plan.target_audio_ids_json)) <= allowed:
            raise ServiceError(409, "Media changed since preview", "agent.operation_target_stale")
        Evidence(sources, metadata).require_current(session, allowed)
        playlists = _PlaylistState.load(session, {
            (item["before"]["playlist_id"], item["audio_id"]) for item in frozen
            if item["tool_name"] == "add_to_playlist"
        }, approving=True)
        pairs = [
            (item["audio_id"], item["after"]["tag_name"])
            for item in frozen if item["tool_name"] == "accept_tags"
        ]
        tags = TagState.load(session, pairs)
        uploads = _TranscriptionState.load(
            session, {int(item.audio_id) for item in items if item.tool_name == "queue_transcription"}
        )
        targets = _metadata_targets(session, {
            int(item.audio_id) for item in items if item.tool_name == "update_metadata"
        })
        stale = [item.item_index for item in items
                 if _current_before(session, item, playlists, tags, uploads, targets) != _loads(item.before_json)]
        if stale:
            raise ServiceError(409, "Operation plan is stale and must be regenerated", "agent.operation_target_stale", {"items": stale})
        needs_asr = any(item.tool_name == "queue_transcription" for item in items)
        asr_payload = validated_payload(session) if needs_asr else None
        if asr_payload and any(
            row["after"]["provider_revision"] != asr_payload["provider_revision"]
            or row["after"][key] != asr_payload["asr"][key]
            for row in frozen
            if row["tool_name"] == "queue_transcription"
            for key in ("endpoint", "model_name", "chunking_enabled")
        ):
            raise ServiceError(409, "Transcription destination changed", "agent.operation_target_stale")
    except ServiceError as error:
        if error.code == "agent.operation_target_stale":
            plan.status = "failed"
            plan.approved_at = None
            plan.error_message = error.detail
            _audit(session, plan_id, "stale", {"reason": error.code})
            session.commit()
        else:
            session.rollback()
        raise
    except Exception:
        session.rollback()
        raise

    _audit(session, plan_id, "approved", {"fingerprint": fingerprint})
    try:
        # A failed item rolls back all business changes without releasing the
        # claim to another approver between rollback and the failure audit.
        with session.begin_nested():
            tags.apply(session, pairs)
            for item in items:
                if item.tool_name != "accept_tags":
                    _apply_item(session, item, asr_payload, playlists, uploads, targets)
                item.status = "done"
                item.updated_at = now_iso()
                session.add(item)
            if targets:
                stage_index_refresh(session, targets)
    except Exception as error:
        plan.status = "failed"
        plan.error_message = error.detail if isinstance(error, ServiceError) else "Atomic operation plan failed"
        plan.updated_at = now_iso()
        _audit(session, plan_id, "failed", {"error": plan.error_message})
        session.commit()
        if isinstance(error, ServiceError):
            raise
        raise ServiceError(409, "Atomic operation plan failed", "agent.operation_failed") from error

    plan.status = "done"
    plan.executed_at = now_iso()
    plan.updated_at = plan.executed_at
    _audit(session, plan_id, "executed", {"item_count": len(items), "failure_policy": "atomic"})
    session.commit()
    return get_plan(session, plan_id)


def reject_plan(session: Session, plan_id: int) -> dict[str, Any]:
    try:
        _claim_plan(session, plan_id)
        _audit(session, plan_id, "rejected", {})
        session.commit()
    except Exception:
        session.rollback()
        raise
    return get_plan(session, plan_id)
