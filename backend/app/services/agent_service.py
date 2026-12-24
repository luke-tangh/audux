from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict

from sqlalchemy import delete, func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..db import id_values, reserve_writer
from ..models import (
    audio_title,
    AgentCitation,
    AgentConversation,
    AgentMessage,
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentRun,
    AgentRunStep,
    AgentScopeMember,
    AgentToolCall,
    AudioItem,
    Transcript,
    TranscriptSegment,
    now_iso,
)
from ..modules.agent.export import conversation_export
from ..modules.agent.scope import freeze_scope
from ..modules.agent.search import interrupt_search
from ..modules.jobs.inputs import provider_revision
from ..modules.retrieval.indexes import citation_matches, metadata_rows
from ..schemas import (
    AgentConversationCreate,
    AgentConversationUpdate,
    AgentRunCreate,
    AgentScope,
)
from ..task_runtime import request_cancel
from . import agent_operation_service, deletion_preview
from .audio_query import build_audio_items_stmt
from .errors import ServiceError
from .retrieval_service import ResolvedScope, explicit_titles, resolve_scope, scope_payload

UNCITED_ANSWER = "证据已变更或无法核实本次回答。请重新提问。"

ACTIVE_RUN_STATUSES = {"pending", "running", "cancel_requested"}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _scope_from_json(value: str) -> AgentScope:
    try:
        return AgentScope.model_validate(json.loads(value))
    except Exception as error:
        raise ServiceError(409, "Stored Agent scope is invalid", "agent.scope_invalid") from error


def _conversation(session: Session, conversation_id: int) -> AgentConversation:
    row = session.get(AgentConversation, conversation_id, populate_existing=True)
    if not row:
        raise ServiceError(404, "Agent conversation not found", "agent.conversation_not_found")
    return row


def _scope_revision(session: Session, scope: AgentScope, resolved: ResolvedScope | None) -> str:
    digest = hashlib.sha256(_json(scope_payload(scope)).encode())
    if resolved is None:
        digest.update(b"unavailable")
    else:
        digest.update(_json(resolved.label).encode())
        rows = select(AudioItem.id, AudioItem.public_id, AudioItem.media_version).where(
            AudioItem.id.in_(id_values(resolved.audio_ids))
        ).order_by(AudioItem.id)
        for member in session.exec(rows):
            digest.update(_json(tuple(member)).encode())
    return digest.hexdigest()


def _explicit_members(session: Session, scope: AgentScope, resolved: ResolvedScope | None) -> list[dict]:
    if resolved is None or scope.kind not in {"audio", "selection"}:
        return []
    rows = session.exec(
        select(AudioItem.id, AudioItem.title_user, AudioItem.title_original, AudioItem.file_name,
               AudioItem.media_version)
        .where(AudioItem.id.in_(id_values(resolved.audio_ids))).order_by(AudioItem.id)
    )
    return [
        {"audio_id": row.id, "title": audio_title(row),
         "media_version": row.media_version} for row in rows
    ]


def _scope_details(session: Session, scope: AgentScope, *, summary: bool, titles: dict | None = None) -> dict:
    resolved = None
    try:
        if summary and scope.kind == "library":
            stmt = build_audio_items_stmt(session=session)
            count = session.exec(select(func.count()).select_from(stmt.subquery())).one() if stmt is not None else 0
            label = "整个资料库"
        else:
            resolved = (resolve_scope(session, scope, titles=titles) if summary
                        else resolve_scope(session, scope))
            label, count = resolved.label, len(resolved.audio_ids)
        error = None
    except ServiceError as exc:
        label, count, error = "范围不可用", 0, exc.code
    result = {"scope_label": label, "scope_audio_count": count, "scope_error": error}
    if not summary:
        result["scope_revision"] = _scope_revision(session, scope, resolved)
        result["scope_members"] = _explicit_members(session, scope, resolved)
    return result


def _require_scope(actual: str, expected: str | None) -> None:
    if actual != expected:
        raise ServiceError(409, "Scope changed. Review it before sending.", "agent.scope_changed")


def _conversation_fields(row: AgentConversation, scope: AgentScope) -> dict:
    return {
        **row.model_dump(exclude={"scope_json", "confirmed_scope_revision"}),
        "scope": scope_payload(scope),
    }


