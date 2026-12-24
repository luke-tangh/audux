"""In-process interruption of the SQLite reader owned by an Agent run."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Event, Lock

from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from ...task_runtime import TaskCanceled

_lock = Lock()
_readers: dict[tuple[object, int], Event] = {}


def interrupt_search(session: Session, run_id: int) -> None:
    # The committed status remains authoritative even outside the search window.
    with _lock:
        signal = _readers.get((session.get_bind(), run_id))
        if signal is not None:
            signal.set()


@contextmanager
def search_snapshot(session: Session, run_id: int) -> Iterator[None]:
    key = session.get_bind(), run_id
    signal = Event()
    connection = session.connection()
    reader = connection.connection.driver_connection
    if not isinstance(reader, sqlite3.Connection):
        raise RuntimeError("Audux requires a SQLite connection")
    with _lock:
        _readers[key] = signal
    try:
        if not reader.in_transaction:
            connection.exec_driver_sql("BEGIN")
        reader.set_progress_handler(signal.is_set, 2000)
        yield
        if signal.is_set():
            raise TaskCanceled()
    except OperationalError as error:
        if signal.is_set() and getattr(error.orig, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise TaskCanceled() from error
        raise
    finally:
        reader.set_progress_handler(None, 0)
        with _lock:
            _readers.pop(key, None)
