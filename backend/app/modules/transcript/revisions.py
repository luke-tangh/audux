"""Revision dependencies are updated before swapping the search projection."""

from sqlmodel import Session, col, select

from ...models import (
    AudioItem,
    OrganizationProposal,
    OrganizationRun,
    Transcript,
    TranscriptIssue,
    TranscriptSegment,
)
from ..organization.review import finish_empty_review


def _current_transcript(session: Session, audio_id: int) -> Transcript | None:
    return session.exec(
        select(Transcript)
        .join(AudioItem, col(AudioItem.id) == Transcript.audio_id)
        .where(
            Transcript.audio_id == audio_id,
            col(Transcript.is_current).is_(True),
            Transcript.media_version == AudioItem.media_version,
        )
        .execution_options(populate_existing=True)
    ).first()


def _revision_segments(session: Session, transcript_id: int) -> list[TranscriptSegment]:
    return list(
        session.exec(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript_id)
            .order_by(col(TranscriptSegment.segment_index))
        ).all()
    )


def _revision_issues(session: Session, transcript_id: int) -> list[TranscriptIssue]:
    return list(
        session.exec(
            select(TranscriptIssue)
            .where(TranscriptIssue.transcript_id == transcript_id)
            .order_by(col(TranscriptIssue.created_at), col(TranscriptIssue.id))
        ).all()
    )


def _supersede_current_issues(
    session: Session, transcript_id: int, timestamp: str
) -> None:
    for issue in _revision_issues(session, transcript_id):
        if issue.status == "open":
            issue.status = "resolved"
            issue.closed_reason = "revision_superseded"
            issue.updated_at = timestamp
            session.add(issue)


def retire_revision(
    session: Session, current: Transcript | None, timestamp: str
) -> None:
    if current:
        affected_runs = set()
        for proposal in session.exec(
            select(OrganizationProposal)
            .where(OrganizationProposal.source_transcript_id == current.id)
            .where(col(OrganizationProposal.status).in_(["pending", "accepted"]))
        ).all():
            proposal.status = "stale"
            proposal.updated_at = timestamp
            session.add(proposal)
            affected_runs.add(proposal.run_id)
        for run_id in affected_runs:
            run = session.get(OrganizationRun, run_id)
            if run and run.status == "awaiting_review":
                finish_empty_review(session, run)
        current.is_current = False
        current.updated_at = timestamp
        session.add(current)
        assert current.id is not None
        _supersede_current_issues(session, current.id, timestamp)
