from __future__ import annotations

import difflib
import hashlib
from collections import Counter
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, insert, update
from sqlmodel import Session, select

from ..db import id_values, reserve_writer
from ..models import (
    audio_title,
    AITask,
    AudioItem,
    OrganizationAuditEvent,
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    OrganizationTask,
    Transcript,
    TranscriptChapter,
    TranscriptIssue,
    TranscriptSegment,
    now_iso,
)
from ..modules.library.media import verified_digest
from ..modules.library.membership import find_tag
from ..modules.organization.review import (
    _json,
    _refresh_counts,
    can_retry,
    close_finished_steps,
    complete_review,
    finish_empty_review,
    has_review_items,
    run_attempt,
    set_stage,
)
from ..modules.organization.values import proposal_value
from ..modules.retrieval.indexes import stage_index_refresh
from ..modules.transcript.admission import preview_file
from ..modules.transcript.revisions import _current_transcript, _revision_segments
from ..schemas import OrganizationRunApply, OrganizationRunCreate
from ..settings_reader import ProviderSettings, get_setting
from ..modules.jobs import confirmations
from ..task_repository import request_task_cancel
from ..task_runtime import request_cancel, transition
from . import deletion_preview
from .task_state import parse_task_json
from .errors import ServiceError
from .media_paths import configured_media_roots, resolve_in_roots
from .retrieval_service import resolve_scope, scope_payload
from .tag_service import add_tags_to_audio_no_commit
from .transcript_service import _reindex_chapters, create_transcript_revision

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
PROPOSAL_KINDS = {"correction", "tag", "description", "chapter"}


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
    original = parse_task_json(row.original_value_json, None)
    proposed = parse_task_json(row.proposed_value_json, None)
    return {
        **row.model_dump(
            exclude={"original_value_json", "proposed_value_json", "evidence_json"}
        ),
        "audio_title": title,
        "original_value": original,
        "proposed_value": proposed,
        "evidence": parse_task_json(row.evidence_json, []),
        "diff": _diff(original, proposed) if row.kind == "correction" else [],
    }


def _changed_titles(session: Session, rows) -> set[int]:
    """Review only proposals from the current attempt, against its original prompt."""
    ids = {row.audio_id for row in rows if row.status in {"pending", "accepted"}}
    if not ids:
        return set()
    sources = session.exec(
        select(OrganizationRunTarget.title_digest, AudioItem)
        .join(AudioItem, AudioItem.id == OrganizationRunTarget.audio_id)
        .where(OrganizationRunTarget.run_id == rows[0].run_id,
               OrganizationRunTarget.audio_id.in_(id_values(ids)))
        .execution_options(populate_existing=True)
    )
    return {audio.id for digest, audio in sources if digest != title_digest(audio)}


def _require_current_titles(session: Session, rows) -> None:
    if _changed_titles(session, rows):
        raise ServiceError(409, "Recording title changed. Review a new run.", "organization.title_changed")


def _serialize_proposals(session: Session, rows) -> list[dict]:
    if not rows:
        return []
    sources = {
        aid: (manual or original or filename, revision, version if not missing else None)
        for aid, manual, original, filename, revision, version, missing in session.exec(
            select(AudioItem.id, AudioItem.title_user, AudioItem.title_original, AudioItem.file_name,
                   Transcript.id, AudioItem.media_version, AudioItem.is_missing)
            .outerjoin(Transcript, (Transcript.audio_id == AudioItem.id)
                       & (Transcript.media_version == AudioItem.media_version) & Transcript.is_current.is_(True))
            .where(AudioItem.id.in_(id_values({row.audio_id for row in rows})))
        )
    }
    changed = _changed_titles(session, rows)
    results = []
    for row in rows:
        title, revision, version = sources.get(row.audio_id, (None, None, None))
        playable = revision is not None and revision == row.source_transcript_id and row.status not in {"stale", "superseded"}
        results.append({
            **_serialize_proposal(row, title),
            "title_changed": row.audio_id in changed,
            "evidence_media_version": version if playable else None,
        })
    return results


def _serialize_run(row: OrganizationRun) -> dict:
    return {
        **row.model_dump(exclude={"scope_json", "options_json"}),
        "can_retry": can_retry(row),
        "attempt": run_attempt(row),
        "scope": parse_task_json(row.scope_json, {}),
        "options": {k: v for k, v in parse_task_json(row.options_json, {}).items() if not k.startswith("_")},
    }


