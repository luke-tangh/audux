"""Stage review transitions in the caller's transaction."""

import json
from typing import Any

from sqlalchemy import func, text
from sqlmodel import Session, select

from ...models import (
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    now_iso,
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def run_attempt(run: OrganizationRun) -> int:
    try:
        options = json.loads(run.options_json)
    except (TypeError, ValueError):
        return 1
    attempt = options.get("_attempt") if isinstance(options, dict) else None
    return attempt if type(attempt) is int and attempt > 0 else 1


def close_finished_steps(session: Session, run_id: int | None = None) -> None:
    """Reconcile live steps with the committed outcome, including late cancellation."""
    session.flush()
    session.execute(text("""
        UPDATE organization_run_steps AS step
        SET status = CASE WHEN run.status IN ('done', 'partial') THEN 'done' ELSE run.status END,
            finished_at = coalesce(step.finished_at, run.finished_at, :stamp), updated_at = :stamp
        FROM organization_runs AS run
        WHERE step.run_id = run.id AND step.status = 'running'
          AND run.status IN ('canceled', 'failed', 'interrupted', 'done', 'partial')
          AND (:run_id IS NULL OR run.id = :run_id)
    """), {"run_id": run_id, "stamp": now_iso()})


def can_retry(run: OrganizationRun) -> bool:
    if run.status not in {"failed", "canceled", "interrupted"}:
        return False
    try:
        options = json.loads(run.options_json)
    except (ValueError, TypeError):
        return False
    return isinstance(options, dict) and isinstance(options.get("_destinations"), dict)


def _refresh_counts(session: Session, run: OrganizationRun) -> None:
    counts = dict(
        session.exec(
            select(OrganizationRunTarget.status, func.count())
            .where(OrganizationRunTarget.run_id == run.id)
            .group_by(OrganizationRunTarget.status)
        ).all()
    )
    run.target_count = sum(counts.values())
    run.processed_count = sum(counts.get(key, 0) for key in ("ready", "review", "done"))
    run.failed_count = sum(counts.get(key, 0) for key in ("failed", "blocked", "conflict"))
    run.pending_review_count = session.exec(
        select(func.count()).where(
            OrganizationProposal.run_id == run.id, OrganizationProposal.status == "pending"
        )
    ).one()
    run.updated_at = now_iso()
    session.add(run)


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


def has_review_items(session: Session, run: OrganizationRun) -> bool:
    return (
        bool(run.pending_review_count)
        or session.exec(
            select(OrganizationProposal.id)
            .where(OrganizationProposal.run_id == run.id, OrganizationProposal.status == "accepted")
            .limit(1)
        ).first()
        is not None
    )


def complete_review(session: Session, run: OrganizationRun) -> None:
    """Close review without resetting proposal counts or the last completed stage."""
    step = session.exec(
        select(OrganizationRunStep).where(
            OrganizationRunStep.run_id == run.id, OrganizationRunStep.stage == "review"
        )
    ).one()
    step.status = "done"
    step.finished_at = step.updated_at = now_iso()
    session.add(step)


def finish_empty_review(session: Session, run: OrganizationRun) -> None:
    _refresh_counts(session, run)
    if run.status != "awaiting_review" or has_review_items(session, run):
        return
    complete_review(session, run)
    for stage in ("apply", "reindex"):
        step = session.exec(
            select(OrganizationRunStep).where(
                OrganizationRunStep.run_id == run.id, OrganizationRunStep.stage == stage
            )
        ).one()
        if step.status != "done":
            set_stage(session, run, stage, "skipped")
    set_stage(session, run, "verify", "done")
    run.status = "partial" if run.failed_count else "done"
    run.finished_at = now_iso()
    session.add(run)