def _serialize_conversation(session: Session, row: AgentConversation) -> dict:
    scope = _scope_from_json(row.scope_json)
    details = _scope_details(session, scope, summary=False)
    return {
        **_conversation_fields(row, scope),
        **details,
        "scope_review_required": row.confirmed_scope_revision != details["scope_revision"],
    }


def _history(session: Session, row: AgentConversation, *, before: int | None = None, limit: int | None = 50) -> dict:
    payload = _serialize_conversation(session, row)
    query = select(AgentMessage).where(AgentMessage.conversation_id == row.id).order_by(AgentMessage.id.desc())
    if before is not None:
        query = query.where(AgentMessage.id < before)
    if limit is not None:
        query = query.limit(limit + 1)
    messages = session.exec(query).all()
    if limit is not None:
        payload["has_older_messages"] = len(messages) > limit
        messages = messages[:limit]
    messages = list(reversed(messages))
    payload["messages"] = _messages(session, messages)
    run_query = select(AgentRun).where(AgentRun.conversation_id == row.id)
    if limit is not None:
        run_query = run_query.where(
            AgentRun.user_message_id.in_(id_values(m.id for m in messages if m.role == "user"))
            | AgentRun.id.in_(id_values(m.run_id for m in messages if m.run_id is not None))
        )
    runs = session.exec(run_query.order_by(AgentRun.id)).all()
    plans = agent_operation_service.get_plans_for_runs(session, [r.id for r in runs])
    payload["runs"] = [{**_serialize_run(run), "operation_plan": plans.get(run.id)} for run in runs]
    return payload


def _evidence(session: Session, citations) -> tuple:
    audio_ids = {c.audio_id for c in citations}
    # Publication also validates not-yet-persisted citations. Bind the actual pairs
    # in one parameter, not the Cartesian product of two independent ID sets.
    pairs = sorted({(c.run_id, c.audio_id) for c in citations})
    requested = func.json_each(json.dumps(pairs)).table_valued("value")
    scope = set(session.exec(
        select(AgentScopeMember.run_id, AgentScopeMember.audio_id)
        .select_from(requested)
        .join(AgentScopeMember,
              (AgentScopeMember.run_id == func.json_extract(requested.c.value, "$[0]"))
              & (AgentScopeMember.audio_id == func.json_extract(requested.c.value, "$[1]")))
        .join(AgentRun, AgentRun.id == AgentScopeMember.run_id)
        .join(AudioItem, AudioItem.id == AgentScopeMember.audio_id)
        .where(
            AudioItem.public_id == AgentScopeMember.public_id,
            AudioItem.media_version == AgentScopeMember.media_version,
        )
    ))
    audio = {a.id: a for a in session.exec(select(AudioItem).where(AudioItem.id.in_(id_values(audio_ids))))}
    revisions = {r.id: r for r in session.exec(
        select(Transcript.id, Transcript.is_current, Transcript.audio_id, Transcript.media_version)
        .where(Transcript.id.in_(id_values({c.transcript_id for c in citations if c.transcript_id})))
    )}
    segments = {s.id: s for s in session.exec(
        select(TranscriptSegment.id, TranscriptSegment.transcript_id,
               TranscriptSegment.start_seconds, TranscriptSegment.end_seconds)
        .where(TranscriptSegment.id.in_(id_values({c.segment_id for c in citations if c.segment_id})))
    )}
    return scope, audio, revisions, segments, metadata_rows(session, audio_ids)


