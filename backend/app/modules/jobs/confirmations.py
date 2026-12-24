"""Short-lived, single-use confirmations for jobs without paged targets."""

import secrets
import time

from sqlalchemy import CursorResult, delete
from sqlmodel import Session, col

from ...models import TaskBatch
from ...services.errors import ServiceError

PREVIEW_LIFETIME = 24 * 60 * 60


def issue(session: Session, kind: str, binding: str) -> str:
    """Store the input digest server-side. Only the random receipt leaves the server."""
    now = int(time.time())
    session.execute(
        delete(TaskBatch).where(col(TaskBatch.created_at) < now - PREVIEW_LIFETIME)
    )
    receipt = secrets.token_hex(32)
    session.add(
        TaskBatch(id=receipt, kind=kind, provider_revision=binding, created_at=now)
    )
    session.commit()
    return receipt


def consume(
    session: Session, kind: str, receipt: str | None, binding: str, code: str
) -> None:
    """The caller commits the conditional deletion and job admission together."""
    result = session.execute(
        delete(TaskBatch).where(
            col(TaskBatch.id) == receipt,
            col(TaskBatch.kind) == kind,
            col(TaskBatch.provider_revision) == binding,
            col(TaskBatch.created_at) >= time.time() - PREVIEW_LIFETIME,
        )
    )
    if not isinstance(result, CursorResult) or result.rowcount != 1:
        raise ServiceError(
            409, "Preview expired, consumed or changed. Preview again.", code
        )
