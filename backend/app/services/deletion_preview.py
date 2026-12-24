"""Version the records a destructive confirmation covers, excluding playback activity."""

import hashlib
import json

from sqlmodel import Session, func, select

from ..models import (
    audio_title,
    AgentCitation,
    AgentConversation,
    AgentMessage,
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentPlanSource,
    AgentRun,
    AITask,
    AudioItem,
    AudioTag,
    OrganizationAuditEvent,
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    Playlist,
    PlaylistItem,
    Tag,
    Transcript,
    TranscriptChapter,
    TranscriptIssue,
)
from ..modules.organization.review import run_attempt
from .errors import ServiceError


def _revision(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def check_revision(preview: dict, expected: str) -> None:
    if preview["revision"] != expected:
        raise ServiceError(
            409, "Contents changed. Review before deleting.", "library.delete_changed"
        )


def tag(session: Session, tag_id: int) -> dict:
    with session.connection().begin_nested():
        row = session.get(Tag, tag_id, populate_existing=True)
        if row is None:
            raise ServiceError(404, "Tag not found")
        links = session.exec(
            select(AudioTag.audio_id, AudioTag.created_at).where(AudioTag.tag_id == tag_id)
            .order_by(AudioTag.audio_id)
        )
        members = [tuple(link) for link in links]
        return {"name": row.name, "entry_count": len(members),
                "revision": _revision(tag_id, row.name, row.created_at, members)}


def organization(session: Session, run_id: int) -> dict:
    with session.connection().begin_nested():
        run = session.get(OrganizationRun, run_id, populate_existing=True)
        if run is None:
            raise ServiceError(404, "Organization run not found", "organization.run_not_found")
        # Audit IDs are monotonic and every decision, including undo, appends an event.
        events, last = session.exec(
            select(func.count(), func.max(OrganizationAuditEvent.id))
            .where(OrganizationAuditEvent.run_id == run_id)
        ).one()

        def states(model):
            return [tuple(row) for row in session.exec(
                select(model.status, func.count(), func.max(model.id), func.max(model.updated_at))
                .where(model.run_id == run_id).group_by(model.status).order_by(model.status)
            )]

        proposals = states(OrganizationProposal)
        attempt = run_attempt(run)
        return {
            "attempt": attempt, "audit_count": events, "proposal_count": sum(row[1] for row in proposals),
            "revision": _revision(
                run_id, attempt, run.status, run.updated_at, events, last, proposals,
                states(OrganizationRunStep), states(OrganizationRunTarget),
            ),
        }


def _transcript_rows(session: Session, audio_id: int):
    revisions = list(
        session.exec(
            select(
                Transcript.id,
                Transcript.is_current,
                Transcript.updated_at,
                Transcript.status,
            )
            .where(Transcript.audio_id == audio_id)
            .order_by(Transcript.id)
        )
    )
    chapters = list(
        session.exec(
            select(TranscriptChapter.id, TranscriptChapter.updated_at)
            .join(Transcript)
            .where(Transcript.audio_id == audio_id)
            .order_by(TranscriptChapter.id)
        )
    )
    issues = list(
        session.exec(
            select(
                TranscriptIssue.id,
                TranscriptIssue.status,
                TranscriptIssue.updated_at,
            )
            .where(TranscriptIssue.audio_id == audio_id)
            .order_by(TranscriptIssue.id)
        )
    )
    return revisions, chapters, issues


def transcript(session: Session, audio_id: int) -> dict:
    with session.connection().begin_nested():
        item = session.get(AudioItem, audio_id, populate_existing=True)
        if item is None:
            raise ServiceError(404, "Audio item not found")
        revisions, chapters, issues = _transcript_rows(session, audio_id)
        citations = list(session.exec(
            select(AgentCitation.id).join(Transcript, Transcript.id == AgentCitation.transcript_id)
            .where(Transcript.audio_id == audio_id).order_by(AgentCitation.id)
        ))
        return {
            "name": audio_title(item),
            "media_version": item.media_version,
            "expected_revision_id": next((r.id for r in revisions if r.is_current), None),
            "entry_count": len(revisions),
            "chapter_count": len(chapters),
            "revision": _revision(
                audio_id, item.media_version, citations,
                *([tuple(row) for row in rows] for rows in (revisions, chapters, issues)),
            ),
        }


def conversation(session: Session, conversation_id: int) -> dict:
    with session.connection().begin_nested():
        item = session.get(AgentConversation, conversation_id, populate_existing=True)
        if item is None:
            raise ServiceError(404, "Conversation not found")
        # Messages, citations and audit events are append-only with monotonic IDs.
        # Summarize them in SQLite without loading the user's text or tool payloads.
        runs = select(AgentRun.id).where(AgentRun.conversation_id == conversation_id)
        plans = select(AgentOperationPlan.id).where(AgentOperationPlan.run_id.in_(runs))

        def extent(model, condition):
            return tuple(session.exec(select(func.count(), func.max(model.id)).where(condition)).one())

        messages = extent(AgentMessage, AgentMessage.conversation_id == conversation_id)
        run_states = session.exec(
            select(AgentRun.id, AgentRun.status, AgentRun.updated_at)
            .where(AgentRun.conversation_id == conversation_id).order_by(AgentRun.id)
        )
        plan_states = session.exec(
            select(AgentOperationPlan.id, AgentOperationPlan.status, AgentOperationPlan.updated_at)
            .where(AgentOperationPlan.run_id.in_(runs)).order_by(AgentOperationPlan.id)
        )
        return {
            "name": item.title,
            "entry_count": messages[0],
            "revision": _revision(
                item.model_dump(), messages,
                [tuple(row) for row in run_states], [tuple(row) for row in plan_states],
                extent(AgentCitation, AgentCitation.run_id.in_(runs)),
                extent(AgentOperationAuditEvent, AgentOperationAuditEvent.plan_id.in_(plans)),
            ),
        }


def audio(session: Session, audio_id: int) -> dict:
    with session.connection().begin_nested():
        item = session.get(AudioItem, audio_id, populate_existing=True)
        if item is None:
            raise ServiceError(404, "Audio item not found")
        metadata = item.model_dump(
            exclude={
                "updated_at",
                "last_played_at",
                "last_position_seconds",
                "play_count",
            }
        )
        revisions, chapters, issues = _transcript_rows(session, audio_id)
        tags = list(
            session.exec(
                select(AudioTag.tag_id)
                .where(AudioTag.audio_id == audio_id)
                .order_by(AudioTag.tag_id)
            )
        )
        entries = list(
            session.exec(
                select(PlaylistItem.id)
                .where(PlaylistItem.audio_id == audio_id)
                .order_by(PlaylistItem.id)
            )
        )
        tasks = list(
            session.exec(
                select(AITask.id, AITask.status, AITask.retry_count)
                .where(AITask.audio_id == audio_id)
                .order_by(AITask.id)
            )
        )
        citations = list(
            session.exec(
                select(AgentCitation.id)
                .where(AgentCitation.audio_id == audio_id)
                .order_by(AgentCitation.id)
            )
        )
        plans = (
            select(AgentOperationItem.plan_id)
            .where(AgentOperationItem.audio_id == audio_id)
            .union(
                select(AgentPlanSource.plan_id).where(
                    AgentPlanSource.audio_id == audio_id
                )
            )
        )
        plan_ids = sorted(session.execute(plans).scalars())
        return {
            "name": audio_title(item),
            "media_version": item.media_version,
            "transcript_count": len(revisions),
            "entry_count": len(entries),
            "revision": _revision(
                metadata,
                tags,
                entries,
                citations,
                plan_ids,
                *(
                    [tuple(row) for row in rows]
                    for rows in (revisions, chapters, issues, tasks)
                ),
            ),
        }


def playlist(session: Session, playlist_id: int) -> dict:
    with session.connection().begin_nested():
        row = session.get(Playlist, playlist_id, populate_existing=True)
        if row is None:
            raise ServiceError(404, "Playlist not found")
        entries = [
            tuple(entry)
            for entry in session.exec(
                select(PlaylistItem.id, PlaylistItem.audio_id, PlaylistItem.order_index)
                .where(PlaylistItem.playlist_id == playlist_id)
                .order_by(PlaylistItem.id)
            )
        ]
        return {
            "name": row.name,
            "entry_count": len(entries),
            "revision": _revision(row.model_dump(), entries),
        }
