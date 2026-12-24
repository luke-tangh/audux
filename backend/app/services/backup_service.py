import hashlib
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from sqlalchemy import URL, create_engine, delete, func, update
from sqlmodel import Session, select

from .. import db
from ..modules.organization.review import close_finished_steps
from ..task_repository import reconcile_restored_tasks
from ..models import AITask, AgentRun, LibraryHealthTask, OrganizationRun, ScanTask, Setting, TaskBatch
from ..time_utils import utc_now_iso, utc_timestamp_iso
from ..version import APP_VERSION
from .task_state import BUSY_AUDIO_TASK_STATUSES as ACTIVE_STATUSES
from .errors import ServiceError


logger = logging.getLogger(__name__)

BACKUPS_DIR = db.BACKUPS_DIR
PENDING_RESTORE_PATH = db.APP_DATA_DIR / "pending-database-restore.json"
RESTORE_RESULT_PATH = db.APP_DATA_DIR / "database-restore-result.json"

SAFE_SNAPSHOT_ID = re.compile(r"^[A-Za-z0-9._-]+\.sqlite$")
MAX_BACKUP_NAME_LENGTH = 80
MIN_RESTORE_FREE_SPACE = 16 * 1024 * 1024
RESTORE_STATE_LOCK = threading.RLock()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            temporary.chmod(0o600)
        except OSError:
            logger.debug("Could not restrict file permissions: %s", temporary)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Invalid restore state file: {path.name}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"Invalid restore state file: {path.name}")
    return value


def _manifest_path(snapshot_path: Path) -> Path:
    return snapshot_path.with_suffix(snapshot_path.suffix + ".json")


def _snapshot_path(snapshot_id: str, *, require_exists: bool = True) -> Path:
    if (
        not snapshot_id
        or Path(snapshot_id).name != snapshot_id
        or not SAFE_SNAPSHOT_ID.fullmatch(snapshot_id)
    ):
        raise ServiceError(
            400,
            "Invalid database backup id",
            code="backup.invalid_id",
        )

    root = BACKUPS_DIR.resolve()
    candidate = BACKUPS_DIR / snapshot_id
    if candidate.is_symlink():
        raise ServiceError(
            400,
            "Invalid database backup id",
            code="backup.invalid_id",
        )

    resolved = candidate.resolve()
    if resolved.parent != root:
        raise ServiceError(
            400,
            "Invalid database backup id",
            code="backup.invalid_id",
        )
    if require_exists and not resolved.is_file():
        raise ServiceError(
            404,
            "Database backup not found",
            code="backup.not_found",
        )
    return resolved


def _database_path_for_session(session: Session) -> Path:
    database = session.get_bind().url.database
    if not database or database == ":memory:":
        raise ServiceError(
            503,
            "Database backup requires a file-backed SQLite database",
            code="backup.file_database_required",
        )
    return Path(database).resolve()


def _snapshot_bytes(source: Path) -> int:
    """SQLite backup copies the logical database, including committed WAL pages."""
    with closing(db.open_readonly(source)) as reader:
        reader.execute("BEGIN")
        pages = reader.execute("PRAGMA page_count").fetchone()[0]
        page_size = reader.execute("PRAGMA page_size").fetchone()[0]
        return int(pages * page_size)


def _normalize_name(name: str | None, fallback: str) -> str:
    normalized = " ".join((name or "").split()).strip()
    if not normalized:
        return fallback
    if len(normalized) > MAX_BACKUP_NAME_LENGTH:
        raise ServiceError(
            422,
            f"Database backup name must not exceed {MAX_BACKUP_NAME_LENGTH} characters",
            code="backup.name_too_long",
            params={"max": MAX_BACKUP_NAME_LENGTH},
        )
    return normalized


def _snapshot_kind(snapshot_id: str) -> str:
    if ".pre-restore-" in snapshot_id:
        return "pre_restore"
    if ".pre-update-" in snapshot_id:
        return "pre_update"
    return "manual"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _has_unsealed_changes(path: Path) -> bool:
    for suffix in ("-wal", "-journal"):
        try:
            if path.with_name(path.name + suffix).stat().st_size:
                return True
        except FileNotFoundError:
            continue
    return False


