from __future__ import annotations

import difflib
import hashlib
import json
from collections import Counter
from typing import Any

from sqlalchemy import case, delete, func, insert
from sqlmodel import Session, select

from ..db import id_values
from ..models import (
    AITask,
    AudioItem,
    OrganizationAuditEvent,
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    Transcript,
    TranscriptChapter,
    TranscriptIssue,
    TranscriptSegment,
    now_iso,
)
from ..settings_reader import get_setting
from ..schemas import OrganizationRunApply, OrganizationRunCreate
from ..modules.retrieval.indexes import stage_index_refresh
from ..task_runtime import request_cancel, transition
from ..task_repository import request_task_cancel
from .errors import ServiceError
from .retrieval_service import resolve_scope, scope_payload
from .transcript_service import (
    _current_transcript,
    _revision_segments,
    create_transcript_revision,
)
from .tag_service import add_tags_to_audio_no_commit


STAGES = (
    "preflight",
    "transcribe",
    "validate",
    "review",
    "enrich",
    "apply",
    "reindex",
    "verify",
)
ACTIVE_STATUSES = {"pending", "running", "cancel_requested", "awaiting_review"}
TERMINAL_STATUSES = {"done", "partial", "failed", "canceled", "interrupted"}
DECIDABLE_STATUSES = {"pending"}
PROPOSAL_KINDS = {"correction", "tag", "description", "chapter"}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load_json(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _run(session: Session, run_id: int) -> OrganizationRun:
    row = session.get(OrganizationRun, run_id)
    if not row:
        raise ServiceError(404, "Organization run not found", "organization.run_not_found")
    return row


def _proposal(session: Session, proposal_id: int) -> OrganizationProposal:
    row = session.get(OrganizationProposal, proposal_id)
    if not row:
        raise ServiceError(404, "Organization proposal not found", "organization.proposal_not_found")
    return row


def _diff(original: Any, proposed: Any) -> list[dict]:
    before = str(original.get("text", "") if isinstance(original, dict) else original or "")
    after = str(proposed.get("text", "") if isinstance(proposed, dict) else proposed or "")
    return [
        {"op": tag, "before": before[i1:i2], "after": after[j1:j2]}
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after).get_opcodes()
        if tag != "equal"
    ]


def _serialize_proposal(row: OrganizationProposal, title: str | None) -> dict:
    original = _load_json(row.original_value_json, None)
    proposed = _load_json(row.proposed_value_json, None)
    return {
        **row.model_dump(
            exclude={"original_value_json", "proposed_value_json", "evidence_json"}
        ),
        "audio_title": title,
        "original_value": original,
        "proposed_value": proposed,
        "evidence": _load_json(row.evidence_json, []),
        "diff": _diff(original, proposed) if row.kind == "correction" else [],
    }


def _serialize_proposals(session: Session, rows) -> list[dict]:
    if not rows:
        return []
    titles = {
        audio_id: manual or original or filename
        for audio_id, manual, original, filename in session.exec(
            select(AudioItem.id, AudioItem.title_user, AudioItem.title_original, AudioItem.file_name)
            .where(AudioItem.id.in_(id_values({row.audio_id for row in rows})))
        )
    }
    return [_serialize_proposal(row, titles.get(row.audio_id)) for row in rows]


def _serialize_run(row: OrganizationRun) -> dict:
    return {
        **row.model_dump(exclude={"scope_json", "options_json"}),
        "scope": _load_json(row.scope_json, {}),
        "options": {k: v for k, v in _load_json(row.options_json, {}).items() if not k.startswith("_")},
    }


def _refresh_counts(session: Session, run: OrganizationRun) -> None:
    counts = dict(session.exec(
        select(OrganizationRunTarget.status, func.count())
        .where(OrganizationRunTarget.run_id == run.id).group_by(OrganizationRunTarget.status)
    ).all())
    run.target_count = sum(counts.values())
    run.processed_count = sum(counts.get(key, 0) for key in ("ready", "review", "done"))
    run.failed_count = sum(counts.get(key, 0) for key in ("failed", "blocked", "conflict"))
    run.pending_review_count = session.exec(
        select(func.count(OrganizationProposal.id))
        .where(OrganizationProposal.run_id == run.id, OrganizationProposal.status == "pending")
    ).one()
    run.updated_at = now_iso()
    session.add(run)


