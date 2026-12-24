"""Freeze a query once. Resume only uncommitted pages after an interrupted submit."""

import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import batched

from sqlalchemy import delete, insert, update
from sqlmodel import Session, col, select

from ...db import reserve_writer
from ...models import AITask, AudioItem, BatchScope, BatchTarget, TaskBatch, Transcript, audio_title
from ...services.errors import ServiceError
from ...services.media_paths import configured_media_roots, resolve_in_roots
from ...services.task_state import BUSY_AUDIO_TASK_STATUSES
from ..transcript.admission import (
    preview_file,
    upload_digest,
    stage_transcription_inputs,
    validated_payload,
)
from . import analysis
from .confirmations import PREVIEW_LIFETIME
from .inputs import file_stamp, provider_revision, task_inputs

PAGE = 500


def _revisions(session: Session, ids: list[int]) -> dict[int, int | None]:
    return {aid: rid for aid, rid in session.exec(
        select(Transcript.audio_id, Transcript.id).where(
            col(Transcript.audio_id).in_(ids), col(Transcript.is_current).is_(True)
        )
    )}


def _destination(session: Session, kind: str) -> dict:
    if kind == "transcribe":
        return validated_payload(session)
    return analysis.destination(session)


def _inputs(session: Session, page: tuple, transcribe: bool) -> tuple[dict, dict, str]:
    sources = {} if transcribe else analysis.sources(session, list(page))
    revisions = _revisions(session, [int(a.id) for a in page]) if transcribe else {}
    signature = analysis.digest([
        (a.id, a.public_id, a.media_version, a.file_path, a.is_missing,
         a.title_user, a.title_original, a.file_name, a.transcript_status if transcribe else a.ai_status,
         revisions.get(a.id), sources.get(a.id))
        for a in page
    ])
    return sources, revisions, signature


@dataclass
class _Preview:
    """Unpublished rows contain only identities, digests and skip reasons."""

    batch: TaskBatch
    sample: list[dict[str, int | str]] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    signatures: list[str] = field(default_factory=list)
    pages: list[list[dict]] = field(default_factory=list)

    def freeze_page(self, session: Session, page: tuple, roots: tuple, retry_batch_id: str | None) -> None:
        transcribe = self.batch.kind == "transcribe"
        sources, revisions, signature = _inputs(session, page, transcribe)
        self.signatures.append(signature)
        previous = {
            row.audio_id: row for row in session.exec(select(BatchTarget).where(
                BatchTarget.batch_id == retry_batch_id, BatchTarget.state == "error",
                col(BatchTarget.audio_id).in_([item.id for item in page]),
            ))
        } if retry_batch_id else {}
        targets = []
        for item in page:
            status = item.transcript_status if transcribe else item.ai_status
            reason = None
            if transcribe and item.is_missing:
                reason = "missing"
            elif status in BUSY_AUDIO_TASK_STATUSES:
                reason = "busy"
            if reason:
                self.skipped[reason] += 1
            elif len(self.sample) < 5:
                self.sample.append({
                    "audio_id": item.id,
                    "title": audio_title(item)[:160],
                })
            source_digest = (
                analysis.digest([preview_file(roots, item), revisions.get(item.id)])
                if transcribe else analysis.digest(sources[item.id])
            )
            if retry_batch_id:
                old = previous.get(item.id)
                if (not old or old.media_version != item.media_version
                        or old.source_digest != source_digest):
                    raise ServiceError(409, "Inputs changed. Review again.", "batch.results_changed")
            targets.append(dict(
                batch_id=self.batch.id, audio_id=item.id, media_version=item.media_version,
                source_digest=source_digest, state="skipped" if reason else "ready", reason=reason,
            ))
        self.pages.append(targets)

    def publish(self, session: Session, query_digest: str, payload: dict) -> dict:
        session.add(self.batch)
        session.flush()
        session.add(BatchScope(batch_id=self.batch.id, query_digest=query_digest))
        for targets in self.pages:
            session.execute(insert(BatchTarget), targets)
        config = payload.get("asr") or payload["llm"]
        result = dict(
            batch_id=self.batch.id,
            count=sum(map(len, self.pages)) - sum(self.skipped.values()),
            sample=self.sample,
            limits={} if self.batch.kind == "transcribe" else analysis.LIMITS,
            skipped=dict(self.skipped),
            endpoint=config["endpoint"],
            model_name=config["model_name"],
            chunking_enabled=config.get("chunking_enabled", False),
        )
        session.commit()
        return result