def _valid_citation(session: Session, citation: AgentCitation, evidence=None) -> dict | None:
    scope, audios, revisions, segments, metadata = evidence or _evidence(session, [citation])
    if (citation.run_id, citation.audio_id) not in scope or not citation_matches(session, citation, metadata):
        return None
    audio = audios.get(citation.audio_id)
    if not audio:
        return None
    if citation.segment_id is not None and citation.transcript_id is None:
        return None
    if citation.segment_id is not None:
        if (
            citation.start_seconds is None
            or citation.end_seconds is None
            or not math.isfinite(citation.start_seconds)
            or not math.isfinite(citation.end_seconds)
            or citation.start_seconds < 0
            or citation.end_seconds <= citation.start_seconds
            or (
                audio.duration_seconds is not None
                and citation.end_seconds > audio.duration_seconds + 0.05
            )
        ):
            return None
    if citation.transcript_id is not None:
        revision = revisions.get(citation.transcript_id)
        if not revision or not revision.is_current or revision.audio_id != citation.audio_id or revision.media_version != audio.media_version:
            return None
        if citation.segment_id is not None:
            segment = segments.get(citation.segment_id)
            if (not segment or segment.transcript_id != revision.id
                    or not math.isfinite(segment.start_seconds) or not math.isfinite(segment.end_seconds)):
                return None
            if (
                citation.start_seconds is None
                or citation.end_seconds is None
                or abs(segment.start_seconds - citation.start_seconds) > 0.01
                or abs(segment.end_seconds - citation.end_seconds) > 0.01
            ):
                return None
    return {
        **citation.model_dump(exclude={"metadata_fields", "metadata_digest"}),
        "start_seconds": citation.start_seconds if citation.segment_id else None,
        "end_seconds": citation.end_seconds if citation.segment_id else None,
        "evidence_kind": "segment"
        if citation.segment_id
        else "text"
        if citation.transcript_id
        else "metadata",
        "audio_title": audio_title(audio),
        "media_version": audio.media_version,
    }


def _messages(session: Session, messages) -> list[dict]:
    citations = session.exec(
        select(AgentCitation).where(AgentCitation.message_id.in_(id_values(m.id for m in messages)))
        .order_by(AgentCitation.id)
    ).all()
    grouped = defaultdict(list)
    for citation in citations:
        grouped[citation.message_id].append(citation)
    evidence = _evidence(session, citations) if citations else None
    return [_serialize_message(session, message, grouped[message.id], evidence) for message in messages]


def _serialize_message(session: Session, message: AgentMessage, citations, evidence) -> dict:
    valid = [value for row in citations if (value := _valid_citation(session, row, evidence)) is not None]
    labels = set(re.findall(r"\[(C\d+)\]", message.content))
    if message.role == "assistant" and (
        len(valid) != len(citations) or labels != {row["label"] for row in valid}
    ):
        return {**message.model_dump(), "content": UNCITED_ANSWER, "citations": []}
    return {**message.model_dump(), "citations": valid}


def _serialize_run(run: AgentRun) -> dict:
    return {
        **run.model_dump(exclude={"scope_json", "provider_revision"}),
        "scope": json.loads(run.scope_json),
    }


def list_conversations(session: Session) -> list[dict]:
    with session.connection().begin_nested():
        rows = session.exec(select(AgentConversation).order_by(
            AgentConversation.updated_at.desc(), AgentConversation.id.desc()
        )).all()
        scopes = [_scope_from_json(row.scope_json) for row in rows]
        titles = explicit_titles(session, scopes)
        summaries = {}
        result = []
        for row, scope in zip(rows, scopes, strict=True):
            fields = _conversation_fields(row, scope)
            key = _json(fields["scope"])
            if key not in summaries:
                summaries[key] = _scope_details(session, scope, summary=True, titles=titles)
            result.append({**fields, **summaries[key]})
        return result


def preview_scope(session: Session, scope: AgentScope) -> dict:
    """Resolve explicit choices and the revision from the same read snapshot."""
    with session.connection().begin_nested():
        resolved = resolve_scope(session, scope)
        members = _explicit_members(session, scope, resolved)
        return {"scope_label": resolved.label, "scope_audio_count": len(resolved.audio_ids),
                "scope_revision": _scope_revision(session, scope, resolved), "members": members}


def _check_selection(session: Session, scope: AgentScope, expected: str | None) -> None:
    resolved = resolve_scope(session, scope)
    _require_scope(_scope_revision(session, scope, resolved), expected)


def create_conversation(session: Session, payload: AgentConversationCreate) -> dict:
    reserve_writer(session)
    _check_selection(session, payload.scope, payload.expected_scope_revision)
    title = " ".join((payload.title or "新会话").split()) or "新会话"
    row = AgentConversation(
        title=title, scope_json=_json(scope_payload(payload.scope)),
        confirmed_scope_revision=payload.expected_scope_revision,
    )
    session.add(row)
    session.flush()
    result = _serialize_conversation(session, row)
    session.commit()
    return result


