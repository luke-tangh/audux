from sqlalchemy import update
from sqlmodel import Session, select

from ..db import reserve_writer
from ..logger import get_logger
from ..models import (
    AgentCitation,
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentPlanSource,
    AITask,
    AudioItem,
    AudioTag,
    OrganizationAuditEvent,
    OrganizationProposal,
    OrganizationRunTarget,
    PlaybackEvent,
    PlaylistItem,
    Transcript,
    TranscriptChapter,
    TranscriptIssue,
    TranscriptSegment,
    now_iso,
)
from ..modules.retrieval.indexes import stage_index_refresh
from . import deletion_preview
from .errors import ServiceError
from .media_paths import delete_managed_cover_file
from .task_state import BUSY_AUDIO_TASK_STATUSES

logger = get_logger(__name__)


def _ensure_audio_deletable(
    session: Session,
    item: AudioItem,
) -> None:
    audio_id = int(item.id)
    active_task = session.exec(
        select(AITask)
        .where(AITask.audio_id == audio_id)
        .where(AITask.status.in_(list(BUSY_AUDIO_TASK_STATUSES)))
    ).first()
    if active_task:
        raise ServiceError(
            409,
            "Audio cannot be deleted while a task is active",
            code="audio.task_active_delete",
        )

    organization_reference = (
        session.exec(
            select(OrganizationRunTarget.run_id).where(
                OrganizationRunTarget.audio_id == audio_id
            )
        ).first()
        or session.exec(
            select(OrganizationProposal.run_id).where(
                OrganizationProposal.audio_id == audio_id
            )
        ).first()
        or session.exec(
            select(OrganizationAuditEvent.run_id).where(
                OrganizationAuditEvent.audio_id == audio_id
            )
        ).first()
    )
    if organization_reference is not None:
        raise ServiceError(
            409,
            "Audio is referenced by an organization run",
            code="organization.audio_referenced",
            params={"run_id": organization_reference},
        )

def _delete_transcript_graph(session: Session, audio_id: int) -> None:
    transcripts = session.exec(
        select(Transcript).where(Transcript.audio_id == audio_id)
    ).all()
    transcript_ids = [int(row.id) for row in transcripts if row.id is not None]
    if not transcript_ids:
        return

    for model in (TranscriptIssue, TranscriptChapter, TranscriptSegment):
        for row in session.exec(
            select(model).where(model.transcript_id.in_(transcript_ids))
        ).all():
            session.delete(row)

    session.flush()
    for transcript in transcripts:
        transcript.parent_revision_id = None
        session.add(transcript)
    session.flush()
    for transcript in transcripts:
        session.delete(transcript)


def _delete_audio_relations(session: Session, audio_id: int) -> None:
    relation_queries = (
        select(AudioTag).where(AudioTag.audio_id == audio_id),
        select(PlaylistItem).where(PlaylistItem.audio_id == audio_id),
        select(AITask).where(AITask.audio_id == audio_id),
        select(PlaybackEvent).where(PlaybackEvent.audio_id == audio_id),
        select(AgentCitation).where(AgentCitation.audio_id == audio_id),
    )
    for statement in relation_queries:
        for row in session.exec(statement).all():
            session.delete(row)

    _delete_transcript_graph(session, audio_id)
    stage_index_refresh(session, audio_id)


def _commit_database_deletion(
    session: Session,
    item: AudioItem,
) -> None:
    try:
        affected = (
            select(AgentOperationItem.plan_id)
            .where(AgentOperationItem.audio_id == item.id)
            .union(select(AgentPlanSource.plan_id).where(AgentPlanSource.audio_id == item.id))
        )
        invalidated = (
            session.execute(
                update(AgentOperationPlan)
                .where(
                    AgentOperationPlan.status == "awaiting_approval",
                    AgentOperationPlan.id.in_(affected),
                )
                .values(status="failed", error_message="Audio removed", updated_at=now_iso())
                .returning(AgentOperationPlan.id)
                .execution_options(synchronize_session=False)
            )
            .scalars()
            .all()
        )
        for plan_id in invalidated:
            session.add(
                AgentOperationAuditEvent(
                    plan_id=plan_id, event_type="stale", detail_json='{"reason":"audio_removed"}'
                )
            )
        _ensure_audio_deletable(session, item)
        _delete_audio_relations(session, int(item.id))
        session.flush()
        session.delete(item)
        session.commit()
    except Exception:
        session.rollback()
        raise


def delete_audio_item(
    session: Session,
    audio_id: int,
    media_version: str,
    expected_revision: str,
) -> dict:
    reserve_writer(session)
    item = session.get(AudioItem, audio_id)
    if not item:
        raise ServiceError(404, "Audio item not found")

    if item.media_version != media_version:
        raise ServiceError(409, "Recording changed. Review before deletion.", "audio.media_changed")
    deletion_preview.check_revision(deletion_preview.audio(session, audio_id), expected_revision)
    cover_path = item.cover_path
    _commit_database_deletion(session, item)
    delete_managed_cover_file(cover_path)

    logger.info("Audio item removed from library id=%s", audio_id)
    return {"ok": True}