def generates(options: dict) -> bool:
    return any(options.get(f"generate_{kind}", True) for kind in ("corrections", "tags", "description", "chapters"))


def destinations(session: Session, options: dict) -> dict:
    result = {}
    if options.get("transcribe_missing"):
        external = get_setting(session, "asr.provider") == "external"
        result["asr"] = {
            "endpoint": get_setting(session, "asr.external.endpoint") if external else None,
            "model": get_setting(session, "asr.external.model_name") if external else None,
            "chunked": (get_setting(session, "asr.external.chunking_enabled") or "").strip().lower()
                       in {"true", "1", "yes", "on"},
        }
    if generates(options):
        result["llm"] = {"endpoint": get_setting(session, "llm.endpoint"),
                         "model": get_setting(session, "llm.model_name")}
    return result


def ensure_destination(session: Session, run: OrganizationRun, kind: str) -> None:
    options = _load_json(run.options_json, {})
    if options.get("_destinations", {}).get(kind) != destinations(session, options).get(kind):
        raise ServiceError(409, "Provider changed. Review destinations and start a new run.",
                           "organization.destination_changed")


def _preview(session: Session, audio_ids: list[int], options: dict, *, resume: bool = False) -> dict:
    if not audio_ids:
        raise ServiceError(400, "Organization run scope is empty", "organization.scope_empty")
    sources = session.exec(
        select(AudioItem.id, Transcript.id, func.count(TranscriptSegment.id))
        .outerjoin(Transcript, (Transcript.audio_id == AudioItem.id) & Transcript.is_current.is_(True))
        .outerjoin(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
        .where(AudioItem.id.in_(id_values(audio_ids))).group_by(AudioItem.id, Transcript.id)
        .order_by(AudioItem.id)
    ).all()
    missing = [aid for aid, rid, _ in sources if rid is None]
    uploads = missing if options.get("transcribe_missing") and not resume else []
    generation = generates(options) and not resume
    llm_targets = [aid for aid, _, count in sources if count] + uploads if generation else []
    public_options = {k: v for k, v in options.items() if not k.startswith("_")}
    providers = {} if resume else destinations(session, public_options)
    frozen = _json([list(map(tuple, sources)), public_options, providers, resume])
    return {
        "target_ids": audio_ids, "asr_ids": uploads, "llm_ids": llm_targets, "providers": providers,
        "text_only": sum(1 for _, rid, count in sources if rid and not count),
        "character_limit": 12000 * len(llm_targets), "resume_review": resume,
        "fingerprint": hashlib.sha256(frozen.encode()).hexdigest(),
    }


def preview_run(session: Session, payload: OrganizationRunCreate) -> dict:
    return _preview(session, sorted(resolve_scope(session, payload.scope).audio_ids), payload.options.model_dump())


def preview_retry(session: Session, run_id: int) -> dict:
    run = _run(session, run_id)
    ids = list(session.exec(select(OrganizationRunTarget.audio_id)
                            .where(OrganizationRunTarget.run_id == run_id).order_by(OrganizationRunTarget.id)))
    return _preview(session, ids, _load_json(run.options_json, {}),
                    resume=run.status == "canceled" and run.current_stage in {"review", "verify"})


def _check_preview(preview: dict, fingerprint: str) -> None:
    if preview["fingerprint"] != fingerprint:
        raise ServiceError(409, "Targets or providers changed. Preview again.", "organization.destination_changed")


def create_run(session: Session, payload: OrganizationRunCreate, *, overview: bool = False) -> dict:
    resolved = resolve_scope(session, payload.scope)
    audio_ids = sorted(resolved.audio_ids)
    if not audio_ids:
        raise ServiceError(400, "Organization run scope is empty", "organization.scope_empty")

    options = payload.options.model_dump()
    options["_destinations"] = destinations(session, options)
    row = OrganizationRun(
        scope_json=_json(scope_payload(payload.scope)),
        options_json=_json(options),
        target_count=len(audio_ids),
    )
    session.add(row)
    session.flush()
    if row.id is None:
        raise ServiceError(500, "Failed to create organization run")

    # Recheck under the writer lock so a concurrent edit cannot alter the approved scope.
    if payload.preview_fingerprint:
        try:
            preview = _preview(session, audio_ids, options)
            _check_preview(preview, payload.preview_fingerprint)
            if preview["providers"] != options["_destinations"]:
                raise ServiceError(409, "Provider changed. Preview again.", "organization.destination_changed")
        except ServiceError:
            session.rollback()
            raise

    current_by_audio = dict(session.exec(
        select(Transcript.audio_id, Transcript.id)
        .where(Transcript.audio_id.in_(id_values(audio_ids)))
        .where(Transcript.is_current.is_(True))
    ).all())
    session.execute(
        insert(OrganizationRunTarget),
        [{"run_id": row.id, "audio_id": audio_id, "source_transcript_id": current_by_audio.get(audio_id)}
         for audio_id in audio_ids],
        execution_options={"render_nulls": True},
    )
    for index, stage in enumerate(STAGES):
        session.add(
            OrganizationRunStep(
                run_id=row.id,
                stage=stage,
                step_index=index,
            )
        )
    session.add(
        OrganizationAuditEvent(
            run_id=row.id,
            event_type="run.created",
            detail_json=_json({"target_audio_ids": audio_ids, "scope": scope_payload(payload.scope)}),
        )
    )
    session.commit()
    session.refresh(row)
    return get_run(session, row.id, overview=overview)


def list_runs(session: Session, limit: int = 50, offset: int = 0) -> list[dict]:
    rows = session.exec(
        select(OrganizationRun).order_by(OrganizationRun.updated_at.desc(), OrganizationRun.id.desc()).offset(offset).limit(limit)
    ).all()
    return [_serialize_run(row) for row in rows]


def get_run_status(session: Session, run_id: int) -> dict:
    row = _run(session, run_id)
    steps = session.exec(
        select(OrganizationRunStep)
        .where(OrganizationRunStep.run_id == run_id)
        .order_by(OrganizationRunStep.step_index)
    ).all()
    return {
        **_serialize_run(row),
        "steps": [
            {
                **step.model_dump(exclude={"detail_json"}),
                "detail": _load_json(step.detail_json, None),
            }
            for step in steps
        ],
    }


def _proposals(run_id: int):
    return (
        select(OrganizationProposal)
        .where(OrganizationProposal.run_id == run_id)
        .order_by(OrganizationProposal.audio_id, OrganizationProposal.kind, OrganizationProposal.id)
    )


def list_proposals(session: Session, run_id: int, limit: int, offset: int) -> dict:
    _run(session, run_id)
    total = session.exec(
        select(func.count(OrganizationProposal.id)).where(OrganizationProposal.run_id == run_id)
    ).one()
    rows = session.exec(_proposals(run_id).offset(offset).limit(limit)).all()
    return {"items": _serialize_proposals(session, rows), "total": total,
            "limit": limit, "offset": offset}


def get_run(session: Session, run_id: int, *, overview: bool = False) -> dict:
    data = get_run_status(session, run_id)
    # The UI needs failed targets and the first review page. Preserve the
    # complete detail and audit format for explicit full-detail requests.
    targets = (
        select(OrganizationRunTarget, AudioItem.title_user, AudioItem.title_original, AudioItem.file_name)
        .outerjoin(AudioItem, AudioItem.id == OrganizationRunTarget.audio_id)
        .where(OrganizationRunTarget.run_id == run_id).order_by(OrganizationRunTarget.id)
    )
    if overview:
        targets = targets.where(OrganizationRunTarget.error_message.is_not(None))
    data["targets"] = [
        {**target.model_dump(), "title": title or original or filename or f"Audio #{target.audio_id}"}
        for target, title, original, filename in session.exec(targets)
    ]
    if overview:
        data["proposals"] = list_proposals(session, run_id, 50, 0)["items"]
        data["proposal_counts"] = dict(session.exec(
            select(OrganizationProposal.status, func.count())
            .where(OrganizationProposal.run_id == run_id).group_by(OrganizationProposal.status)
        ).all())
        return data

    proposals = session.exec(_proposals(run_id)).all()
    audit_events = session.exec(
        select(OrganizationAuditEvent)
        .where(OrganizationAuditEvent.run_id == run_id)
        .order_by(OrganizationAuditEvent.id)
    ).all()
    return {
        **data,
        "proposals": _serialize_proposals(session, proposals),
        "proposal_counts": dict(Counter(proposal.status for proposal in proposals)),
        "audit_events": [
            {
                **event.model_dump(exclude={"detail_json"}),
                "detail": _load_json(event.detail_json, None),
            }
            for event in audit_events
        ],
    }


def set_stage(
    session: Session,
    run: OrganizationRun,
    stage: str,
    status: str,
    *,
    processed_count: int = 0,
    failed_count: int = 0,
    detail: dict | None = None,
) -> None:
    step = session.exec(
        select(OrganizationRunStep)
        .where(OrganizationRunStep.run_id == run.id)
        .where(OrganizationRunStep.stage == stage)
    ).one()
    timestamp = now_iso()
    step.status = status
    step.processed_count = processed_count
    step.failed_count = failed_count
    step.detail_json = _json(detail) if detail is not None else step.detail_json
    if status == "running" and step.started_at is None:
        step.started_at = timestamp
    if status in {"done", "failed", "canceled", "skipped"}:
        step.finished_at = timestamp
    step.updated_at = timestamp
    run.current_stage = stage
    run.updated_at = timestamp
    session.add_all([step, run])


def add_proposal(
    session: Session,
    *,
    run_id: int,
    audio_id: int,
    source_transcript_id: int | None,
    source_segment_id: int | None,
    kind: str,
    original_value: Any,
    proposed_value: Any,
    evidence: list[dict],
    rationale: str | None = None,
    confidence: str = "unknown",
) -> OrganizationProposal | None:
    if kind not in PROPOSAL_KINDS:
        raise ValueError(f"Unsupported organization proposal kind: {kind}")
    stable = _json(
        {
            "audio_id": audio_id,
            "source_transcript_id": source_transcript_id,
            "source_segment_id": source_segment_id,
            "kind": kind,
            "original": original_value,
            "proposed": proposed_value,
        }
    )
    dedupe_key = hashlib.sha256(stable.encode("utf-8")).hexdigest()
    existing = session.exec(
        select(OrganizationProposal)
        .where(OrganizationProposal.run_id == run_id)
        .where(OrganizationProposal.dedupe_key == dedupe_key)
    ).first()
    if existing is not None:
        return None
    row = OrganizationProposal(
        run_id=run_id,
        audio_id=audio_id,
        source_transcript_id=source_transcript_id,
        source_segment_id=source_segment_id,
        kind=kind,
        dedupe_key=dedupe_key,
        original_value_json=_json(original_value),
        proposed_value_json=_json(proposed_value),
        evidence_json=_json(evidence),
        rationale=(rationale or "")[:1000] or None,
        confidence=confidence if confidence in {"high", "medium", "low", "unknown"} else "unknown",
    )
    session.add(row)
    session.flush()
    return row


def has_review_items(session: Session, run: OrganizationRun) -> bool:
    return bool(run.pending_review_count) or session.exec(
        select(OrganizationProposal.id)
        .where(OrganizationProposal.run_id == run.id, OrganizationProposal.status == "accepted")
        .limit(1)
    ).first() is not None


def finish_empty_review(session: Session, run: OrganizationRun) -> None:
    _refresh_counts(session, run)
    if run.status not in {"pending", "awaiting_review"} or has_review_items(session, run):
        return
    set_stage(session, run, "review", "done")
    for stage in ("apply", "reindex"):
        step = session.exec(select(OrganizationRunStep).where(
            OrganizationRunStep.run_id == run.id, OrganizationRunStep.stage == stage
        )).one()
        if step.status != "done":
            set_stage(session, run, stage, "skipped")
    set_stage(session, run, "verify", "done")
    run.status = "partial" if run.failed_count else "done"
    run.finished_at = now_iso()
    session.add(run)


def _claim_review(session: Session, run_id: int) -> OrganizationRun:
    if not transition(session, OrganizationRun, run_id, ("pending", "awaiting_review")):
        _run(session, run_id)
        raise ServiceError(409, "Run is not open for review", "organization.review_closed")
    return session.get(OrganizationRun, run_id, populate_existing=True)


def decide_proposal(session: Session, proposal_id: int, payload) -> dict:
    row = _proposal(session, proposal_id)
    run = _claim_review(session, row.run_id)
    session.refresh(row)
    if row.status not in DECIDABLE_STATUSES:
        raise ServiceError(409, "Proposal is no longer pending", "organization.proposal_not_pending")

    current = _current_transcript(session, row.audio_id)
    if row.source_transcript_id is not None and (
        current is None or current.id != row.source_transcript_id
    ):
        row.status = "stale"
        row.updated_at = now_iso()
        session.add(row)
        finish_empty_review(session, run)
        session.commit()
        raise ServiceError(409, "Proposal source revision is stale", "organization.proposal_stale")

    if payload.decision == "accepted" and payload.edited_value is not None:
        row.proposed_value_json = _json(payload.edited_value)
    if payload.decision == "accepted":
        _validate_accepted_value(row)
    row.status = payload.decision
    row.decision_note = payload.note.strip() if payload.note else None
    row.decided_at = now_iso()
    row.updated_at = row.decided_at
    session.add(row)
    session.add(
        OrganizationAuditEvent(
            run_id=row.run_id,
            proposal_id=row.id,
            audio_id=row.audio_id,
            event_type=f"proposal.{payload.decision}",
            detail_json=_json({"kind": row.kind, "edited": payload.edited_value is not None}),
        )
    )
    finish_empty_review(session, run)
    session.commit()
    session.refresh(row)
    return _serialize_proposals(session, [row])[0]


def _validate_accepted_value(proposal: OrganizationProposal) -> dict:
    value = _load_json(proposal.proposed_value_json, None)
    if not isinstance(value, dict):
        raise ServiceError(400, "Accepted proposal value is invalid", "organization.proposal_invalid")
    if proposal.kind == "correction" and not str(value.get("text") or "").strip():
        raise ServiceError(400, "Correction text is required", "organization.correction_empty")
    if proposal.kind == "tag" and not str(value.get("name") or "").strip():
        raise ServiceError(400, "Tag name is required", "organization.tag_empty")
    if proposal.kind == "description" and not str(value.get("text") or "").strip():
        raise ServiceError(400, "Description is required", "organization.description_empty")
    if proposal.kind == "chapter":
        if not str(value.get("title") or "").strip():
            raise ServiceError(400, "Chapter title is required", "organization.chapter_title_empty")
        if not isinstance(value.get("start_seconds"), (int, float)) or not isinstance(
            value.get("end_seconds"), (int, float)
        ) or value["end_seconds"] <= value["start_seconds"]:
            raise ServiceError(400, "Chapter time range is invalid", "organization.chapter_bounds_invalid")
    return value


def apply_run(session: Session, run_id: int, payload: OrganizationRunApply, *, overview: bool = False) -> dict:
    run = _claim_review(session, run_id)
    categories = set(payload.categories)
    accepted = list(
        session.exec(
            select(OrganizationProposal)
            .where(OrganizationProposal.run_id == run_id)
            .where(OrganizationProposal.status == "accepted")
            .where(OrganizationProposal.kind.in_(categories))
            .order_by(OrganizationProposal.audio_id, OrganizationProposal.id)
        ).all()
    )
    if not accepted:
        raise ServiceError(400, "No accepted proposals are ready to apply", "organization.nothing_to_apply")

    set_stage(session, run, "apply", "running")
    run.status = "running"
    session.flush()
    applied = 0
    try:
        by_audio: dict[int, list[OrganizationProposal]] = {}
        for proposal in accepted:
            by_audio.setdefault(proposal.audio_id, []).append(proposal)

        for audio_id, proposals in by_audio.items():
            audio = session.get(AudioItem, audio_id)
            if not audio:
                raise ServiceError(404, f"Audio {audio_id} no longer exists", "organization.audio_not_found")
            current = _current_transcript(session, audio_id)
            for proposal in proposals:
                if proposal.kind == "description":
                    before = _load_json(proposal.original_value_json, None)
                    # An older proposal without a snapshot may only fill an empty field.
                    expected = before.get("text") if isinstance(before, dict) else None
                    if audio.description_user != expected:
                        raise ServiceError(409, "Description changed. No changes applied. Review a new run.",
                                           "organization.description_conflict", {"audio_id": audio_id})
                if proposal.source_transcript_id is not None and (
                    current is None or current.id != proposal.source_transcript_id
                ):
                    raise ServiceError(409, "Transcript changed before apply", "organization.revision_conflict")

            values = {int(proposal.id): _validate_accepted_value(proposal) for proposal in proposals}
            corrections = [proposal for proposal in proposals if proposal.kind == "correction"]
            applied_revision = current
            if corrections:
                if current is None:
                    raise ServiceError(409, "Correction source transcript is missing", "organization.revision_conflict")
                segments = _revision_segments(session, int(current.id))
                by_segment = {int(segment.id): segment for segment in segments if segment.id is not None}
                replacements: dict[int, str] = {}
                for proposal in corrections:
                    if proposal.source_segment_id not in by_segment:
                        raise ServiceError(409, "Correction segment is stale", "organization.segment_conflict")
                    replacements[int(proposal.source_segment_id)] = str(values[int(proposal.id)]["text"]).strip()
                revision_segments = [
                    {
                        "segment_index": segment.segment_index,
                        "start_seconds": segment.start_seconds,
                        "end_seconds": segment.end_seconds,
                        "text": replacements.get(int(segment.id), segment.text),
                    }
                    for segment in segments
                ]
                applied_revision = create_transcript_revision(
                    session,
                    audio,
                    language=current.language,
                    full_text="\n".join(item["text"] for item in revision_segments),
                    model_name=current.model_name,
                    provider_name=current.provider_name,
                    source_type="agent",
                    task_config_summary=_load_json(current.task_config_json, None),
                    glossary_version=current.glossary_version,
                    quality_metrics=_load_json(current.quality_metrics_json, None),
                    segments=revision_segments,
                    expected_updated_at=current.updated_at,
                )

            for proposal in proposals:
                value = values[int(proposal.id)]
                if proposal.kind == "tag":
                    name = " ".join(str(value["name"]).split())[:80]
                    add_tags_to_audio_no_commit(session, audio_id, [name], "agent")
                elif proposal.kind == "description":
                    audio.description_user = str(value["text"]).strip()[:4000]
                    audio.updated_at = now_iso()
                    session.add(audio)
                elif proposal.kind == "chapter":
                    if applied_revision is None or applied_revision.id is None:
                        raise ServiceError(409, "Chapter source transcript is missing", "organization.revision_conflict")
                    if (
                        audio.duration_seconds is not None
                        and float(value["end_seconds"]) > audio.duration_seconds + 0.05
                    ):
                        raise ServiceError(
                            400,
                            "Chapter exceeds audio duration",
                            "organization.chapter_bounds_invalid",
                        )
                    next_index = len(
                        session.exec(
                            select(TranscriptChapter).where(
                                TranscriptChapter.transcript_id == applied_revision.id
                            )
                        ).all()
                    )
                    session.add(
                        TranscriptChapter(
                            transcript_id=applied_revision.id,
                            chapter_index=next_index,
                            title=str(value["title"]).strip()[:200],
                            start_seconds=float(value["start_seconds"]),
                            end_seconds=float(value["end_seconds"]),
                            source_type="agent",
                        )
                    )
                proposal.status = "applied"
                proposal.applied_at = now_iso()
                proposal.updated_at = proposal.applied_at
                session.add(proposal)
                session.add(
                    OrganizationAuditEvent(
                        run_id=run_id,
                        proposal_id=proposal.id,
                        audio_id=audio_id,
                        event_type="proposal.applied",
                        detail_json=_json(
                            {
                                "kind": proposal.kind,
                                "source_transcript_id": proposal.source_transcript_id,
                                "result_transcript_id": applied_revision.id if applied_revision else None,
                            }
                        ),
                    )
                )
                applied += 1
            stage_index_refresh(session, audio_id)

        set_stage(session, run, "apply", "done", processed_count=applied)
        set_stage(session, run, "reindex", "done", processed_count=len(by_audio))
        verification = {
            "open": 0,
            "resolved": 0,
        }
        issue_counts = session.exec(
            select(TranscriptIssue.status, func.count())
            .join(Transcript, Transcript.id == TranscriptIssue.transcript_id)
            .where(Transcript.is_current.is_(True), Transcript.audio_id.in_(id_values(by_audio)))
            .group_by(TranscriptIssue.status)
        )
        for issue_status, count in issue_counts:
            verification["open" if issue_status == "open" else "resolved"] += count
        set_stage(
            session,
            run,
            "verify",
            "done",
            processed_count=len(by_audio),
            detail=verification,
        )
        _refresh_counts(session, run)
        remaining = has_review_items(session, run)
        run.status = "awaiting_review" if remaining else ("partial" if run.failed_count else "done")
        if remaining:
            run.current_stage = "review"
        else:
            run.finished_at = now_iso()
        run.updated_at = now_iso()
        session.add(run)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return get_run(session, run_id, overview=overview)


def cancel_run(session: Session, run_id: int, *, overview: bool = False) -> dict:
    _, changed = request_cancel(session, OrganizationRun, run_id, review=True)
    if not changed:
        session.rollback()
        return get_run(session, run_id, overview=overview)
    # Consider only owned jobs still active and references from other live runs.
    # A malformed historical audit record must not prevent cancellation.
    events = OrganizationAuditEvent
    details = case((func.json_valid(events.detail_json), events.detail_json), else_="{}")
    task_ref = func.json_extract(details, "$.task_id")
    attached = events.event_type == "transcription.attached"
    owned = select(task_ref).where(
        attached, events.run_id == run_id, func.json_extract(details, "$.owned") == 1,
    )
    shared = (
        select(task_ref)
        .join(OrganizationRun, OrganizationRun.id == events.run_id)
        .where(attached, events.run_id != run_id, OrganizationRun.status.not_in(TERMINAL_STATUSES),
               task_ref.is_not(None))
    )
    cancelable_task_ids = session.exec(
        select(AITask.id)
        .where(AITask.task_type == "transcribe", AITask.status.in_(["pending", "running"]),
               AITask.id.in_(owned), AITask.id.not_in(shared))
    ).all()
    for task_id in cancelable_task_ids:
        request_task_cancel(session, task_id)
    session.commit()
    return get_run(session, run_id, overview=overview)


def retry_run(session: Session, run_id: int, *, overview: bool = False, fingerprint: str | None = None) -> dict:
    if not transition(session, OrganizationRun, run_id, ("failed", "canceled", "interrupted")):
        session.rollback()
        _run(session, run_id)
        raise ServiceError(400, "Only failed, canceled or interrupted runs can be retried")
    session.expire_all()
    run = _run(session, run_id)
    preview = preview_retry(session, run_id)
    if fingerprint:
        _check_preview(preview, fingerprint)
    run.error_message = run.error_code = run.finished_at = None
    if preview["resume_review"]:
        run.status = "awaiting_review"
        run.current_stage = "review"
        finish_empty_review(session, run)
    else:
        options = _load_json(run.options_json, {})
        if options.get("_destinations") != preview["providers"]:
            raise ServiceError(409, "Provider changed. Start a new run.", "organization.destination_changed")
        run.status = "pending"
        run.current_stage = "preflight"
    session.commit()
    return get_run(session, run_id, overview=overview)


def delete_run(session: Session, run_id: int, *, confirm: bool) -> dict:
    if not confirm:
        raise ServiceError(400, "Confirm deletion of organization history")
    if not transition(session, OrganizationRun, run_id, tuple(TERMINAL_STATUSES)):
        _run(session, run_id)
        raise ServiceError(409, "Finish or cancel the run before deleting history", "organization.run_active")
    for model in (OrganizationAuditEvent, OrganizationProposal, OrganizationRunStep, OrganizationRunTarget):
        session.execute(delete(model).where(model.run_id == run_id))
    session.execute(delete(OrganizationRun).where(OrganizationRun.id == run_id))
    session.commit()
    return {"ok": True}


def recover_interrupted_runs(bind) -> int:
    with Session(bind) as session:
        rows = session.exec(
            select(OrganizationRun).where(
                OrganizationRun.status.in_(["running", "cancel_requested"])
            )
        ).all()
        for row in rows:
            row.status = "canceled" if row.status == "cancel_requested" else "interrupted"
            row.error_message = None if row.status == "canceled" else "Organization run interrupted by backend restart"
            row.error_code = None if row.status == "canceled" else "organization.interrupted"
            row.finished_at = now_iso()
            row.updated_at = now_iso()
            session.add(row)
        # Also reconcile stale reviews left behind by earlier releases.
        for waiting in session.exec(select(OrganizationRun).where(OrganizationRun.status == "awaiting_review")):
            finish_empty_review(session, waiting)
        session.commit()
        return len(rows)