def _check_retry(session: Session, batch: TaskBatch, retry_id: str, query_digest: str) -> None:
    original = session.get(TaskBatch, retry_id, populate_existing=True)
    if not original or original.kind != batch.kind or original.created_at < time.time() - PREVIEW_LIFETIME:
        raise ServiceError(409, "Batch unavailable", "batch.expired")
    scope = session.get(BatchScope, retry_id, populate_existing=True)
    if not scope or scope.query_digest != query_digest:
        raise ServiceError(409, "Batch scope changed. Review again.", "batch.results_changed")
    if original.provider_revision != batch.provider_revision:
        raise ServiceError(409, "Provider changed", "batch.destination_changed")


def _provider_changed(session: Session, batch: TaskBatch) -> bool:
    kind = "asr" if batch.kind == "transcribe" else "llm"
    return provider_revision(session, kind) != batch.provider_revision


def preview(
    session: Session, kind: str, targets_query: Callable[[], Iterable], *,
    query_digest: str, retry_batch_id: str | None = None,
) -> dict:
    conn = session.connection()
    transcribe = kind == "transcribe"
    # Keep one connection across the snapshot and publication. data_version
    # compares commits by *other* connections and is local to this connection.
    with conn.begin_nested():
        version = conn.exec_driver_sql("PRAGMA data_version").scalar_one()
        payload = _destination(session, kind)
        batch = TaskBatch(kind=kind, created_at=int(time.time()), provider_revision=payload["provider_revision"])
        if retry_batch_id:
            _check_retry(session, batch, retry_batch_id, query_digest)
        draft = _Preview(batch)
        roots = configured_media_roots(session) if transcribe else ()
        root_state = [(root.id, root.path, root.is_enabled) for root in roots]
        for page in batched(targets_query(), PAGE):
            draft.freeze_page(session, page, roots, retry_batch_id)

    reserve_writer(session)
    cutoff = time.time() - PREVIEW_LIFETIME
    if batch.created_at < cutoff:
        raise ServiceError(409, "Batch unavailable", "batch.expired")
    if retry_batch_id:
        _check_retry(session, batch, retry_batch_id, query_digest)
    if conn.exec_driver_sql("PRAGMA data_version").scalar_one() != version:
        if _provider_changed(session, batch):
            raise ServiceError(409, "Provider changed", "batch.destination_changed")
        current_roots = configured_media_roots(session) if transcribe else ()
        if root_state != [(root.id, root.path, root.is_enabled) for root in current_roots]:
            raise ServiceError(409, "Library roots changed", "batch.results_changed")
        # Re-evaluate the result revision and database inputs only. Submission
        # independently checks filesystem stamps before accepting each target.
        current = [_inputs(session, page, transcribe)[2] for page in batched(targets_query(), PAGE)]
        if current != draft.signatures:
            raise ServiceError(409, "Inputs changed. Review again.", "batch.results_changed")
    session.execute(delete(TaskBatch).where(col(TaskBatch.created_at) < cutoff))
    return draft.publish(session, query_digest, payload)


@dataclass(frozen=True)
class _FileCheck:
    identity: tuple
    stamp: list[int] | None = None
    error: str | None = None


def _identity(item: AudioItem) -> tuple:
    return (item.public_id, item.media_version, item.file_path, item.scan_stamp, item.library_root_id)


def _inspect_files(session: Session, ids: list[int]) -> tuple[list, dict[int, _FileCheck]]:
    roots = configured_media_roots(session)
    root_state = [(root.id, root.path, root.is_enabled) for root in roots]
    checks: dict[int, _FileCheck] = {}
    for item in session.exec(select(AudioItem).where(col(AudioItem.id).in_(ids))):
        if item.id is None:
            continue
        identity = _identity(item)
        try:
            path, _ = resolve_in_roots(roots, item.file_path)
            checks[item.id] = _FileCheck(identity, file_stamp(path))
        except ServiceError as exc:
            checks[item.id] = _FileCheck(identity, error=exc.code or exc.detail)
        except OSError:
            checks[item.id] = _FileCheck(identity, error="audio.unavailable")
    return root_state, checks