def get_conversation(session: Session, conversation_id: int, before_message_id: int | None = None) -> dict:
    # Pin the label, members and revision to one SQLite snapshot.
    with session.connection().begin_nested():
        return _history(session, _conversation(session, conversation_id), before=before_message_id)


def update_conversation(session: Session, conversation_id: int, payload: AgentConversationUpdate) -> dict:
    reserve_writer(session)
    row = _conversation(session, conversation_id)
    active = session.exec(
        select(AgentRun)
        .where(AgentRun.conversation_id == conversation_id)
        .where(AgentRun.status.in_(ACTIVE_RUN_STATUSES))
    ).first()
    pending_plan = session.exec(
        select(AgentOperationPlan.id)
        .join(AgentRun, AgentRun.id == AgentOperationPlan.run_id)
        .where(AgentRun.conversation_id == conversation_id)
        .where(AgentOperationPlan.status == "awaiting_approval")
    ).first()
    if payload.scope is not None:
        if active or pending_plan is not None:
            raise ServiceError(409, "Cannot change scope while an Agent run is active", "agent.run_active")
        current = _scope_details(session, _scope_from_json(row.scope_json), summary=False)
        _require_scope(current["scope_revision"], payload.expected_scope_revision)
        _check_selection(session, payload.scope, payload.next_scope_revision)
        row.scope_json = _json(scope_payload(payload.scope))
        row.confirmed_scope_revision = payload.next_scope_revision
    if payload.title is not None:
        normalized_title = " ".join(payload.title.split())
        if not normalized_title:
            raise ServiceError(400, "Conversation title is required", "agent.title_required")
        row.title = normalized_title
    row.updated_at = now_iso()
    session.add(row)
    session.flush()
    result = _serialize_conversation(session, row)
    session.commit()
    return result


def create_run(session: Session, conversation_id: int, payload: AgentRunCreate) -> dict:
    reserve_writer(session)
    conversation = _conversation(session, conversation_id)
    pending_plan = session.exec(
        select(AgentOperationPlan.id)
        .join(AgentRun, AgentRun.id == AgentOperationPlan.run_id)
        .where(AgentRun.conversation_id == conversation_id)
        .where(AgentOperationPlan.status == "awaiting_approval")
    ).first()
    if pending_plan is not None:
        raise ServiceError(
            409,
            "Approve or reject the pending operation plan before starting another run",
            "agent.operation_plan_pending",
        )
    scope = _scope_from_json(conversation.scope_json)
    try:
        resolved = resolve_scope(session, scope)
    except ServiceError as exc:
        raise ServiceError(409, "Choose an available scope", "agent.scope_changed") from exc
    revision = _scope_revision(session, scope, resolved)
    _require_scope(revision, payload.expected_scope_revision)
    if not payload.confirm_scope_change:
        _require_scope(revision, conversation.confirmed_scope_revision)
    content = payload.content.strip()
    if not content:
        raise ServiceError(400, "Message content is required", "agent.message_required")

    message = AgentMessage(conversation_id=conversation_id, role="user", content=content)
    session.add(message)
    session.flush()
    run = AgentRun(
        conversation_id=conversation_id,
        user_message_id=int(message.id),
        provider_revision=provider_revision(session, "llm"),
        scope_json=_json(scope_payload(scope)),
    )
    session.add(run)
    conversation.confirmed_scope_revision = revision
    conversation.updated_at = now_iso()
    session.add(conversation)
    try:
        session.flush()
        freeze_scope(session, int(run.id), resolved.audio_ids)
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ServiceError(409, "An Agent run is already active", "agent.run_active") from error
    session.refresh(run)
    return _serialize_run(run)


def get_run_status(session: Session, run_id: int) -> dict:
    row = session.exec(
        select(AgentRun.id, AgentRun.conversation_id, AgentRun.status, AgentRun.updated_at)
        .where(AgentRun.id == run_id)
    ).first()
    if not row:
        raise ServiceError(404, "Agent run not found", "agent.run_not_found")
    return dict(row._mapping)


def search_audit(result: dict) -> dict:
    """Retain identifiers only. The message API checks evidence before exposing text."""
    return {
        "scope": {"kind": result["scope"]["kind"]},
        "retrieval_mode": result["retrieval_mode"],
        "items": [
            {key: item[key] for key in ("audio_id", "revision_id", "segment_id") if key in item}
            for item in result["items"]
        ],
    }


