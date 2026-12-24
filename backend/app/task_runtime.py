import asyncio
import sqlite3
from threading import Event
from collections.abc import Callable
from typing import Any, ParamSpec, Protocol, TypeVar, cast

from sqlalchemy import CursorResult, case, func, update
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from .models import now_iso
from .services.errors import ServiceError, error_code_for_detail


class TaskCanceled(Exception):
    """Stop the current attempt without publishing its results."""


class TaskRowProtocol(Protocol):
    # SQLModel exposes scalar values on instances and SQL expressions on the
    # model class. Any is intentional at this generic class/instance boundary.
    id: Any
    status: Any
    created_at: Any
    started_at: Any
    updated_at: Any


TaskRow = TypeVar("TaskRow", bound=TaskRowProtocol)
T = TypeVar("T")
P = ParamSpec("P")


def transition(
    session: Session,
    model: type[TaskRow],
    row_id: int,
    allowed: tuple[str, ...],
    **changes: Any,
) -> bool:
    """Acquire the SQLite writer before reading dependent state. Caller commits."""
    result = session.execute(
        update(model)
        .where(model.id == row_id, model.status.in_(allowed))
        .values(updated_at=now_iso(), **changes)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount == 1


def request_cancel(
    session: Session,
    model: type[TaskRow],
    row_id: int,
    *,
    review: bool = False,
) -> tuple[TaskRow | None, bool]:
    running = model.status == "running"
    changed = transition(
        session,
        model,
        row_id,
        ("pending", "running", "awaiting_review") if review else ("pending", "running"),
        status=case((running, "cancel_requested"), else_="canceled"),
        finished_at=case((running, None), else_=now_iso()),
    )
    return session.get(model, row_id, populate_existing=True), changed


def finish_run(
    session: Session,
    model: type[TaskRow],
    row_id: int,
    status: str,
    error: Exception | None,
) -> None:
    """Complete only a live run. Cancellation takes precedence over a late result."""
    timestamp = now_iso()
    if not transition(
        session,
        model,
        row_id,
        ("running",),
        status=status,
        finished_at=timestamp,
        error_message=str(error) if error else None,
        error_code=(error.code if isinstance(error, ServiceError) else error_code_for_detail(str(error)))
        if error
        else None,
    ):
        transition(
            session,
            model,
            row_id,
            ("cancel_requested",),
            status="canceled",
            finished_at=timestamp,
            error_message=None,
            error_code=None,
        )


def claim_next_pending(
    session: Session,
    model: type[TaskRow],
    *,
    preserve_started_at: bool = False,
) -> TaskRow | None:
    row_id = session.exec(
        select(model.id).where(model.status == "pending").order_by(model.created_at, model.id).limit(1)
    ).first()
    if row_id is None:
        return None

    timestamp = now_iso()
    started_at: Any = func.coalesce(model.started_at, timestamp) if preserve_started_at else timestamp
    claimed = transition(
        session,
        model,
        row_id,
        ("pending",),
        status="running",
        started_at=started_at,
    )
    session.commit()
    return session.get(model, row_id, populate_existing=True) if claimed else None


async def run_blocking(fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Keep one bounded unit in flight per worker and drain it on shutdown.

    Each function owns its session. A canceled coroutine must not leave a detached
    database writer running across a subsequent worker start.
    """
    pending = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        await asyncio.gather(pending, return_exceptions=True)
        raise


background_shutdown = Event()


def _busy(error: OperationalError) -> bool:
    code = getattr(error.orig, "sqlite_errorcode", 0)
    return (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def retry_task_write(session: Session, write: Callable[[], T]) -> T:
    """Retry an isolated claim or guarded completion, never the work itself."""
    delay = 0.05
    while True:
        try:
            return write()
        except OperationalError as error:
            session.rollback()
            if not _busy(error) or background_shutdown.wait(delay):
                raise
            delay = min(delay * 2, 1.0)


async def finalize_with_retry(fn: Callable[P, None], *args: P.args, **kwargs: P.kwargs) -> None:
    """Retain ownership until a guarded terminal write commits or the worker stops."""
    delay = 0.05
    while True:
        try:
            await run_blocking(fn, *args, **kwargs)
            return
        except OperationalError as error:
            if not _busy(error):
                raise
        # Each attempt opens its own session. Shutdown can interrupt the backoff.
        await asyncio.sleep(delay)
        delay = min(delay * 2, 1.0)
