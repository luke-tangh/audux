from __future__ import annotations

import hashlib
import io
import json
import platform
import re
import sqlite3
import sys
import time
import uuid
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy import event, func
from sqlmodel import Session, SQLModel, create_engine, select

from .. import db
from ..modules.organization.review import close_finished_steps
from ..models import (
    AgentCitation,
    AgentConversation,
    AgentMessage,
    AgentOperationAuditEvent,
    AgentOperationItem,
    AgentOperationPlan,
    AgentPlanSource,
    AgentRun,
    AgentRunStep,
    AgentScopeMember,
    AgentToolCall,
    AITask,
    AudioItem,
    AudioTag,
    LibraryHealthTask,
    LibraryRoot,
    McpAuditEvent,
    OrganizationAuditEvent,
    OrganizationProposal,
    OrganizationRun,
    OrganizationRunStep,
    OrganizationRunTarget,
    PlaybackEvent,
    Playlist,
    PlaylistItem,
    SavedView,
    ScanTask,
    Setting,
    Tag,
    Transcript,
    TranscriptChapter,
    TranscriptIssue,
    TranscriptSegment,
)
from ..modules.library.portable import PORTABLE_FIELDS, encode_locator, portable_options, validate_locator
from ..modules.retrieval.indexes import stage_index_refresh
from ..schemas import AgentScope, SavedViewQuery
from ..time_utils import utc_now_iso
from ..version import APP_VERSION
from ..worker_supervisor import worker_state_snapshot
from .download_utils import attachment_headers
from .errors import ServiceError
from .task_state import BUSY_AUDIO_TASK_STATUSES

ARCHIVE_FORMAT = "audux-archive"
ARCHIVE_FORMAT_VERSION = 5
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
SAFE_ARCHIVE_ID = re.compile(r"^[A-Za-z0-9._-]+$")
ARCHIVES_DIR = db.EXPORTS_DIR / "archives"
IMPORTS_DIR = db.APP_DATA_DIR / "archive-imports"

TABLE_MODELS = [
    PlaybackEvent,
    Tag,
    AudioTag,
    Playlist,
    PlaylistItem,
    SavedView,
    Transcript,
    TranscriptSegment,
    TranscriptChapter,
    TranscriptIssue,
    AgentConversation,
    AgentMessage,
    AgentRun,
    AgentScopeMember,
    AgentRunStep,
    AgentToolCall,
    AgentCitation,
    AgentOperationPlan,
    AgentPlanSource,
    AgentOperationItem,
    AgentOperationAuditEvent,
    McpAuditEvent,
    OrganizationRun,
    OrganizationRunTarget,
    OrganizationRunStep,
    OrganizationProposal,
    OrganizationAuditEvent,
]
MODEL_BY_TABLE = {model.__tablename__: model for model in TABLE_MODELS}
EXPECTED_ARCHIVE_TABLES = {
    "library_roots",
    "audio_items",
    *MODEL_BY_TABLE.keys(),
}


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_path(root: Path, archive_id: str, suffix: str) -> Path:
    if not SAFE_ARCHIVE_ID.fullmatch(archive_id) or Path(archive_id).name != archive_id:
        raise ServiceError(400, "Invalid archive id", "archive.invalid_id")
    path = (root / f"{archive_id}{suffix}").resolve()
    if path.parent != root.resolve():
        raise ServiceError(400, "Invalid archive id", "archive.invalid_id")
    return path


def _relative_locator(audio: AudioItem, roots: dict[int, LibraryRoot]) -> tuple[str, int | None]:
    if audio.archive_locator is not None:
        return audio.archive_locator, audio.archive_root_id if audio.archive_root_id in roots else None
    root = roots.get(int(audio.library_root_id)) if audio.library_root_id is not None else None
    if root and Path(audio.file_path).is_absolute():
        try:
            relative = Path(audio.file_path).resolve().relative_to(Path(root.path).resolve())
            return encode_locator(relative.as_posix()), int(root.id)
        except (OSError, ValueError):
            pass
    return encode_locator(audio.file_name), int(root.id) if root and root.id is not None else None