def _integrity_error(path: Path) -> str | None:
    try:
        if _has_unsealed_changes(path):
            return "Backup has unmerged database changes"
        with closing(db.open_readonly(path)) as connection:
            result = connection.execute("PRAGMA quick_check").fetchone()
    except (OSError, sqlite3.Error):
        logger.exception("Could not check backup integrity")
        return "Unable to check backup integrity"
    if result is None or result[0] != "ok":
        return "Backup integrity check failed"
    return None


def _read_manifest(snapshot_path: Path) -> dict[str, Any]:
    path = _manifest_path(snapshot_path)
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_manifest(snapshot_path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_json(_manifest_path(snapshot_path), payload)


def _schema_state(path: Path) -> tuple[int | None, str | None]:
    try:
        return db._database_schema_version(path), None
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        logger.exception("Could not read backup schema")
        return None, "Unable to read backup schema"


def _compatibility_error(
    schema_version: int | None,
    schema_error: str | None,
) -> str | None:
    if schema_error:
        return schema_error
    if schema_version is None:
        return "Backup does not contain an application database"
    if schema_version != db.CURRENT_SCHEMA_VERSION:
        return (
            f"Backup schema v{schema_version} does not match required "
            f"v{db.CURRENT_SCHEMA_VERSION}"
        )
    return None


def _snapshot_record(snapshot_path: Path) -> dict[str, Any]:
    manifest = _read_manifest(snapshot_path)
    stat = snapshot_path.stat()
    schema_version, schema_error = _schema_state(snapshot_path)
    compatibility_error = _compatibility_error(
        schema_version,
        schema_error,
    )
    integrity_status = str(manifest.get("integrity_status") or "unchecked")
    integrity_error = "Backup integrity check failed" if manifest.get("integrity_error") else None
    if integrity_status == "valid" and manifest.get("size_bytes") != stat.st_size:
        integrity_status = "unchecked"
        integrity_error = "Backup size changed after validation"

    return {
        "id": snapshot_path.name,
        "name": str(manifest.get("name") or snapshot_path.stem),
        "kind": str(manifest.get("kind") or _snapshot_kind(snapshot_path.name)),
        "created_at": str(
            manifest.get("created_at") or utc_timestamp_iso(stat.st_mtime)
        ),
        "app_version": manifest.get("app_version"),
        "schema_version": schema_version,
        "size_bytes": stat.st_size,
        "integrity_status": integrity_status,
        "integrity_error": integrity_error,
        "sha256": manifest.get("sha256"),
        "restore_compatible": compatibility_error is None
        and integrity_status != "invalid",
        "compatibility_error": compatibility_error,
    }


def _validated_snapshot(snapshot_id: str, *, refreshed_safety: bool = False) -> tuple[Path, dict[str, Any]]:
    snapshot_path = _snapshot_path(snapshot_id)
    error = _integrity_error(snapshot_path)
    record = _snapshot_record(snapshot_path)
    digest = _sha256(snapshot_path) if not error else None
    # A verification must never bless a substituted file or discard the trusted digest.
    if record["sha256"] and not refreshed_safety and digest != record["sha256"]:
        record.update(integrity_status="invalid", restore_compatible=False,
                      integrity_error=error or "Backup contents changed after creation")
        return snapshot_path, record
    record["integrity_status"] = "invalid" if error else "valid"
    record["integrity_error"] = error
    record["sha256"] = digest
    record["restore_compatible"] = bool(
        not error and record["compatibility_error"] is None
    )
    manifest = {
        **_read_manifest(snapshot_path),
        "name": record["name"],
        "kind": record["kind"],
        "created_at": record["created_at"],
        "app_version": record["app_version"],
        "schema_version": record["schema_version"],
        "size_bytes": record["size_bytes"],
        "integrity_status": record["integrity_status"],
        "integrity_error": error,
        "sha256": record["sha256"],
        "validated_at": utc_now_iso(),
    }
    _write_manifest(snapshot_path, manifest)
    return snapshot_path, record


def _create_snapshot_from_path(
    source_path: Path,
    *,
    name: str,
    kind: str,
) -> dict[str, Any]:
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = utc_now_iso().replace("-", "").replace(":", "").replace(".", "")
    snapshot_id = f"database.{kind.replace('_', '-')}-{timestamp}Z-{uuid.uuid4().hex[:8]}.sqlite"
    snapshot_path = _snapshot_path(snapshot_id, require_exists=False)
    db._verified_sqlite_backup(source_path, snapshot_path)
    schema_version, schema_error = _schema_state(snapshot_path)
    if schema_error:
        snapshot_path.unlink(missing_ok=True)
        raise RuntimeError(schema_error)
    stat = snapshot_path.stat()
    manifest = {
        "name": name,
        "kind": kind,
        "created_at": utc_now_iso(),
        "app_version": APP_VERSION,
        "schema_version": schema_version,
        "size_bytes": stat.st_size,
        "integrity_status": "valid",
        "integrity_error": None,
        "sha256": _sha256(snapshot_path),
        "validated_at": utc_now_iso(),
    }
    try:
        _write_manifest(snapshot_path, manifest)
    except Exception:
        snapshot_path.unlink(missing_ok=True)
        raise
    return _snapshot_record(snapshot_path)


def list_database_backups() -> list[dict[str, Any]]:
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for path in BACKUPS_DIR.glob("*.sqlite"):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            rows.append(_snapshot_record(path.resolve()))
        except OSError:
            logger.warning("Could not inspect database backup: %s", path, exc_info=True)
    return sorted(rows, key=lambda row: row["created_at"], reverse=True)


def create_database_backup(session: Session, name: str | None = None) -> dict[str, Any]:
    source_path = _database_path_for_session(session)
    return _create_snapshot_from_path(
        source_path,
        name=_normalize_name(name, "手动备份"),
        kind="manual",
    )


def prepare_application_update(
    session: Session,
    target_version: str,
) -> dict[str, Any]:
    """Create a verified restore point immediately before installing an update."""
    target_version = target_version.strip()
    with RESTORE_STATE_LOCK:
        (
            active_ai_tasks,
            active_scan_tasks,
            active_health_tasks,
            active_agent_runs,
            active_organization_runs,
        ) = active_task_counts(session)
        active_total = sum(
            (
                active_ai_tasks,
                active_scan_tasks,
                active_health_tasks,
                active_agent_runs,
                active_organization_runs,
            )
        )
        if active_total:
            raise ServiceError(
                409,
                "Finish or cancel active work before updating the application",
                code="update.active_tasks",
                params={
                    "count": active_total,
                    "ai_tasks": active_ai_tasks,
                    "scan_tasks": active_scan_tasks,
                    "health_tasks": active_health_tasks,
                    "agent_runs": active_agent_runs,
                    "organization_runs": active_organization_runs,
                },
            )
        if PENDING_RESTORE_PATH.exists():
            raise ServiceError(
                409,
                "Apply or cancel the pending database restore before updating",
                code="update.restore_pending",
            )

        source_path = _database_path_for_session(session)
        current_size = _snapshot_bytes(source_path)
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(BACKUPS_DIR).free
        required_bytes = current_size + MIN_RESTORE_FREE_SPACE
        if free_bytes < required_bytes:
            raise ServiceError(
                409,
                "Not enough free disk space for an update safety snapshot",
                code="update.insufficient_space",
                params={
                    "required_bytes": required_bytes,
                    "free_bytes": free_bytes,
                },
            )

        backup = _create_snapshot_from_path(
            source_path,
            name=f"升级到 {target_version} 前自动安全快照",
            kind="pre_update",
        )
        return {
            "ok": True,
            "current_version": APP_VERSION,
            "target_version": target_version,
            "backup": backup,
        }


def validate_database_backup(snapshot_id: str) -> dict[str, Any]:
    with RESTORE_STATE_LOCK:
        _, record = _validated_snapshot(snapshot_id)
        return record


def _pending_request() -> dict[str, Any] | None:
    try:
        return _read_json(PENDING_RESTORE_PATH)
    except RuntimeError as error:
        raise ServiceError(
            500,
            "Invalid pending database restore request",
            code="backup.restore_state_invalid",
        ) from error


def delete_database_backup(snapshot_id: str) -> dict[str, Any]:
    with RESTORE_STATE_LOCK:
        snapshot_path = _snapshot_path(snapshot_id)
        pending = _pending_request()
        protected = {
            pending.get("snapshot_id") if pending else None,
            pending.get("safety_snapshot_id") if pending else None,
        }
        if snapshot_id in protected:
            raise ServiceError(
                409,
                "Database backup is required by the pending restore",
                code="backup.pending_snapshot",
            )
        snapshot_path.unlink()
        _manifest_path(snapshot_path).unlink(missing_ok=True)
        return {"ok": True, "id": snapshot_id}


def active_task_counts(
    session: Session, *, include_review: bool = True
) -> tuple[int, int, int, int, int]:
    def count(model) -> int:
        statuses = (
            ACTIVE_STATUSES | {"awaiting_review"}
            if include_review and model is OrganizationRun
            else ACTIVE_STATUSES
        )
        return session.exec(select(func.count()).select_from(model).where(model.status.in_(statuses))).one()

    return count(AITask), count(ScanTask), count(LibraryHealthTask), count(AgentRun), count(OrganizationRun)


_RESTORED_MODEL_WORK = (AITask, AgentRun, OrganizationRun)


def _snapshot_queue(path: Path) -> dict[str, int]:
    # Only the switched copy may be changed. Never mutate the snapshot or rollback copy.
    slots = ", ".join("?" for _ in ACTIVE_STATUSES)
    with closing(db.open_readonly(path)) as source:
        return {
            model.__tablename__: source.execute(
                f"SELECT count(*) FROM {model.__tablename__} WHERE status IN ({slots})",
                tuple(ACTIVE_STATUSES),
            ).fetchone()[0]
            for model in _RESTORED_MODEL_WORK
        }


def _stop_restored_work(stage: Path) -> None:
    """Sanitize the private copy before any process can see it as the live library."""
    timestamp = utc_now_iso()
    engine = create_engine(URL.create("sqlite", database=str(stage)))
    try:
        with Session(engine) as session, session.begin():
            session.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
            _cancel_model_work(session, timestamp)
    finally:
        engine.dispose()
    # The renamed file must contain the whole transaction, independently of sidecars.
    with closing(sqlite3.connect(stage)) as connection:
        if connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise RuntimeError("Could not seal the restored database")
    if _integrity_error(stage):
        raise RuntimeError("Restored database failed verification")


def _cancel_model_work(session: Session, timestamp: str) -> None:
    db.reserve_writer(session)
    reconcile_restored_tasks(session, timestamp)
    for model in _RESTORED_MODEL_WORK:
        session.execute(
            update(model).where(model.status.in_(ACTIVE_STATUSES))
            .values(status="canceled", finished_at=timestamp, updated_at=timestamp)
        )
    # Do not restore unconsumed submission confirmations.
    close_finished_steps(session)
    session.execute(delete(TaskBatch))
    # Restoring provider configuration must never restore permission to send.
    session.execute(
        update(Setting).where(Setting.key.in_([
            "llm.allow_remote_endpoint", "asr.external.allow_remote_endpoint"
        ]), Setting.value != "false").values(value="false", updated_at=timestamp)
    )


def restore_preflight(session: Session, snapshot_id: str) -> dict[str, Any]:
    target, backup = _validated_snapshot(snapshot_id)
    current_path = _database_path_for_session(session)
    current_size = _snapshot_bytes(current_path)
    # Scheduling keeps one safety snapshot. On restart, refreshing that snapshot
    # and staging the restore happen sequentially, so reserve the larger temporary
    # copy in addition to the persistent safety snapshot.
    required_bytes = (
        current_size
        + max(current_size, int(backup["size_bytes"]))
        + MIN_RESTORE_FREE_SPACE
    )
    free_bytes = shutil.disk_usage(BACKUPS_DIR).free
    (
        active_ai_tasks,
        active_scan_tasks,
        active_health_tasks,
        active_agent_runs,
        active_organization_runs,
    ) = active_task_counts(session)

    blockers: list[dict[str, Any]] = []
    snapshot_queue = {}
    if backup["restore_compatible"]:
        try:
            snapshot_queue = _snapshot_queue(target)
        except sqlite3.Error:
            blockers.append({"code": "backup.incompatible", "message": "Cannot inspect snapshot queues"})
    if backup["integrity_status"] != "valid":
        blockers.append(
            {
                "code": "backup.integrity_invalid",
                "message": backup["integrity_error"] or "Backup integrity check failed",
            }
        )
    if not backup["restore_compatible"]:
        blockers.append(
            {
                "code": "backup.incompatible",
                "message": backup["compatibility_error"] or "Backup is incompatible",
            }
        )
    if (
        active_ai_tasks
        or active_scan_tasks
        or active_health_tasks
        or active_agent_runs
        or active_organization_runs
    ):
        blockers.append(
            {
                "code": "backup.active_tasks",
                "message": "Finish or cancel active AI, ASR, Agent, organization, scan and library health tasks before restoring",
                "params": {
                    "ai_tasks": active_ai_tasks,
                    "scan_tasks": active_scan_tasks,
                    "health_tasks": active_health_tasks,
                    "agent_runs": active_agent_runs,
                    "organization_runs": active_organization_runs,
                },
            }
        )
    if free_bytes < required_bytes:
        blockers.append(
            {
                "code": "backup.insufficient_space",
                "message": "Not enough free disk space for a safe restore",
                "params": {"required_bytes": required_bytes, "free_bytes": free_bytes},
            }
        )
    if PENDING_RESTORE_PATH.exists():
        blockers.append(
            {
                "code": "backup.restore_pending",
                "message": "Another database restore is already pending",
            }
        )

    return {
        "ok": not blockers,
        "backup": backup,
        "blockers": blockers,
        "snapshot_queue": snapshot_queue,
        "active_ai_tasks": active_ai_tasks,
        "active_scan_tasks": active_scan_tasks,
        "active_health_tasks": active_health_tasks,
        "active_agent_runs": active_agent_runs,
        "active_organization_runs": active_organization_runs,
        "required_bytes": required_bytes,
        "free_bytes": free_bytes,
        "restart_required": True,
    }


def schedule_database_restore(session: Session, snapshot_id: str, expected_sha256: str) -> dict[str, Any]:
    with RESTORE_STATE_LOCK:
        preflight = restore_preflight(session, snapshot_id)
        if not expected_sha256 or preflight["backup"]["sha256"] != expected_sha256:
            raise ServiceError(409, "Backup changed after preflight", "backup.snapshot_changed")
        if not preflight["ok"]:
            raise ServiceError(
                409,
                "Database restore preflight failed",
                code="backup.preflight_failed",
                params={"blockers": preflight["blockers"]},
            )

        current_path = _database_path_for_session(session)
        safety = _create_snapshot_from_path(
            current_path,
            name="恢复前自动安全快照",
            kind="pre_restore",
        )
        backup = preflight["backup"]
        request = {
            "schema_version": 1,
            "phase": "pending",
            "snapshot_id": snapshot_id,
            "snapshot_sha256": backup["sha256"],
            "safety_snapshot_id": safety["id"],
            "requested_at": utc_now_iso(),
            "app_version": APP_VERSION,
        }
        try:
            _atomic_write_json(PENDING_RESTORE_PATH, request)
        except Exception:
            # The safety snapshot is intentionally retained even if scheduling fails.
            logger.exception("Could not write pending database restore request")
            raise
        return {
            "status": "pending",
            "snapshot_id": snapshot_id,
            "safety_snapshot_id": safety["id"],
            "requested_at": request["requested_at"],
            "restart_required": True,
        }


def cancel_pending_database_restore() -> dict[str, Any]:
    with RESTORE_STATE_LOCK:
        if not PENDING_RESTORE_PATH.exists():
            raise ServiceError(
                404,
                "No database restore is pending",
                code="backup.no_restore_pending",
            )
        PENDING_RESTORE_PATH.unlink()
        return {"ok": True}


def get_database_restore_status() -> dict[str, Any]:
    pending = _pending_request()
    if pending:
        pending.pop("restore_error", None)
    try:
        last_result = _read_json(RESTORE_RESULT_PATH)
    except RuntimeError:
        logger.warning("Ignoring invalid database restore result", exc_info=True)
        last_result = None
    # Existing on-disk records may include internal exception details.
    if last_result and last_result.get("error"):
        last_result["error"] = {
            "rolled_back": "Restore failed. The previous database was recovered.",
            "rollback_failed": "Database restore and automatic rollback both failed.",
        }.get(last_result.get("status"), "Database restore failed.")
    return {
        "pending": pending,
        "last_result": last_result,
    }


def _remove_database_sidecars(database_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        database_path.with_name(database_path.name + suffix).unlink(missing_ok=True)


def _replace_database_from_snapshot(
    snapshot_path: Path, *, expected_hash: str, restore: bool = False
) -> None:
    # SQLite backup() would incorporate WAL pages outside the approved digest.
    if _has_unsealed_changes(snapshot_path):
        raise RuntimeError("Backup has unmerged database changes")
    stage = tempfile.NamedTemporaryFile(dir=db.DB_PATH.parent, suffix=".sqlite", delete=False)
    stage_path = Path(stage.name)
    try:
        with stage, snapshot_path.open("rb") as source:
            shutil.copyfileobj(source, stage)
        if _has_unsealed_changes(snapshot_path):
            raise RuntimeError("Backup changed during restore")
        _validate_restore_source(stage_path, expected_hash)
        if restore:
            _stop_restored_work(stage_path)
        db.engine.dispose()
        _remove_database_sidecars(db.DB_PATH)
        stage_path.replace(db.DB_PATH)
    finally:
        _remove_database_sidecars(stage_path)
        stage_path.unlink(missing_ok=True)


def _record_restore_result(
    *,
    status: str,
    request: dict[str, Any],
    error: str | None = None,
) -> None:
    _atomic_write_json(
        RESTORE_RESULT_PATH,
        {
            "status": status,
            "snapshot_id": request.get("snapshot_id"),
            "safety_snapshot_id": request.get("safety_snapshot_id"),
            "requested_at": request.get("requested_at"),
            "completed_at": utc_now_iso(),
            "error": error,
        },
    )


def _save_restore_phase(request: dict[str, Any], phase: str) -> None:
    _atomic_write_json(PENDING_RESTORE_PATH, {**request, "phase": phase})
    request["phase"] = phase


def _validate_restore_source(path: Path, expected_hash: str | None) -> None:
    if not expected_hash or _sha256(path) != expected_hash:
        raise RuntimeError("Restore backup changed after preflight")
    error = _integrity_error(path)
    if error:
        raise RuntimeError(f"Restore backup validation failed: {error}")
    error = _compatibility_error(*_schema_state(path))
    if error:
        raise RuntimeError(error)


def _restore_target(request: dict[str, Any], safety_path: Path) -> Path:
    snapshot_path = _snapshot_path(str(request.get("snapshot_id") or ""))
    if snapshot_path == safety_path:
        raise RuntimeError("Restore requires a separate safety copy")
    _validate_restore_source(snapshot_path, request.get("snapshot_sha256"))
    return snapshot_path


def _rollback_restore(request: dict[str, Any], safety_path: Path) -> None:
    try:
        _validate_restore_source(safety_path, request["safety_sha256"])
        _replace_database_from_snapshot(safety_path, expected_hash=request["safety_sha256"])
        db.create_db_and_tables()
    except Exception as error:
        _record_restore_result(status="rollback_failed", request=request, error=str(error))
        # Keep the request and the immutable recovery copy for another startup.
        raise RuntimeError("Database restore and automatic rollback both failed") from error
    _record_restore_result(status="rolled_back", request=request, error=request.get("restore_error"))
    PENDING_RESTORE_PATH.unlink(missing_ok=True)


def initialize_database_with_pending_restore() -> None:
    """Apply a scheduled restore before normal connections and roll back on failure."""
    # A read failure can occur on either side of the switch. Keep the intent and
    # both databases intact, and let startup fail before any workers can run.
    request = _read_json(PENDING_RESTORE_PATH)
    if request is None:
        db.create_db_and_tables()
        return

    # A pending restore from another build must not replace an incompatible
    # live library or consume the request before the matching build can open it.
    db.require_compatible_database(db.DB_PATH)

    # Older v1 requests recorded only the refresh timestamp before switching.
    # Never copy a possibly restored live database over that recovery point.
    phase = request.get("phase", "prepared" if request.get("safety_refreshed_at") else "pending")
    if request.get("schema_version") != 1 or phase not in {
        "pending", "prepared", "switched", "rollback",
    }:
        raise RuntimeError("Unsupported pending restore request")
    if phase == "pending" and db._database_schema_version(db.DB_PATH) is None:
        raise RuntimeError("Cannot refresh the safety snapshot without a live database")
    try:
        safety_path = _snapshot_path(str(request.get("safety_snapshot_id") or ""))
        if phase == "pending":
            snapshot_path = _restore_target(request, safety_path)
            # The scheduled safety copy is already on disk. Allow for its replacement
            # and for staging the target even if the live library has grown since then.
            live_size = _snapshot_bytes(db.DB_PATH)
            growth = max(0, live_size - safety_path.stat().st_size)
            needed = max(live_size, growth + snapshot_path.stat().st_size) + MIN_RESTORE_FREE_SPACE
            if shutil.disk_usage(BACKUPS_DIR).free < needed:
                raise RuntimeError("Not enough space to refresh the restore safety copy")
            # Include edits committed between scheduling and the actual restart.
            db._verified_sqlite_backup(db.DB_PATH, safety_path)
            _, safety = _validated_snapshot(safety_path.name, refreshed_safety=True)
            if not safety["restore_compatible"]:
                raise RuntimeError("Restore safety snapshot is invalid")
            request["safety_sha256"] = safety["sha256"]
            request["safety_refreshed_at"] = utc_now_iso()
            _save_restore_phase(request, "prepared")
        else:
            if "phase" not in request:
                request["safety_sha256"] = _read_manifest(safety_path).get("sha256")
            _validate_restore_source(safety_path, request.get("safety_sha256"))
    except Exception as error:
        if phase != "pending":
            # If the switch may already have happened, preserve both copies.
            raise RuntimeError("Cannot resume database restore safely") from error
        logger.exception("Database restore request failed before database replacement")
        _record_restore_result(status="failed", request=request, error=str(error))
        PENDING_RESTORE_PATH.unlink(missing_ok=True)
        db.create_db_and_tables()
        return

    if phase == "rollback":
        _rollback_restore(request, safety_path)
        return
    try:
        # No workers or user writes are admitted until the request is removed.
        # Rebuild interrupted switches from the verified source, never a blank DB.
        if phase in {"prepared", "switched"}:
            snapshot_path = _restore_target(request, safety_path)
        _replace_database_from_snapshot(snapshot_path, expected_hash=request["snapshot_sha256"], restore=True)
        _save_restore_phase(request, "switched")
        if db._database_schema_version(db.DB_PATH) != db.CURRENT_SCHEMA_VERSION:
            raise RuntimeError("Restored database is missing or invalid")
        db.create_db_and_tables()
    except Exception as error:
        logger.exception("Database replacement or initialization failed; rolling back")
        request["restore_error"] = str(error)
        _save_restore_phase(request, "rollback")
        _rollback_restore(request, safety_path)
        return

    _record_restore_result(status="succeeded", request=request)
    PENDING_RESTORE_PATH.unlink(missing_ok=True)
    logger.info("Database restore completed snapshot=%s", request["snapshot_id"])
