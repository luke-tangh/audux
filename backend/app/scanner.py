import stat
from pathlib import Path
from typing import Optional

from sqlmodel import Session, select

from .db import engine
from .task_runtime import retry_task_write, transition
from .models import LibraryRoot, ScanTask, now_iso
from .logger import get_logger
from .services.errors import error_code_for_detail
from .media_probe import (
    SUPPORTED_EXTS,
    get_scan_hash_strategy,
)
from .scan_moves import ObservedFile, relocate_displaced, scan_roots
from .scan_reconciler import (
    flush_imports, missing_candidates, planned_moves, reconcile_audio_candidate, reconcile_missing_items,
)

logger = get_logger(__name__)

INTERRUPTED_SCAN_STATUSES = {"pending", "running", "cancel_requested"}
SCAN_PROGRESS_INTERVAL = 25


class ScanEnumerationError(RuntimeError):
    def __init__(self, message: str, directories: tuple[Path, ...] = ()):
        super().__init__(message)
        self.directories = directories


def _update_scan_task(session: Session, task_id: Optional[int], **kwargs):
    if not task_id:
        return

    def write():
        if not transition(session, ScanTask, task_id, ("pending", "running"), **kwargs):
            if kwargs.get("status") in {"canceled", "done", "failed"}:
                transition(session, ScanTask, task_id, ("cancel_requested",),
                           status="canceled", finished_at=now_iso())
        session.commit()

    if "status" in kwargs:
        retry_task_write(session, write)
    else:
        # A progress commit may also contain media changes. Never retry only
        # the counter after rolling back those changes.
        write()


def _is_scan_canceled(session: Session, task_id: Optional[int]) -> bool:
    if not task_id:
        return False

    with Session(session.get_bind()) as reader:
        status = reader.exec(select(ScanTask.status).where(ScanTask.id == task_id)).first()
        return status in {"canceled", "cancel_requested"}


def _iter_audio_candidates(root_path: Path):
    """
    Streaming audio candidate iterator.

    Avoids materializing the whole library tree before processing. This reduces
    memory usage on large libraries and lets scan cancellation be observed while
    enumeration is still in progress.
    """
    unreadable: list[Path] = []

    def on_error(error: OSError) -> None:
        if not error.filename:
            raise error
        unreadable.append(Path(error.filename))

    try:
        for directory, _, names in root_path.walk(on_error=on_error):
            for name in names:
                path = directory / name
                if path.suffix.lower() not in SUPPORTED_EXTS:
                    continue
                try:
                    if stat.S_ISREG(path.stat().st_mode):
                        yield path
                except FileNotFoundError:
                    continue
        if unreadable:
            raise ScanEnumerationError("Could not enumerate all library folders", tuple(unreadable))
    except OSError as error:
        raise ScanEnumerationError("Failed to enumerate library root") from error


def _readable_candidates(root_path: Path, unreadable: list[Path]):
    try:
        yield from _iter_audio_candidates(root_path)
    except ScanEnumerationError as error:
        if not error.directories:
            raise
        unreadable.extend(error.directories)