def _tool_call(row: AgentToolCall) -> dict:
    output = json.loads(row.output_json) if row.output_json else None
    if row.tool_name == "search_scope" and output is not None:
        output = search_audit(output)
    return {
        **row.model_dump(exclude={"arguments_json", "output_json"}),
        "arguments": json.loads(row.arguments_json),
        "output": output,
    }


def get_run(session: Session, run_id: int) -> dict:
    run = session.get(AgentRun, run_id)
    if not run:
        raise ServiceError(404, "Agent run not found", "agent.run_not_found")
    steps = session.exec(select(AgentRunStep).where(AgentRunStep.run_id == run_id).order_by(AgentRunStep.step_index)).all()
    calls = session.exec(select(AgentToolCall).where(AgentToolCall.run_id == run_id).order_by(AgentToolCall.id)).all()
    assistant = session.exec(
        select(AgentMessage)
        .where(AgentMessage.run_id == run_id)
        .where(AgentMessage.role == "assistant")
    ).first()
    return {
        **_serialize_run(run),
        "steps": [{**row.model_dump(exclude={"detail_json"}), "detail": json.loads(row.detail_json) if row.detail_json else None} for row in steps],
        "tool_calls": [_tool_call(row) for row in calls],
        "message": _messages(session, [assistant])[0] if assistant else None,
        "operation_plan": agent_operation_service.get_plan_for_run(session, run_id),
    }


def cancel_run(session: Session, run_id: int) -> dict:
    run, _ = request_cancel(session, AgentRun, run_id)
    if not run:
        raise ServiceError(404, "Agent run not found", "agent.run_not_found")
    session.commit()
    interrupt_search(session, run_id)
    session.refresh(run)
    return _serialize_run(run)


def delete_conversation(session: Session, conversation_id: int, expected_revision: str) -> dict:
    reserve_writer(session)
    _conversation(session, conversation_id)
    belongs = AgentRun.conversation_id == conversation_id
    if session.exec(select(AgentRun.id).where(belongs, AgentRun.status.in_(ACTIVE_RUN_STATUSES))).first():
        raise ServiceError(409, "Cancel the active Agent run before deleting this conversation", "agent.run_active")

    deletion_preview.check_revision(deletion_preview.conversation(session, conversation_id), expected_revision)
    runs = select(AgentRun.id).where(belongs)
    messages = select(AgentMessage.id).where(AgentMessage.conversation_id == conversation_id)
    plans = select(AgentOperationPlan.id).where(AgentOperationPlan.run_id.in_(runs))
    # Keep the ID sets in SQLite. Scope members and plan sources cascade.
    for model, predicate in (
        (AgentCitation, AgentCitation.message_id.in_(messages)),
        (AgentOperationAuditEvent, AgentOperationAuditEvent.plan_id.in_(plans)),
        (AgentOperationItem, AgentOperationItem.plan_id.in_(plans)),
        (AgentOperationPlan, AgentOperationPlan.run_id.in_(runs)),
        (AgentToolCall, AgentToolCall.run_id.in_(runs)),
        (AgentRunStep, AgentRunStep.run_id.in_(runs)),
        (AgentRun, belongs),
        (AgentMessage, AgentMessage.conversation_id == conversation_id),
        (AgentConversation, AgentConversation.id == conversation_id),
    ):
        session.execute(delete(model).where(predicate).execution_options(synchronize_session=False))
    session.commit()
    return {"ok": True}


def export_conversation(session: Session, conversation_id: int) -> dict:
    with session.connection().begin_nested():
        conversation = _history(session, _conversation(session, conversation_id), limit=None)
        return conversation_export(session, conversation)


def recover_interrupted_agent_runs(bind) -> int:
    with Session(bind) as session:
        rows = session.exec(select(AgentRun).where(AgentRun.status.in_(["running", "cancel_requested"]))).all()
        for row in rows:
            row.status = "canceled" if row.status == "cancel_requested" else "failed"
            row.error_message = None if row.status == "canceled" else "Agent run interrupted by backend restart"
            row.error_code = None if row.status == "canceled" else "agent.interrupted"
            row.finished_at = now_iso()
            row.updated_at = now_iso()
            session.add(row)
        if rows:
            session.commit()
        return len(rows)
