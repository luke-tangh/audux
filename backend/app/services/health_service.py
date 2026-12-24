"""Library health summaries and health-check execution orchestration."""

from collections import OrderedDict, defaultdict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, Thread
from uuid import uuid4
from weakref import WeakKeyDictionary

from sqlalchemy import case, func, or_
from sqlalchemy.orm import defer, load_only
from sqlmodel import Session, select

from ..db import id_values
from ..logger import get_logger
from ..media_probe import SUPPORTED_EXTS
from ..modules.library.portable import is_archive_root
from ..task_runtime import retry_task_write, transition
from ..models import AudioItem, LibraryHealthTask, LibraryRoot, ScanTask, now_iso, audio_title
from .duplicate_detection_service import DUPLICATE_PAGE_SIZE, low_cost_duplicate_groups, run_duplicate_hash
from .health_task_service import (
    recover_failed_claim,
    finish_task as _finish_task,
    list_health_tasks,
    serialize_health_task,
    task_cancel_requested as _task_cancel_requested,
    update_task_progress as _update_task_progress,
)
from .errors import ServiceError
from .media_paths import path_within_configured_root as _path_within_configured_root, probe_media
from .task_state import parse_task_json


logger = get_logger(__name__)
KNOWN_AUDIO_EXTS = SUPPORTED_EXTS | {
    ".aac",
    ".aiff",
    ".alac",
    ".amr",
    ".ape",
    ".caf",
    ".mka",
    ".opus",
    ".wma",
}
MAX_UNSUPPORTED_EXAMPLES = 8
MAX_MISSING_ITEMS = 200


def _latest_scan_state(session: Session) -> tuple[dict[int, ScanTask], dict[int, int]]:
    ranked = select(
        ScanTask.id,
        func.row_number().over(partition_by=ScanTask.root_id,
                               order_by=(ScanTask.created_at.desc(), ScanTask.id.desc())).label("position"),
        func.sum(case((ScanTask.status == "failed", 1), else_=0)).over(
            partition_by=ScanTask.root_id
        ).label("failures"),
    ).subquery()
    rows = session.exec(select(ScanTask, ranked.c.failures).join(
        ranked, ScanTask.id == ranked.c.id
    ).where(ranked.c.position == 1))
    latest, failures = {}, {}
    for task, count in rows:
        latest[task.root_id] = task
        failures[task.root_id] = count
    return latest, failures


def _health_items(session: Session) -> list[AudioItem]:
    fields = (
        AudioItem.id, AudioItem.file_path, AudioItem.file_name, AudioItem.file_size,
        AudioItem.library_root_id, AudioItem.title_user, AudioItem.title_original,
        AudioItem.author_user, AudioItem.author_original, AudioItem.duration_seconds,
        AudioItem.is_missing, AudioItem.updated_at, AudioItem.scan_stamp,
    )
    return list(session.exec(select(AudioItem).options(load_only(*fields)).order_by(AudioItem.id)))


def _missing(item: AudioItem) -> bool:
    if is_archive_root(item.file_path):
        return True
    observed = probe_media(Path(item.file_path), item.scan_stamp)
    return item.is_missing if observed is None else observed is not True


def _base_root_summaries(session: Session, counts: dict) -> list[dict]:
    roots = session.exec(select(LibraryRoot).order_by(LibraryRoot.created_at)).all()
    latest_scans, failure_counts = _latest_scan_state(session)
    summaries = []
    for root in roots:
        total, missing = counts.get(root.id, (0, 0))
        latest = latest_scans.get(int(root.id)) if root.id is not None else None
        summaries.append(
            {
                "root": root.model_dump(),
                "path_available": Path(root.path).is_dir(),
                "database_total": total,
                "available": total - missing,
                "missing": missing,
                "unsupported_count": None,
                "unsupported_examples": [],
                "supported_files_on_disk": None,
                "failed_scan_count": failure_counts.get(int(root.id or 0), 0),
                "latest_scan": latest.model_dump() if latest else None,
            }
        )
    return summaries