def scan_library_root(session: Session, root_id: int, scan_task_id: Optional[int] = None) -> dict:
    root = session.get(LibraryRoot, root_id)
    if not root:
        raise ValueError("Library root not found")

    root_path = Path(root.path).expanduser().resolve()
    if not root_path.exists() or not root_path.is_dir():
        raise ValueError("Invalid library root path")

    if _is_scan_canceled(session, scan_task_id):
        _update_scan_task(
            session,
            scan_task_id,
            status="canceled",
            finished_at=now_iso(),
        )
        return {
            "imported": 0,
            "updated": 0,
            "missing": 0,
        }

    hash_strategy = get_scan_hash_strategy(session)

    imported = 0
    updated = 0
    missing = 0
    processed = 0
    discovered = 0
    unreadable: list[Path] = []
    canceled = False

    # Set running before filesystem enumeration so a cancel request made during
    # large-directory walking cannot be overwritten later.
    _update_scan_task(
        session,
        scan_task_id,
        status="running",
        started_at=now_iso(),
        total_files=0,
        processed_files=0,
        imported=0,
        updated=0,
        missing=0,
        error_message=None,
    )

    logger.info(
        "Scanning root %s, hash_strategy=%s",
        root.path,
        hash_strategy,
    )

    def update_progress(force: bool = False):
        if not scan_task_id:
            return

        if not force and processed % SCAN_PROGRESS_INTERVAL != 0:
            return

        _update_scan_task(
            session,
            scan_task_id,
            total_files=discovered,
            processed_files=processed,
            imported=imported,
            updated=updated,
            missing=missing,
        )

    changes: dict[Path, ObservedFile] = {}

    pending = []
    moves = {}
    candidates = missing_candidates(session, root_id)
    owners = scan_roots(session)
    for file_path in _readable_candidates(root_path, unreadable):
        discovered += 1
        if _is_scan_canceled(session, scan_task_id):
            canceled = True
            break

        result = reconcile_audio_candidate(
            session,
            root_path=root_path,
            candidate=file_path, owners=owners,
            moves=moves,
            changes=changes,
            hash_strategy=hash_strategy,
            pending=pending,
        )
        if result.resolved_path is not None:
            candidates.pop(result.resolved_path, None)
        imported += result.imported
        updated += result.updated
        processed += 1
        if processed % SCAN_PROGRESS_INTERVAL == 0:
            flush_imports(session, pending)
        update_progress()

    if not canceled and not unreadable and changes:
        canceled = _is_scan_canceled(session, scan_task_id)
        if not canceled:
            settled, missing = relocate_displaced(
                session, root_id, changes, lambda: _is_scan_canceled(session, scan_task_id)
            )
            updated += len(settled)
            for path in changes.keys() - settled:
                if _is_scan_canceled(session, scan_task_id):
                    canceled = True
                    break
                result = reconcile_audio_candidate(
                    session, root_path=root_path, candidate=path, owners=owners,
                    hash_strategy=hash_strategy, moves=moves, pending=pending,
                )
                imported += result.imported
                updated += result.updated
                if len(pending) >= SCAN_PROGRESS_INTERVAL:
                    flush_imports(session, pending)

    if not canceled and not unreadable:
        for entry, source_id in planned_moves(
            session, root_id, moves, lambda: _is_scan_canceled(session, scan_task_id)
        ):
            if _is_scan_canceled(session, scan_task_id):
                canceled = True
                break
            result = reconcile_audio_candidate(
                session, root_path=root_path, candidate=entry.path, owners=owners,
                hash_strategy=hash_strategy, decision=(entry, source_id), pending=pending,
            )
            imported += result.imported
            updated += result.updated
            if len(pending) >= SCAN_PROGRESS_INTERVAL:
                flush_imports(session, pending)
    flush_imports(session, pending)
    session.commit()
    if canceled or _is_scan_canceled(session, scan_task_id):
        _update_scan_task(
            session,
            scan_task_id,
            status="canceled",
            total_files=discovered,
            processed_files=processed,
            imported=imported,
            updated=updated,
            missing=missing,
            finished_at=now_iso(),
        )

        logger.info(
            "Scan canceled root=%s imported=%s updated=%s missing=%s",
            root.path,
            imported,
            updated,
            missing,
        )

        return {
            "imported": imported,
            "updated": updated,
            "missing": missing,
        }

    if unreadable:
        for path in list(candidates):
            if any(Path(path).is_relative_to(directory) for directory in unreadable):
                candidates.pop(path)

    newly_missing, canceled = reconcile_missing_items(
        session,
        root_id=int(root.id),
        candidates=candidates,
        complete=not unreadable,
        should_cancel=lambda index: (
            index % SCAN_PROGRESS_INTERVAL == 0
            and _is_scan_canceled(session, scan_task_id)
        ),
    )

    missing += newly_missing
    if canceled:
        session.rollback()

        _update_scan_task(
            session,
            scan_task_id,
            status="canceled",
            total_files=discovered,
            processed_files=processed,
            imported=imported,
            updated=updated,
            missing=missing,
            finished_at=now_iso(),
        )

        logger.info(
            "Scan canceled during missing reconciliation root=%s imported=%s updated=%s missing=%s",
            root.path,
            imported,
            updated,
            missing,
        )

        return {
            "imported": imported,
            "updated": updated,
            "missing": missing,
        }

    session.commit()
    if unreadable:
        update_progress(force=True)
        raise ScanEnumerationError("Could not enumerate all library folders")

    _update_scan_task(
        session,
        scan_task_id,
        status="done",
        total_files=discovered,
        processed_files=processed,
        imported=imported,
        updated=updated,
        missing=missing,
        finished_at=now_iso(),
    )

    logger.info(
        "Scan done root=%s files=%s imported=%s updated=%s missing=%s",
        root.path,
        discovered,
        imported,
        updated,
        missing,
    )

    return {
        "imported": imported,
        "updated": updated,
        "missing": missing,
    }


def recover_interrupted_scan_tasks() -> int:
    """
    FastAPI BackgroundTasks are in-process. If backend exits during a scan,
    pending/running scan_tasks cannot resume automatically, so mark them failed
    with an explicit recovery message.
    """
    recovered = 0

    with Session(engine) as session:
        tasks = session.exec(
            select(ScanTask).where(ScanTask.status.in_(list(INTERRUPTED_SCAN_STATUSES)))
        ).all()

        for task in tasks:
            if task.status == "cancel_requested":
                task.status = "canceled"
            else:
                task.status = "failed"
                task.error_message = task.error_message or "Scan interrupted by backend restart"
                task.error_code = task.error_code or "scan.interrupted"
                task.error_params = task.error_params or "{}"

            task.finished_at = task.finished_at or now_iso()
            task.updated_at = now_iso()
            session.add(task)
            recovered += 1

        if recovered:
            session.commit()
            logger.warning("Recovered interrupted scan tasks count=%s", recovered)

    return recovered


def run_registered_scan(session: Session, root_id: int, task_id: int) -> dict:
    """Finish the admission record on every exit, including enumeration failures."""
    try:
        return scan_library_root(session, root_id, scan_task_id=task_id)
    except Exception as error:
        session.rollback()
        _update_scan_task(
            session, task_id, status="failed", error_message=str(error),
            error_code="scan.incomplete" if isinstance(error, ScanEnumerationError) else error_code_for_detail(str(error)),
            error_params="{}", finished_at=now_iso(),
        )
        raise


def scan_library_root_task(root_id: int, scan_task_id: int):
    with Session(engine) as session:
        try:
            run_registered_scan(session, root_id, scan_task_id)
        except Exception:
            logger.exception("Scan task failed root_id=%s task_id=%s", root_id, scan_task_id)