def _normalize_portable_task_statuses(tables: dict[str, list[dict[str, Any]]]) -> None:
    # Task rows are never portable. Recover availability from archived results.
    completed = {
        row["audio_id"] for row in tables["transcripts"]
        if row["is_current"] and row["status"] == "done"
    }
    for audio in tables["audio_items"]:
        if audio["transcript_status"] in BUSY_AUDIO_TASK_STATUSES:
            audio["transcript_status"] = "done" if audio["id"] in completed else "none"
        if audio["ai_status"] in BUSY_AUDIO_TASK_STATUSES:
            audio["ai_status"] = "done" if audio["description_ai"] else "none"


def _export_payload(session: Session) -> dict[str, Any]:
    roots = {int(row.id): row for row in session.exec(select(LibraryRoot).order_by(LibraryRoot.id).execution_options(populate_existing=True)).all() if row.id is not None}
    audio_rows = session.exec(select(AudioItem).order_by(AudioItem.id).execution_options(yield_per=100, populate_existing=True))
    tables: dict[str, list[dict[str, Any]]] = {
        "library_roots": [
            {"id": row.id, "label": Path(row.path).name or f"root-{row.id}", "is_enabled": row.is_enabled, "created_at": row.created_at, "updated_at": row.updated_at}
            for row in roots.values()
        ],
        "audio_items": [],
    }
    size = len(_json_bytes(tables))
    _check_archive_size(size)
    for audio in audio_rows:
        locator, root_id = _relative_locator(audio, roots)
        row = audio.model_dump(include=set(PORTABLE_FIELDS["audio_items"]) - {"cover_path"})
        row.update({"library_root_id": root_id, "relative_locator": locator, "cover_path": None})
        size += len(_json_bytes(row))
        _check_archive_size(size)
        tables["audio_items"].append(row)
    for model in TABLE_MODELS:
        primary_key_columns = tuple(model.__table__.primary_key.columns)
        rows = session.exec(select(model).order_by(*primary_key_columns).execution_options(yield_per=100, populate_existing=True))
        values = []
        for row in rows:
            table = model.__tablename__
            value = portable_options(table, row.model_dump(include=set(PORTABLE_FIELDS[table])))
            if model is AgentToolCall:
                value["output_json"] = None
            size += len(_json_bytes(value))
            _check_archive_size(size)
            values.append(value)
        tables[model.__tablename__] = values
    _normalize_portable_task_statuses(tables)
    return {"tables": tables}


def _check_archive_size(size: int) -> None:
    if size > MAX_ARCHIVE_BYTES:
        raise ServiceError(
            413,
            "The ZIP and its expanded contents must each fit within 64 MiB. "
            "Use a database snapshot for larger libraries.",
            "archive.too_large",
        )


def create_archive(session: Session) -> dict[str, Any]:
    # Python sqlite3 legacy mode does not begin a transaction for SELECT.
    # An explicit SAVEPOINT holds a read snapshot until all tables have been read.
    session.flush()
    with session.connection().begin_nested():
        payload = _export_payload(session)
    # Keep encoding bounded, including when text escaping expands a field.
    data = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    for part in encoder.iterencode(payload):
        encoded = part.encode("utf-8")
        _check_archive_size(len(data) + len(encoded))
        data.extend(encoded)
    manifest = {
        "format": ARCHIVE_FORMAT,
        "format_version": ARCHIVE_FORMAT_VERSION,
        "app_version": APP_VERSION,
        "schema_version": db.CURRENT_SCHEMA_VERSION,
        "created_at": utc_now_iso(),
        "data_sha256": _sha256(data),
        "credentials_included": False,
        "audio_files_included": False,
        "counts": {name: len(rows) for name, rows in payload["tables"].items()},
    }
    manifest_bytes = _json_bytes(manifest)
    _check_archive_size(len(manifest_bytes) + len(data))
    # Apply the same schema and relationship checks before publishing the ZIP.
    _validate_archive_payload(manifest, payload)
    archive_id = f"audux-{utc_now_iso().replace(':', '').replace('-', '').replace('.', '')}-{uuid.uuid4().hex[:8]}"
    ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)
    destination = _safe_path(ARCHIVES_DIR, archive_id, ".audux.zip")
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr("data.json", data)
        _check_archive_size(temporary.stat().st_size)
        temporary.replace(destination)
        try:
            destination.chmod(0o600)
        except OSError:
            pass
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return {"id": archive_id, "file_name": destination.name, "size_bytes": destination.stat().st_size, "manifest": manifest}