def _stage_page(
    session: Session, batch: TaskBatch, rows: list[BatchTarget], payload: dict,
    checks: dict[int, _FileCheck] | None = None,
) -> None:
    ids = [row.audio_id for row in rows]
    audio = {
        item.id: item
        for item in session.exec(select(AudioItem).where(col(AudioItem.id).in_(ids)))
    }
    busy = set(
        session.exec(
            select(AITask.audio_id).where(
                col(AITask.audio_id).in_(ids),
                AITask.task_type == batch.kind,
                col(AITask.status).in_(BUSY_AUDIO_TASK_STATUSES),
            )
        )
    )
    sources = (
        analysis.sources(session, list(audio.values()))
        if batch.kind == "analyze"
        else {}
    )
    revisions = _revisions(session, ids) if batch.kind == "transcribe" else {}
    staged = []
    for target in rows:
        item = audio.get(target.audio_id)
        if not item or item.media_version != target.media_version:
            target.state, target.reason = "error", "audio.media_changed"
        elif (
            item.id in busy
            or (item.ai_status if batch.kind == "analyze" else item.transcript_status)
            in BUSY_AUDIO_TASK_STATUSES
        ):
            target.state, target.reason = "skipped", "busy"
        elif batch.kind == "transcribe":
            check = checks.get(target.audio_id) if checks else None
            if not check or check.identity != _identity(item):
                target.state, target.reason = "error", "audio.media_changed"
                continue
            if check.stamp is None:
                target.state, target.reason = "error", check.error
                continue
            current = upload_digest(item, check.stamp)
            if analysis.digest([current, revisions.get(target.audio_id)]) != target.source_digest:
                target.state, target.reason = "error", "audio.media_changed"
                continue
            inputs = task_inputs(session, item, "transcribe", payload, revision=payload["provider_revision"])
            inputs["file_stamp"] = check.stamp
            task = stage_transcription_inputs(session, item, inputs)
            staged.append((target, task))
        elif analysis.digest(sources[target.audio_id]) != target.source_digest:
            target.state, target.reason = "error", "ai.source_changed"
        else:
            task = analysis.stage(
                session, item, {**payload, "source": sources[target.audio_id]}
            )
            staged.append((target, task))
    session.flush()
    for target, task in staged:
        target.task_id, target.state = task.id, "created"


def submit(session: Session, batch_id: str) -> dict:
    pending = select(BatchTarget).where(
        col(BatchTarget.batch_id) == batch_id, col(BatchTarget.state) == "ready"
    ).order_by(col(BatchTarget.audio_id)).limit(PAGE)
    while True:
        # File system access must never hold the SQLite writer. Discard the
        # observations if a concurrent submit has already advanced this page.
        conn = session.connection()
        page: list[int] = []
        observed = None
        with conn.begin_nested():
            version = conn.exec_driver_sql("PRAGMA data_version").scalar_one()
            batch = session.get(TaskBatch, batch_id, populate_existing=True)
            if (batch and batch.kind == "transcribe" and batch.created_at >= time.time() - PREVIEW_LIFETIME
                    and not _provider_changed(session, batch)):
                page = [t.audio_id for t in session.exec(pending)]
                if page:
                    observed = _inspect_files(session, page)
        reserve_writer(session)
        batch = session.get(TaskBatch, batch_id, populate_existing=True)
        if not batch or batch.kind not in {"transcribe", "analyze"} or batch.created_at < time.time() - PREVIEW_LIFETIME:
            raise ServiceError(409, "Preview expired. Preview again.", "batch.expired")
        rows = list(session.exec(pending))
        if not rows:
            break
        if _provider_changed(session, batch):
            session.execute(
                update(BatchTarget)
                .where(
                    col(BatchTarget.batch_id) == batch_id,
                    col(BatchTarget.state) == "ready",
                )
                .values(state="error", reason="batch.destination_changed")
            )
            session.commit()
            continue
        payload = _destination(session, batch.kind)
        if batch.kind == "transcribe":
            if observed is None or page != [t.audio_id for t in rows]:
                session.rollback()
                continue
            roots, checks = observed
            if (conn.exec_driver_sql("PRAGMA data_version").scalar_one() != version
                    and roots != [(r.id, r.path, r.is_enabled) for r in configured_media_roots(session)]):
                raise ServiceError(409, "Library roots changed", "batch.results_changed")
            _stage_page(session, batch, rows, payload, checks)
        else:
            _stage_page(session, batch, rows, payload)
        session.commit()
    ids, errors, skipped = [], [], 0
    for row in session.exec(
        select(BatchTarget)
        .where(col(BatchTarget.batch_id) == batch_id)
        .order_by(col(BatchTarget.audio_id))
    ):
        if row.state == "created":
            ids.append(row.task_id)
        elif row.state == "error":
            errors.append({"audio_id": row.audio_id, "error": row.reason})
        else:
            skipped += 1
    session.commit()
    return dict(created=len(ids), skipped=skipped, task_ids=ids, errors=errors)