@dataclass(frozen=True)
class _MissingSnapshot:
    key: str
    generation: tuple
    restored: tuple[int, ...]
    changed: frozenset[int]


# Store only exceptional IDs. Pages always read counts and records from SQLite.
_snapshots = WeakKeyDictionary()
_snapshot_lock = Lock()


def _observations(session, predicate, task_id, key):
    engine = session.get_bind()
    generation = (task_id, *session.exec(
        select(func.count(), func.max(AudioItem.id), func.max(AudioItem.updated_at))
        .where(predicate)
    ).one())
    with _snapshot_lock:
        cache = _snapshots.setdefault(engine, OrderedDict())
        previous = cache.get(key)
        if previous and previous.generation == generation:
            return previous

    restored, changed = [], set()
    candidates = select(AudioItem.id, AudioItem.file_path, AudioItem.scan_stamp).where(
        predicate
    ).execution_options(yield_per=250)
    for aid, path, stamp in session.exec(candidates):
        if is_archive_root(path):
            continue
        observed = probe_media(Path(path), stamp)
        if observed is True:
            restored.append(aid)
        elif observed == "changed":
            changed.add(aid)
    snapshot = _MissingSnapshot(uuid4().hex, generation, tuple(restored), frozenset(changed))
    with _snapshot_lock:
        cache[snapshot.key] = snapshot
        if len(cache) > 8:
            cache.popitem(last=False)
    return snapshot


def _missing_page(session: Session, latest: LibraryHealthTask | None, after_id: int, key: str | None):
    # Keep the last check's missing IDs in SQLite, even for an offline volume.
    predicate = AudioItem.is_missing
    if latest:
        document = select(LibraryHealthTask.result_json).where(
            LibraryHealthTask.id == latest.id
        ).scalar_subquery()
        previous = func.json_each(document, "$.missing_audio_ids").table_valued("value")
        predicate = or_(predicate, AudioItem.id.in_(select(previous.c.value)))
    # Reconcile the same candidate set for counts and keyset pagination. Read
    # only IDs and paths here, never load off-page AudioItem objects.
    if after_id and key is None:
        key = session.info.get("missing_snapshot")
    snapshot = _observations(session, predicate, latest.id if latest else None, key)
    session.info["missing_snapshot"] = snapshot.key
    if snapshot.restored:
        predicate = predicate & AudioItem.id.not_in(id_values(snapshot.restored))
    counts = {
        root_id: [total, count] for root_id, total, count in session.exec(
            select(AudioItem.library_root_id, func.count(), func.count().filter(predicate))
            .group_by(AudioItem.library_root_id)
        )
    }
    page = session.exec(
        select(AudioItem).where(predicate, AudioItem.id > after_id)
        .order_by(AudioItem.id).limit(MAX_MISSING_ITEMS + 1)
    ).all()
    return counts, page, snapshot


def get_library_health_summary(
    session: Session, *, after_id: int = 0, duplicate_offset: int = 0, missing_snapshot: str | None = None,
) -> dict:
    with session.connection().begin_nested():
        return _summary(session, after_id, duplicate_offset, missing_snapshot)