def archive_response(archive_id: str):
    path = _safe_path(ARCHIVES_DIR, archive_id, ".audux.zip")
    if not path.is_file() or path.is_symlink():
        raise ServiceError(404, "Archive not found", "archive.not_found")
    return FileResponse(path, media_type="application/zip", headers=attachment_headers(path.name))


def _read_archive(data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    _check_archive_size(len(data))
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as archive:
            if sorted(archive.namelist()) != ["data.json", "manifest.json"]:
                raise ValueError("unexpected archive members")
            _check_archive_size(sum(info.file_size for info in archive.infolist()))
            manifest_bytes = archive.read("manifest.json")
            payload_bytes = archive.read("data.json")
        manifest = json.loads(manifest_bytes)
        payload = json.loads(payload_bytes)
    except (ValueError, KeyError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        raise ServiceError(400, "Archive is invalid", "archive.invalid") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != ARCHIVE_FORMAT
        or manifest.get("format_version") != ARCHIVE_FORMAT_VERSION
        or manifest.get("schema_version") != db.CURRENT_SCHEMA_VERSION
        or manifest.get("data_sha256") != _sha256(payload_bytes)
        or not isinstance(payload, dict)
        or not isinstance(payload.get("tables"), dict)
    ):
        raise ServiceError(409, "Archive format or schema is incompatible", "archive.incompatible")
    _validate_archive_payload(manifest, payload)
    return manifest, payload


def _id_conflicts(session: Session, tables: dict[str, Any]) -> dict[str, int]:
    conflicts: dict[str, int] = {}
    for name, rows in tables.items():
        model = AudioItem if name == "audio_items" else LibraryRoot if name == "library_roots" else MODEL_BY_TABLE.get(name)
        if model is None or not isinstance(rows, list):
            continue
        ids = [row.get("id") for row in rows if isinstance(row, dict) and row.get("id") is not None]
        if ids:
            count = session.exec(
                select(func.count()).select_from(model).where(model.id.in_(db.id_values(ids)))
            ).one()
            if count:
                conflicts[name] = count
    return conflicts


def _has_importable_data(session: Session) -> bool:
    models = [AudioItem, LibraryRoot, *TABLE_MODELS]
    return any(session.exec(select(1).select_from(model).limit(1)).first() is not None for model in models)


IMPORT_TTL = 24 * 60 * 60
IMPORT_RECEIPT = "archive.last_import"


def _remove_pending(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _expire_imports() -> None:
    cutoff = time.time() - IMPORT_TTL
    for path in IMPORTS_DIR.glob("import-*.audux.zip*"):
        if not re.fullmatch(r"import-[0-9a-f]{32}\.audux\.zip(?:\.tmp)?", path.name):
            continue
        try:
            if not path.is_symlink() and path.stat().st_mtime < cutoff:
                _remove_pending(path)
        except OSError:
            continue


def _stage_import(archive_id: str, data: bytes) -> None:
    IMPORTS_DIR.mkdir(parents=True, exist_ok=True)
    destination = _safe_path(IMPORTS_DIR, archive_id, ".audux.zip")
    temporary = destination.with_suffix(".zip.tmp")
    try:
        with temporary.open("xb") as output:
            temporary.chmod(0o600)
            output.write(data)
        temporary.replace(destination)
    except OSError:
        _remove_pending(temporary)
        raise


def import_dry_run(session: Session, data: bytes) -> dict[str, Any]:
    manifest, payload = _read_archive(data)
    tables = payload["tables"]
    current_data = _has_importable_data(session)
    conflicts = _id_conflicts(session, tables) if current_data else {}
    _expire_imports()
    archive_id = ""
    if not current_data and not conflicts:
        archive_id = f"import-{uuid.uuid4().hex}"
        _stage_import(archive_id, data)
    fingerprint = _sha256(data)
    return {
        "archive_id": archive_id,
        "fingerprint": fingerprint,
        "compatible": True,
        "schema_version": manifest["schema_version"],
        "counts": manifest.get("counts", {}),
        "missing_audio": len(tables.get("audio_items", [])),
        "id_conflicts": conflicts,
        "merge_strategy": "empty_library_only",
        "can_import": not current_data and not conflicts,
        "blockers": (["current library is not empty"] if current_data else []) + (["id conflicts detected"] if conflicts else []),
    }


def _normalize_import_row(table: str, row: dict[str, Any], archive_id: str) -> dict[str, Any]:
    value = dict(row)
    if table == "library_roots":
        label = Path(str(value.get("label") or "").replace("\\", "/")).name
        return {
            "id": value["id"],
            "path": f"audux-archive://{archive_id}/root/{value['id']}/{label}",
            "is_enabled": False,
            "created_at": value["created_at"],
            "updated_at": value["updated_at"],
        }
    if table == "audio_items":
        locator = validate_locator(value.pop("relative_locator"))
        value["archive_locator"] = locator
        value["archive_root_id"] = value.get("library_root_id")
        value["file_path"] = f"audux-archive://{archive_id}/audio/{value['id']}/{PurePosixPath(locator).name}"
        value["cover_path"] = None
        value["cover_source"] = None
        value["is_missing"] = True
        value["library_root_id"] = None
    if table == "agent_tool_calls":
        value["output_json"] = None
    if table in {"agent_runs", "organization_runs"} and value.get("status") in {"pending", "running", "cancel_requested", "awaiting_review"}:
        value["status"] = "failed"
        value["error_message"] = "Imported interrupted run"
        value["error_code"] = "archive.imported_interrupted"
    if table == "agent_operation_plans" and value.get("status") in {"awaiting_approval", "executing"}:
        value["status"] = "canceled"
        value["error_message"] = "Imported approval cannot be replayed"
    return value


def _normalized_import_tables(
    tables: dict[str, Any],
    archive_id: str,
) -> dict[str, list[dict[str, Any]]]:
    if set(tables) != EXPECTED_ARCHIVE_TABLES:
        raise ValueError("archive table set does not match the current schema")

    normalized: dict[str, list[dict[str, Any]]] = {}
    for table in sorted(EXPECTED_ARCHIVE_TABLES):
        rows = tables.get(table)
        if not isinstance(rows, list):
            raise ValueError(f"archive table {table} must be an array")
        model = (
            LibraryRoot
            if table == "library_roots"
            else AudioItem
            if table == "audio_items"
            else MODEL_BY_TABLE[table]
        )
        normalized_rows: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"archive table {table} contains a non-object row")
            allowed = PORTABLE_FIELDS[table]
            if table == "audio_items" and not {"public_id", "media_version"} <= row.keys():
                raise ValueError("missing portable audio identity")
            if set(row) - allowed:
                raise ValueError(f"archive table {table} contains unknown fields")

            value = portable_options(table, _normalize_import_row(table, row, archive_id))
            validated = model.model_validate(value, strict=True)
            validated_value = validated.model_dump()
            for column in model.__table__.primary_key.columns:
                if validated_value.get(column.name) is None:
                    raise ValueError(
                        f"archive table {table} contains a missing primary key"
                    )
            normalized_rows.append(validated_value)
        normalized[table] = normalized_rows
    versions = {item["id"]: item["media_version"] for item in normalized["audio_items"]}
    for revision in normalized["transcripts"]:
        if revision["is_current"] and versions.get(revision["audio_id"]) != revision["media_version"]:
            raise ValueError("current transcript media mismatch")
    _normalize_portable_task_statuses(normalized)
    return normalized


def _reserve_referenced_ids(session: Session, tables: dict[str, list[dict[str, Any]]]) -> None:
    """Preserve AUTOINCREMENT gaps referenced only by portable JSON filters."""
    high: dict[str, int] = {}

    def reserve(table: str, *values: int | None) -> None:
        value = max((v for v in values if v is not None), default=0)
        if value >= 2**53:
            raise ValueError("Archive reference exceeds the supported ID range")
        if value > high.get(table, 0):
            high[table] = value

    for name in ("saved_views", "playlists"):
        for row in tables[name]:
            try:
                query = SavedViewQuery.model_validate_json(row.get("query_json") or "{}")
            except ValidationError:
                continue  # Invalid definitions remain non-executable.
            reserve("tags", query.tag_id, *query.tag_ids, *query.excluded_tag_ids)
            reserve("library_roots", query.library_root_id)
    for row in tables["agent_conversations"]:
        try:
            scope = AgentScope.model_validate_json(row["scope_json"])
        except ValidationError:
            continue
        reserve("tags", scope.tag_id)
        reserve("library_roots", scope.library_root_id)
        reserve("audio_items", scope.audio_id, *scope.audio_ids)
        reserve("playlists", scope.playlist_id)
        reserve("saved_views", scope.saved_view_id)

    connection = session.connection()
    for table, value in high.items():
        result = connection.exec_driver_sql(
            "UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?", (value, table)
        )
        if not result.rowcount:
            connection.exec_driver_sql("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (table, value))


def _insert_normalized_tables(
    session: Session,
    tables: dict[str, list[dict[str, Any]]],
) -> None:
    for row in tables["library_roots"]:
        session.add(LibraryRoot(**row))
    session.flush()
    for row in tables["audio_items"]:
        session.add(AudioItem(**row))
    session.flush()
    for model in TABLE_MODELS:
        for row in tables[model.__tablename__]:
            session.add(model(**row))
        session.flush()
    _reserve_referenced_ids(session, tables)
    close_finished_steps(session)


def _validate_archive_payload(
    manifest: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    try:
        tables = payload["tables"]
        normalized = _normalized_import_tables(tables, "validation")
        actual_counts = {name: len(rows) for name, rows in tables.items()}
        if manifest.get("counts") != actual_counts:
            raise ValueError("archive manifest counts do not match table data")
        if manifest.get("credentials_included") is not False:
            raise ValueError("archive must not contain credentials")
        if manifest.get("audio_files_included") is not False:
            raise ValueError("archive must not contain audio files")

        validation_engine = create_engine("sqlite:///:memory:")

        @event.listens_for(validation_engine, "connect")
        def set_sqlite_pragma(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        try:
            SQLModel.metadata.create_all(validation_engine)
            db.create_current_schema_objects(validation_engine)
            with Session(validation_engine) as validation_session:
                _insert_normalized_tables(validation_session, normalized)
                validation_session.commit()
        finally:
            validation_engine.dispose()
    except ServiceError:
        raise
    except (KeyError, TypeError, ValueError, ValidationError, sqlite3.Error) as error:
        raise ServiceError(400, "Archive table data is invalid", "archive.invalid") from error
    except Exception as error:
        raise ServiceError(400, "Archive table relationships are invalid", "archive.invalid") from error


def _receipt(session: Session, archive_id: str, fingerprint: str) -> dict | None:
    row = session.get(Setting, IMPORT_RECEIPT, populate_existing=True)
    if row is None:
        return None
    receipt = json.loads(row.value)
    if receipt["id"] == archive_id and receipt["fingerprint"] == fingerprint:
        return receipt["result"]
    return None


def execute_import(session: Session, archive_id: str, fingerprint: str) -> dict[str, Any]:
    if not re.fullmatch(r"import-[0-9a-f]{32}", archive_id):
        raise ServiceError(400, "Invalid archive id", "archive.invalid_id")
    path = IMPORTS_DIR / f"{archive_id}.audux.zip"
    result = _receipt(session, archive_id, fingerprint)
    if result is not None:
        return {**result, "cleanup_pending": not _remove_pending(path)}
    if path.is_symlink() or not path.is_file():
        raise ServiceError(404, "Pending archive import not found", "archive.not_found")
    if path.stat().st_mtime < time.time() - IMPORT_TTL:
        _remove_pending(path)
        raise ServiceError(409, "Import preview expired. Preview again.", "archive.expired")
    data = path.read_bytes()
    if _sha256(data) != fingerprint:
        raise ServiceError(409, "Archive changed after dry-run", "archive.fingerprint_mismatch")
    manifest, payload = _read_archive(data)
    tables = payload["tables"]
    normalized = _normalized_import_tables(tables, archive_id)
    try:
        db.reserve_writer(session)
        result = _receipt(session, archive_id, fingerprint)
        if result is None:
            if _has_importable_data(session):
                raise ServiceError(409, "Archive import requires an empty current library", "archive.import_conflict")
            _insert_normalized_tables(session, normalized)
            stage_index_refresh(session, session.exec(select(AudioItem.id)).all())
            result = {"ok": True, "schema_version": manifest["schema_version"],
                      "counts": manifest.get("counts", {}), "missing_audio": len(tables.get("audio_items", []))}
            session.merge(Setting(key=IMPORT_RECEIPT, value=json.dumps({
                "id": archive_id, "fingerprint": fingerprint, "result": result,
            })))
        session.commit()
    except Exception:
        session.rollback()
        raise
    return {**result, "cleanup_pending": not _remove_pending(path)}


def create_diagnostic_bundle(session: Session) -> dict[str, Any]:
    safe_setting_keys = {
        "scanner.hash_strategy",
        "asr.provider",
        "asr.model_name",
        "asr.device",
        "asr.compute_type",
        "llm.model_name",
        "llm.timeout",
        "llm.max_tokens",
    }
    settings = {
        row.key: (
            "<redacted-path>"
            if Path(row.value).is_absolute()
            else row.value
        )
        for row in session.exec(select(Setting).where(Setting.key.in_(safe_setting_keys))).all()
    }
    database_path = session.get_bind().url.database
    integrity = "unavailable"
    if database_path and database_path != ":memory:":
        try:
            with closing(db.open_readonly(Path(database_path))) as connection:
                value = connection.execute("PRAGMA quick_check").fetchone()
                integrity = str(value[0]) if value else "no result"
        except sqlite3.Error:
            integrity = "check failed"
    task_states = {}
    for model in (AITask, ScanTask, LibraryHealthTask, AgentRun, OrganizationRun):
        rows = session.exec(select(model.status)).all()
        counts: dict[str, int] = {}
        for status in rows:
            counts[str(status)] = counts.get(str(status), 0) + 1
        task_states[model.__tablename__] = counts
    diagnostic = {
        "generated_at": utc_now_iso(),
        "app_version": APP_VERSION,
        "schema_version": db.CURRENT_SCHEMA_VERSION,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "settings": settings,
        "database": {"integrity": integrity},
        "state_summary": task_states,
        "worker_state": {
            name: {
                key: state[key]
                for key in ("running", "failure_count", "consecutive_failures", "last_failure_at")
            }
            for name, state in worker_state_snapshot().items()
            if name in {"agent", "organization", "ai_asr"}
        },
        "resource_policy": {
            "ai_asr_task_workers": 1,
            "agent_run_workers": 1,
            "organization_run_workers": 1,
            "external_asr_chunk_concurrency_max": 4,
            "agent_transcript_characters_max": 24000,
            "organization_transcript_characters_per_target_max": 12000,
            "organization_pause_state": "awaiting_review",
            "shutdown_owner": "lite_service_or_stdio_eof",
        },
        "privacy": {
            "transcripts_included": False,
            "credentials_included": False,
            "tokens_included": False,
            "absolute_paths_included": False,
            "logs_included": False,
        },
    }
    data = _json_bytes(diagnostic)
    bundle_id = f"diagnostic-{uuid.uuid4().hex}"
    ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)
    path = _safe_path(ARCHIVES_DIR, bundle_id, ".zip")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("diagnostic.json", data)
    return {"id": bundle_id, "file_name": path.name, "size_bytes": path.stat().st_size}


def diagnostic_response(bundle_id: str):
    path = _safe_path(ARCHIVES_DIR, bundle_id, ".zip")
    if not path.is_file() or path.is_symlink():
        raise ServiceError(404, "Diagnostic bundle not found", "diagnostic.not_found")
    return FileResponse(path, media_type="application/zip", headers=attachment_headers(path.name))