def generates(options: dict) -> bool:
    return any(options.get(f"generate_{kind}", True) for kind in ("corrections", "tags", "description", "chapters"))


def destinations(session: Session, options: dict) -> dict:
    result = {}
    if options.get("transcribe_missing"):
        asr = ProviderSettings.read(session, "asr")
        external = get_setting(asr, "asr.provider") == "external"
        result["asr"] = {
            "revision": asr.revision,
            "endpoint": get_setting(asr, "asr.external.endpoint") if external else None,
            "model": get_setting(asr, "asr.external.model_name") if external else None,
            "chunked": (get_setting(asr, "asr.external.chunking_enabled") or "").strip().lower()
            in {"true", "1", "yes", "on"},
        }
    if generates(options):
        llm = ProviderSettings.read(session, "llm")
        result["llm"] = {
            "revision": llm.revision,
            "endpoint": get_setting(llm, "llm.endpoint"),
            "model": get_setting(llm, "llm.model_name"),
        }
    return result


def ensure_destination(session: Session, run: OrganizationRun, kind: str) -> None:
    if session.exec(
        select(OrganizationRunTarget.id)
        .join(AudioItem, AudioItem.id == OrganizationRunTarget.audio_id)
        .where(
            OrganizationRunTarget.run_id == run.id,
            OrganizationRunTarget.media_version != AudioItem.media_version,
        )
        .limit(1)
    ).first():
        raise ServiceError(409, "Media changed after preview", "organization.source_changed")
    options = parse_task_json(run.options_json, {})
    if options.get("_destinations", {}).get(kind) != destinations(session, options).get(kind):
        raise ServiceError(409, "Provider changed. Review destinations and start a new run.",
                           "organization.destination_changed")


def enrichment_title(audio: AudioItem) -> str:
    return audio_title(audio)[:500]


def title_digest(audio: AudioItem) -> str:
    return hashlib.sha256(enrichment_title(audio).encode()).hexdigest()


@dataclass
class RunPreview:
    public: dict
    targets: list[dict]

    def issue(self, session: Session, kind: str) -> dict:
        return {**self.public, "fingerprint": confirmations.issue(session, kind, self.public["fingerprint"])}

    def consume(self, session: Session, kind: str, receipt: str | None) -> None:
        confirmations.consume(session, kind, receipt, self.public["fingerprint"], "organization.destination_changed")