def _summary(session: Session, after_id: int, duplicate_offset: int, missing_snapshot: str | None) -> dict:
    # Do not send the entire task result a second time in latest_task.
    latest_task = session.exec(
        select(LibraryHealthTask).options(defer(LibraryHealthTask.result_json))
        .where(LibraryHealthTask.task_type == "health_check", LibraryHealthTask.status == "done",
               func.json_valid(LibraryHealthTask.result_json))
        .order_by(LibraryHealthTask.finished_at.desc(), LibraryHealthTask.id.desc()).limit(1)
    ).first()
    latest_result = {}
    duplicate_groups = []
    group_count = 0
    if latest_task:
        result = LibraryHealthTask.result_json
        snapshot, group_count = session.exec(select(
            func.json_remove(result, "$.missing_audio_ids", "$.duplicate_groups"),
            func.coalesce(func.json_array_length(result, "$.duplicate_groups"), 0),
        ).where(LibraryHealthTask.id == latest_task.id)).one()
        latest_result = parse_task_json(snapshot, {})
        if group_count:
            if duplicate_offset >= group_count:
                duplicate_offset = 0
            document = select(result).where(LibraryHealthTask.id == latest_task.id).scalar_subquery()
            groups = func.json_each(document, "$.duplicate_groups").table_valued("key", "value")
            duplicate_groups = [
                parse_task_json(value, {}) for value in session.exec(
                    select(groups.c.value).order_by(groups.c.key)
                    .offset(duplicate_offset).limit(DUPLICATE_PAGE_SIZE)
                )
            ]
    next_offset = duplicate_offset + len(duplicate_groups)
    counts, missing_items, observations = _missing_page(session, latest_task, after_id, missing_snapshot)
    total = sum(row[0] for row in counts.values())
    missing = sum(row[1] for row in counts.values())
    roots = _base_root_summaries(session, counts)
    snapshot_roots = {row["root"]["id"]: row for row in latest_result.get("roots", [])}
    for row in roots:
        snapshot = snapshot_roots.get(row["root"]["id"])
        if snapshot:
            for key in (
                "path_available",
                "unsupported_count",
                "unsupported_examples",
                "supported_files_on_disk",
            ):
                row[key] = snapshot.get(key)

    return {
        "generated_at": latest_result.get("generated_at"),
        "roots": roots,
        "totals": {
            "roots": len(roots),
            "disabled_roots": sum(not row["root"]["is_enabled"] for row in roots),
            "available": total - missing,
            "missing": missing,
            "unsupported": sum(int(row.get("unsupported_count") or 0) for row in roots),
            "scan_failures": sum(int(row["failed_scan_count"]) for row in roots),
            "duplicate_groups": group_count,
            "detached_audio": counts.get(None, (0, 0))[0],
        },
        "missing_snapshot": observations.key,
        "next_missing_id": missing_items[MAX_MISSING_ITEMS - 1].id if len(missing_items) > MAX_MISSING_ITEMS else None,
        "missing_audio": [
            {
                "id": item.id,
                "title": audio_title(item),
                "file_path": item.file_path,
                "library_root_id": item.library_root_id,
                "file_size": item.file_size,
                "duration_seconds": item.duration_seconds,
                "updated_at": item.updated_at,
                "needs_rescan": item.id in observations.changed,
            }
            for item in missing_items[:MAX_MISSING_ITEMS]
        ],
        "duplicate_offset": duplicate_offset if group_count else 0,
        "next_duplicate_offset": next_offset if next_offset < group_count else None,
        "duplicate_groups": duplicate_groups,
        "active_tasks": list_health_tasks(session, limit=0, detail="status"),
        "latest_task": {
            **latest_task.model_dump(exclude={"input_json", "result_json"}), "input": {}, "result": None,
        } if latest_task else None,
    }


def _run_health_check(session: Session, task: LibraryHealthTask) -> dict | None:
    roots = session.exec(select(LibraryRoot).order_by(LibraryRoot.created_at)).all()
    items = _health_items(session)
    items_by_root: dict[int | None, list[AudioItem]] = defaultdict(list)
    for item in items:
        items_by_root[item.library_root_id].append(item)

    processed = 0
    missing_audio_ids: list[int] = []
    root_results = []
    for item in items_by_root.get(None, []):
        if _missing(item):
            missing_audio_ids.append(int(item.id))
        processed += 1
        if processed % 25 == 0:
            _update_task_progress(session, task, processed=processed)
            if _task_cancel_requested(session, int(task.id)):
                return None
    for root in roots:
        if _task_cancel_requested(session, int(task.id)):
            return None
        root_path = Path(root.path).expanduser().resolve()
        root_items = items_by_root.get(root.id, [])
        available = 0
        missing = 0
        for item in root_items:
            is_available = not _missing(item)
            if is_available:
                available += 1
            else:
                missing += 1
                if item.id is not None:
                    missing_audio_ids.append(int(item.id))
            processed += 1
            if processed % 25 == 0:
                _update_task_progress(session, task, processed=processed)
                if _task_cancel_requested(session, int(task.id)):
                    return None

        unsupported_count = 0
        unsupported_examples: list[str] = []
        supported_files = 0
        if root_path.is_dir():
            try:
                for path in root_path.rglob("*"):
                    try:
                        if not path.is_file():
                            continue
                        suffix = path.suffix.lower()
                        if suffix in SUPPORTED_EXTS:
                            supported_files += 1
                        elif suffix in KNOWN_AUDIO_EXTS:
                            unsupported_count += 1
                            if len(unsupported_examples) < MAX_UNSUPPORTED_EXAMPLES:
                                unsupported_examples.append(str(path))
                        processed += 1
                        if processed % 25 == 0:
                            _update_task_progress(session, task, processed=processed)
                            if _task_cancel_requested(session, int(task.id)):
                                return None
                    except OSError:
                        continue
            except OSError:
                pass

        root_results.append(
            {
                "root": root.model_dump(),
                "path_available": root_path.is_dir(),
                "database_total": len(root_items),
                "available": available,
                "missing": missing,
                "unsupported_count": unsupported_count,
                "unsupported_examples": unsupported_examples,
                "supported_files_on_disk": supported_files,
            }
        )
    _update_task_progress(session, task, processed=processed, total=processed)
    return {
        "generated_at": now_iso(),
        "roots": root_results,
        "missing_audio_ids": missing_audio_ids,
        "duplicate_groups": low_cost_duplicate_groups(items),
    }


def schedule_health_task(session: Session, task: LibraryHealthTask) -> dict:
    engine = session.get_bind().engine
    response = serialize_health_task(task)
    task_id = int(task.id)
    session.rollback()
    try:
        Thread(
            target=run_health_task, args=(engine, task_id),
            name=f"library-health-{task_id}", daemon=True,
        ).start()
    except Exception as error:
        def fail_pending():
            transition(session, LibraryHealthTask, task_id, ("pending",),
                       status="failed", finished_at=now_iso(), error_code="health.check_failed",
                       error_message="Could not start the health task")
            session.commit()

        retry_task_write(session, fail_pending)
        raise ServiceError(503, "Could not start the health task", "health.check_failed") from error
    return response


def run_health_task(engine, task_id: int) -> None:
    with Session(engine, expire_on_commit=False) as session:
        started_at = now_iso()

        def claim():
            started = transition(session, LibraryHealthTask, task_id, ("pending",),
                                 status="running", started_at=started_at)
            if not started:
                transition(session, LibraryHealthTask, task_id, ("cancel_requested",),
                           status="canceled", finished_at=now_iso())
            session.commit()
            return started

        try:
            if not retry_task_write(session, claim):
                return
        except Exception:
            session.rollback()
            retry_task_write(session, lambda: recover_failed_claim(session, task_id, started_at))
            logger.exception("Library health task claim failed id=%s", task_id)
            return
        try:
            task = session.get(LibraryHealthTask, task_id)
            if task.task_type == "health_check":
                result = _run_health_check(session, task)
                retry_task_write(session, lambda: _finish_task(
                    session, task, "canceled" if result is None else "done", result=result,
                ))
            else:
                # Duplicate verification and completion share a transaction.
                # After a rollback its results must never be published.
                result = run_duplicate_hash(session, task, _path_within_configured_root)
                _finish_task(session, task, "canceled" if result is None else "done", result=result)
        except Exception as error:
            session.rollback()
            task = session.get(LibraryHealthTask, task_id)
            if task:
                retry_task_write(session, lambda error=error: _finish_task(session, task, "failed", error=error))
            logger.exception("Library health task failed id=%s", task_id)