def _preview(session: Session, audio_ids: list[int], options: dict, *, resume: bool = False, explicit: bool = False) -> RunPreview:
    if not audio_ids:
        raise ServiceError(400, "Organization run scope is empty", "organization.scope_empty")
    generation = generates(options) and not resume
    transcribe = options.get("transcribe_missing") and not resume
    roots = configured_media_roots(session) if transcribe else ()
    sources = session.exec(
        select(AudioItem, Transcript.id, func.count(TranscriptSegment.id))
        .outerjoin(Transcript, (Transcript.audio_id == AudioItem.id) & Transcript.is_current.is_(True))
        .outerjoin(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
        .where(AudioItem.id.in_(id_values(audio_ids)))
        .group_by(AudioItem.id, Transcript.id)
        .order_by(AudioItem.id)
        .execution_options(populate_existing=True, yield_per=500)
    )
    targets, uploads, llm_targets, members = [], [], [], []
    text_only = 0
    for item, revision, count in sources:
        upload = revision is None and transcribe
        if upload:
            uploads.append(item.id)
        if generation and (count or upload):
            llm_targets.append(item.id)
        if revision is not None and not count:
            text_only += 1
        if explicit:
            members.append({"audio_id": item.id, "media_version": item.media_version, "title": enrichment_title(item)})
        targets.append({
            "audio_id": item.id,
            "media_version": item.media_version,
            "source_transcript_id": revision,
            "upload_digest": preview_file(roots, item) if upload else None,
            "title_digest": title_digest(item) if generation else None,
        })
    if len(targets) != len(audio_ids):
        raise ServiceError(409, "Organization scope changed", "organization.source_changed")
    public_options = {k: v for k, v in options.items() if not k.startswith("_")}
    providers = {} if resume else destinations(session, public_options)
    frozen = _json([targets, members, public_options, providers, resume, llm_targets, options.get("_attempt", 1)])
    return RunPreview({
        "target_ids": audio_ids,
        "members": members,
        "asr_ids": uploads,
        "llm_ids": llm_targets,
        "providers": providers,
        "text_only": text_only,
        "character_limit": 12000 * len(llm_targets),
        "resume_review": resume,
        "fingerprint": hashlib.sha256(frozen.encode()).hexdigest(),
    }, targets)


def preview_run(session: Session, payload: OrganizationRunCreate) -> dict:
    ids = sorted(resolve_scope(session, payload.scope).audio_ids)
    return _preview(session, ids, payload.options.model_dump(), explicit=payload.scope.kind in {"audio", "selection"}).issue(session, "organization")


def attached_revision(run: OrganizationRun):
    """A committed result may precede the stage update, including during cancellation."""
    target = OrganizationRunTarget
    provider = parse_task_json(run.options_json, {}).get("_destinations", {}).get("asr", {}).get("revision")
    return (
        select(Transcript.id)
        .join(AITask, AITask.audio_id == Transcript.audio_id)
        .join(OrganizationTask, OrganizationTask.task_id == AITask.id)
        .join(AudioItem, AudioItem.id == Transcript.audio_id)
        .where(
            Transcript.audio_id == target.audio_id,
            Transcript.media_version == target.media_version,
            Transcript.is_current.is_(True),
            OrganizationTask.run_id == run.id,
            OrganizationTask.run_attempt == run_attempt(run),
            OrganizationTask.attempt == AITask.retry_count,
            AITask.task_type == "transcribe",
            AITask.status == "done",
            func.json_extract(AITask.input_payload, "$.provider_revision") == provider,
            func.json_extract(AITask.input_payload, "$.public_id") == AudioItem.public_id,
            func.json_extract(AITask.input_payload, "$.media_version") == target.media_version,
            func.json_extract(AITask.output_payload, "$.revision_id") == Transcript.id,
        ).correlate(target).scalar_subquery()
    )


def _retry_snapshot(session: Session, run: OrganizationRun) -> RunPreview:
    target = OrganizationRunTarget
    original = session.exec(
        select(target.audio_id, target.media_version,
               func.coalesce(target.source_transcript_id, attached_revision(run)).label("source_transcript_id"),
               target.upload_digest, target.title_digest)
        .where(target.run_id == run.id).order_by(target.audio_id)
    ).all()
    resume = run.status == "canceled" and run.current_stage in {"review", "verify"}
    preview = _preview(
        session, [row.audio_id for row in original], parse_task_json(run.options_json, {}),
        explicit=parse_task_json(run.scope_json, {}).get("kind") in {"audio", "selection"},
        resume=resume,
    )
    if resume:
        return preview

    # A new confirmation binds the retry to the original inputs as well as the
    # current preview. A changed file stamp alone can be a harmless timestamp edit.
    roots = None
    for old, current in zip(original, preview.targets, strict=True):
        changed = any(current[field] != getattr(old, field)
                      for field in ("audio_id", "media_version", "source_transcript_id", "title_digest"))
        digest = current["upload_digest"]
        if not changed and digest is not None and digest != old.upload_digest:
            if roots is None:
                roots = configured_media_roots(session)
            item = session.get(AudioItem, old.audio_id)
            try:
                path, _ = resolve_in_roots(roots, item.file_path)
                changed = (not old.upload_digest or not digest or not item.content_sha256
                           or verified_digest(path) != item.content_sha256
                           or preview_file(roots, item) != digest)
            except (ServiceError, OSError):
                changed = True
        if changed:
            raise ServiceError(409, "Inputs changed. Select the recording and start a new run.",
                               "organization.source_changed", {"audio_id": old.audio_id})
    return preview


def preview_retry(session: Session, run_id: int) -> dict:
    run = _run(session, run_id)
    if not can_retry(run):
        raise ServiceError(409, "Start a new run to review the current destination", "organization.destination_changed")
    return _retry_snapshot(session, run).issue(session, f"organization_retry:{run_id}")


def create_run(session: Session, payload: OrganizationRunCreate, *, overview: bool = False) -> dict:
    reserve_writer(session)
    audio_ids = sorted(resolve_scope(session, payload.scope).audio_ids)
    options = payload.options.model_dump()
    preview = _preview(session, audio_ids, options, explicit=payload.scope.kind in {"audio", "selection"})
    preview.consume(session, "organization", payload.preview_fingerprint)
    options["_destinations"] = preview.public["providers"]
    row = OrganizationRun(
        scope_json=_json(scope_payload(payload.scope)),
        options_json=_json(options),
        target_count=len(audio_ids),
    )
    session.add(row)
    session.flush()
    if row.id is None:
        raise ServiceError(500, "Failed to create organization run")
    session.execute(
        insert(OrganizationRunTarget),
        [dict(target, run_id=row.id) for target in preview.targets],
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
                "detail": parse_task_json(step.detail_json, None),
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


def review_revision(session: Session, run_id: int) -> str:
    # Every decision, including undo, appends an event in the same transaction.
    # Account for new proposals and source retirement outside review as well.
    event_id = session.exec(select(func.max(OrganizationAuditEvent.id)).where(
        OrganizationAuditEvent.run_id == run_id)).one()
    states = session.exec(
        select(OrganizationProposal.status, func.count(), func.max(OrganizationProposal.id),
               func.max(OrganizationProposal.updated_at))
        .where(OrganizationProposal.run_id == run_id,
               OrganizationProposal.status.in_(["pending", "accepted"]))
        .group_by(OrganizationProposal.status).order_by(OrganizationProposal.status)
    )
    return hashlib.sha256(_json([run_id, event_id, [list(state) for state in states]]).encode()).hexdigest()


def list_proposals(session: Session, run_id: int, limit: int, offset: int) -> dict:
    with session.connection().begin_nested():
        _run(session, run_id)
        current = _proposals(run_id).where(OrganizationProposal.status != "superseded")
        total = session.exec(select(func.count()).select_from(current.order_by(None).subquery())).one()
        rows = session.exec(current.offset(offset).limit(limit)).all()
        return {"items": _serialize_proposals(session, rows), "total": total,
                "review_revision": review_revision(session, run_id), "limit": limit, "offset": offset}


def _targets(session: Session, run_id: int, limit: int | None = None, offset: int = 0) -> list[dict]:
    targets = (
        select(OrganizationRunTarget, AudioItem.title_user, AudioItem.title_original, AudioItem.file_name)
        .outerjoin(AudioItem, AudioItem.id == OrganizationRunTarget.audio_id)
        .where(OrganizationRunTarget.run_id == run_id).order_by(OrganizationRunTarget.id)
    )
    if limit is not None:
        targets = targets.where(OrganizationRunTarget.error_message.is_not(None)).offset(offset).limit(limit)
    return [
        {**target.model_dump(exclude={"upload_digest", "title_digest"}), "title": title or original or filename or f"Audio #{target.audio_id}"}
        for target, title, original, filename in session.exec(targets)
    ]


def _failure_counts(session: Session, run_id: int) -> dict:
    return dict(session.exec(
        select(OrganizationRunTarget.status, func.count())
        .where(OrganizationRunTarget.run_id == run_id, OrganizationRunTarget.error_message.is_not(None))
        .group_by(OrganizationRunTarget.status)
    ).all())


def list_failures(session: Session, run_id: int, limit: int, offset: int) -> dict:
    with session.connection().begin_nested():
        _run(session, run_id)
        counts = _failure_counts(session, run_id)
        return {"items": _targets(session, run_id, limit, offset), "counts": counts,
                "total": sum(counts.values()), "limit": limit, "offset": offset}


def get_run(session: Session, run_id: int, *, overview: bool = False) -> dict:
    with session.connection().begin_nested():
        return _read_run(session, run_id, overview)


def _read_run(session: Session, run_id: int, overview: bool) -> dict:
    data = get_run_status(session, run_id)
    data["review_revision"] = review_revision(session, run_id)
    data["targets"] = _targets(session, run_id, 50 if overview else None)
    if overview:
        data["failure_counts"] = _failure_counts(session, run_id)
        current = _proposals(run_id).where(OrganizationProposal.status != "superseded")
        data["proposals"] = _serialize_proposals(session, session.exec(current.limit(50)).all())
        data["proposal_counts"] = dict(session.exec(
            select(OrganizationProposal.status, func.count())
            .where(OrganizationProposal.run_id == run_id, OrganizationProposal.status != "superseded")
            .group_by(OrganizationProposal.status)
        ).all())
        return data

    all_proposals = session.exec(_proposals(run_id)).all()
    proposals = [row for row in all_proposals if row.status != "superseded"]
    previous = [row for row in all_proposals if row.status == "superseded"]
    audit_events = session.exec(
        select(OrganizationAuditEvent)
        .where(OrganizationAuditEvent.run_id == run_id)
        .order_by(OrganizationAuditEvent.id)
    ).all()
    return {
        **data,
        "proposals": _serialize_proposals(session, proposals),
        "superseded_proposals": _serialize_proposals(session, previous),
        "proposal_counts": dict(Counter(proposal.status for proposal in proposals)),
        "audit_events": [
            {
                **event.model_dump(exclude={"detail_json"}),
                "detail": parse_task_json(event.detail_json, None),
            }
            for event in audit_events
        ],
    }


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
            "attempt": parse_task_json(_run(session, run_id).options_json, {}).get("_attempt", 1),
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


def _claim_review(session: Session, run_id: int, expected_revision: str) -> OrganizationRun:
    if not transition(session, OrganizationRun, run_id, ("awaiting_review",)):
        _run(session, run_id)
        raise ServiceError(409, "Run is not open for review", "organization.review_closed")
    if review_revision(session, run_id) != expected_revision:
        raise ServiceError(409, "Review changed. Refresh the proposals.", "organization.review_changed")
    return session.get(OrganizationRun, run_id, populate_existing=True)


def decide_proposal(session: Session, proposal_id: int, payload) -> dict:
    row = _proposal(session, proposal_id)
    run = _claim_review(session, row.run_id, payload.expected_review_revision)
    session.refresh(row)
    undo = payload.decision == "pending"
    if row.status != ("accepted" if undo else "pending"):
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

    previous = parse_task_json(row.proposed_value_json, None)
    if payload.decision == "accepted":
        _require_current_titles(session, [row])
        raw = payload.edited_value if payload.edited_value is not None else previous
        value = proposal_value(row.kind, raw, session.get(AudioItem, row.audio_id))
        if row.kind == "correction":
            competing = session.exec(select(OrganizationProposal.id).where(
                OrganizationProposal.run_id == row.run_id,
                OrganizationProposal.kind == "correction",
                OrganizationProposal.source_segment_id == row.source_segment_id,
                OrganizationProposal.status == "accepted",
            )).first()
            if competing is not None:
                raise ServiceError(409, "Another edit was accepted for this segment",
                                   "organization.correction_conflict")
        if row.kind == "tag":
            canonical = find_tag(session, value["name"])
            value.update(name=canonical.name if canonical else value["name"],
                         matches_existing=canonical is not None, tag_id=canonical.id if canonical else None)
        row.proposed_value_json = _json(value)
    row.status = payload.decision
    row.decision_note = payload.note.strip() if payload.note else None
    row.updated_at = now_iso()
    row.decided_at = None if undo else row.updated_at
    session.add(row)
    session.add(
        OrganizationAuditEvent(
            run_id=row.run_id,
            proposal_id=row.id,
            audio_id=row.audio_id,
            event_type=f"proposal.{payload.decision}",
            detail_json=_json({
                "kind": row.kind, "edited": payload.edited_value is not None,
                "before": previous, "value": parse_task_json(row.proposed_value_json, None),
            }),
        )
    )
    finish_empty_review(session, run)
    session.flush()
    result = _serialize_proposals(session, [row])[0]
    result["review_revision"] = review_revision(session, row.run_id)
    session.commit()
    return result


def _validate_accepted_value(proposal: OrganizationProposal, audio: AudioItem) -> dict:
    raw = parse_task_json(proposal.proposed_value_json, None)
    value = proposal_value(proposal.kind, raw, audio)
    if any(raw.get(key) != field for key, field in value.items() if key != "matches_existing"):
        raise ServiceError(409, "Review the normalized value again", "organization.proposal_invalid")
    return value


def apply_run(session: Session, run_id: int, payload: OrganizationRunApply, *, overview: bool = False) -> dict:
    run = _claim_review(session, run_id, payload.expected_review_revision)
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

    _require_current_titles(session, accepted)
    # Check all intents before the first insert. Multiple targets can share a new tag.
    for proposal in accepted:
        if proposal.kind != "tag":
            continue
        raw = parse_task_json(proposal.proposed_value_json, {})
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            raise ServiceError(409, "Review this tag again", "organization.proposal_invalid")
        tag = find_tag(session, raw["name"])
        if ("tag_id" not in raw or raw["tag_id"] != (tag.id if tag else None)
                or raw.get("matches_existing") is not (tag is not None)
                or (tag and tag.name != raw["name"])):
            raise ServiceError(409, "Tag changed. Review it again.", "organization.tag_changed")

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
                    before = parse_task_json(proposal.original_value_json, None)
                    # An older proposal without a snapshot may only fill an empty field.
                    expected = before.get("text") if isinstance(before, dict) else None
                    if audio.description_user != expected:
                        raise ServiceError(409, "Description changed. No changes applied. Review a new run.",
                                           "organization.description_conflict", {"audio_id": audio_id})
                if proposal.source_transcript_id is not None and (
                    current is None or current.id != proposal.source_transcript_id
                ):
                    raise ServiceError(409, "Transcript changed before apply", "organization.revision_conflict")

            values = {int(proposal.id): _validate_accepted_value(proposal, audio) for proposal in proposals}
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
                    if proposal.source_segment_id in replacements:
                        raise ServiceError(409, "Competing corrections", "organization.correction_conflict")
                    replacements[int(proposal.source_segment_id)] = values[int(proposal.id)]["text"]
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
                    task_config_summary=parse_task_json(current.task_config_json, None),
                    glossary_version=current.glossary_version,
                    quality_metrics=parse_task_json(current.quality_metrics_json, None),
                    segments=revision_segments,
                    expected_updated_at=current.updated_at,
                )

            next_index = None
            for proposal in proposals:
                value = values[int(proposal.id)]
                if proposal.kind == "tag":
                    tags = add_tags_to_audio_no_commit(session, audio_id, [value["name"]], "agent")
                    if tags[0].name != value["name"]:
                        raise ServiceError(409, "Tag name changed", "organization.proposal_invalid")
                elif proposal.kind == "description":
                    audio.description_user = value["text"]
                    audio.updated_at = now_iso()
                    session.add(audio)
                elif proposal.kind == "chapter":
                    if applied_revision is None or applied_revision.id is None:
                        raise ServiceError(409, "Chapter source transcript is missing", "organization.revision_conflict")
                    if next_index is None:
                        last = session.exec(select(func.max(TranscriptChapter.chapter_index)).where(
                            TranscriptChapter.transcript_id == applied_revision.id)).one()
                        next_index = 0 if last is None else last + 1
                    session.add(
                        TranscriptChapter(
                            transcript_id=applied_revision.id,
                            chapter_index=next_index,
                            title=value["title"],
                            start_seconds=float(value["start_seconds"]),
                            end_seconds=float(value["end_seconds"]),
                            source_type="agent",
                        )
                    )
                    next_index += 1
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
            if next_index is not None:
                session.flush()
                _reindex_chapters(session, applied_revision.id)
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
            complete_review(session, run)
            run.finished_at = now_iso()
        run.updated_at = now_iso()
        session.add(run)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return get_run(session, run_id, overview=overview)


def cancel_unused_uploads(session: Session, run_id: int | None = None) -> None:
    """Release only the current, organization-owned attempt after its final consumer stops."""
    session.flush()
    link = OrganizationTask
    current = select(link.task_id).join(AITask, AITask.id == link.task_id).where(
        link.attempt == AITask.retry_count
    )
    owned = current.where(link.owned.is_(True))
    if run_id is not None:
        owned = owned.where(link.run_id == run_id)
    active = current.join(OrganizationRun, OrganizationRun.id == link.run_id).where(
        OrganizationRun.status.in_(["pending", "running"])
    )
    ids = session.exec(select(AITask.id).where(
        AITask.task_type == "transcribe", AITask.status.in_(["pending", "running"]),
        AITask.id.in_(owned), AITask.id.not_in(active),
    )).all()
    for task_id in ids:
        request_task_cancel(session, task_id)


def cancel_run(session: Session, run_id: int, *, expected_attempt: int, overview: bool = False) -> dict:
    reserve_writer(session)
    if run_attempt(_run(session, run_id)) != expected_attempt:
        raise ServiceError(409, "Run attempt changed", "organization.attempt_changed")
    _, changed = request_cancel(session, OrganizationRun, run_id, review=True)
    if not changed:
        session.rollback()
        return get_run(session, run_id, overview=overview)
    close_finished_steps(session, run_id)
    cancel_unused_uploads(session, run_id)
    session.commit()
    return get_run(session, run_id, overview=overview)


def _restart_generation(session: Session, run: OrganizationRun, options: dict) -> None:
    """Keep previous evidence in full history without admitting it to a new review."""
    attempt = options.get("_attempt", 1)
    session.add(OrganizationAuditEvent(
        run_id=run.id, event_type="run.restarted",
        detail_json=_json({
            "previous_attempt": attempt,
            "remote_characters": run.remote_characters,
            "steps": [
                {"stage": step.stage, "status": step.status, "processed": step.processed_count,
                 "failed": step.failed_count, "detail": parse_task_json(step.detail_json, None)}
                for step in session.exec(select(OrganizationRunStep).where(OrganizationRunStep.run_id == run.id))
            ],
        }),
    ))
    session.execute(update(OrganizationProposal).where(
        OrganizationProposal.run_id == run.id,
        OrganizationProposal.status.in_(["pending", "accepted", "stale"]),
    ).values(status="superseded", updated_at=now_iso()))
    session.execute(update(OrganizationRunStep).where(OrganizationRunStep.run_id == run.id).values(
        status="pending", started_at=None, finished_at=None, detail_json=None,
        processed_count=0, failed_count=0, updated_at=now_iso(),
    ))
    run.processed_count = run.failed_count = run.remote_characters = run.pending_review_count = 0
    run.started_at = None


def retry_run(session: Session, run_id: int, *, overview: bool = False, fingerprint: str | None = None) -> dict:
    if not transition(session, OrganizationRun, run_id, ("failed", "canceled", "interrupted")):
        session.rollback()
        _run(session, run_id)
        raise ServiceError(400, "Only failed, canceled or interrupted runs can be retried")
    session.expire_all()
    run = _run(session, run_id)
    if not can_retry(run):
        raise ServiceError(409, "Start a new run to review the current destination", "organization.destination_changed")
    snapshot = _retry_snapshot(session, run)
    snapshot.consume(session, f"organization_retry:{run_id}", fingerprint)
    preview = snapshot.public
    run.error_message = run.error_code = run.finished_at = None
    options = parse_task_json(run.options_json, {})
    run.options_json = _json({**options, "_attempt": run_attempt(run) + 1})
    if preview["resume_review"]:
        session.execute(update(OrganizationRunStep).where(
            OrganizationRunStep.run_id == run_id, OrganizationRunStep.stage == "review"
        ).values(status="running", finished_at=None, updated_at=now_iso()))
        run.status = "awaiting_review"
        run.current_stage = "review"
        finish_empty_review(session, run)
    else:
        if options.get("_destinations") != preview["providers"]:
            raise ServiceError(409, "Provider changed. Start a new run.", "organization.destination_changed")
        _restart_generation(session, run, options)
        stored = dict(session.exec(
            select(OrganizationRunTarget.audio_id, OrganizationRunTarget.id)
            .where(OrganizationRunTarget.run_id == run_id)
        ).all())
        # Persist exactly the inputs reviewed on retry, including the absence of a revision.
        session.execute(update(OrganizationRunTarget), [
            dict(target, id=stored[target["audio_id"]], status="pending", error_message=None)
            for target in snapshot.targets
        ])
        run.status = "pending"
        run.current_stage = "preflight"
    session.commit()
    return get_run(session, run_id, overview=overview)


def delete_run(session: Session, run_id: int, *, confirm: bool, expected_revision: str) -> dict:
    if not confirm:
        raise ServiceError(400, "Confirm deletion of organization history")
    reserve_writer(session)
    if _run(session, run_id).status not in TERMINAL_STATUSES:
        raise ServiceError(409, "Finish or cancel the run before deleting history", "organization.run_active")
    deletion_preview.check_revision(deletion_preview.organization(session, run_id), expected_revision)
    cancel_unused_uploads(session, run_id)
    for model in (OrganizationAuditEvent, OrganizationProposal, OrganizationRunStep, OrganizationRunTarget):
        session.execute(delete(model).where(model.run_id == run_id))
    session.execute(delete(OrganizationRun).where(OrganizationRun.id == run_id))
    session.commit()
    return {"ok": True}


def recover_interrupted_runs(bind) -> int:
    with Session(bind) as session:
        reserve_writer(session)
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
        close_finished_steps(session)
        cancel_unused_uploads(session)
        # Also reconcile stale reviews left behind by earlier releases.
        for waiting in session.exec(select(OrganizationRun).where(OrganizationRun.status == "awaiting_review")):
            finish_empty_review(session, waiting)
        session.commit()
        return len(rows)
