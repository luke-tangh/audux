import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import SQLModel, Session, create_engine, select

from app import db
from app.models import (
    AITask,
    AgentConversation,
    AgentMessage,
    AgentRun,
    AudioItem,
    AudioTag,
    LibraryHealthTask,
    LibraryRoot,
    OrganizationRun,
    Playlist,
    PlaylistItem,
    ScanTask,
    Setting,
    Tag,
    Transcript,
)
from app.services import backup_service


class TestDatabaseBackupService:
    @pytest.fixture(autouse=True)
    def backup_context(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> Iterator[None]:
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir()
        self.db_path = self.data_dir / "database.sqlite"
        self.backups_dir = self.data_dir / "backups"
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        SQLModel.metadata.create_all(self.engine)
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    """
                    CREATE TABLE app_schema (
                        id INTEGER PRIMARY KEY,
                        version INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
            )
            connection.execute(
                text(
                    """
                    INSERT INTO app_schema(id, version, created_at)
                    VALUES (1, :version, '2026-08-10T00:00:00')
                    """
                ),
                {"version": db.CURRENT_SCHEMA_VERSION},
            )

        monkeypatch.setattr(db, "DB_PATH", self.db_path)
        monkeypatch.setattr(db, "BACKUPS_DIR", self.backups_dir)
        monkeypatch.setattr(db, "engine", self.engine)
        monkeypatch.setattr(backup_service, "BACKUPS_DIR", self.backups_dir)
        monkeypatch.setattr(
            backup_service,
            "PENDING_RESTORE_PATH",
            self.data_dir / "pending-database-restore.json",
        )
        monkeypatch.setattr(
            backup_service,
            "RESTORE_RESULT_PATH",
            self.data_dir / "database-restore-result.json",
        )

        try:
            yield
        finally:
            self.engine.dispose()

    def set_value(self, value: str) -> None:
        with Session(self.engine) as session:
            setting = session.get(Setting, "test.value")
            if setting:
                setting.value = value
            else:
                setting = Setting(key="test.value", value=value)
            session.add(setting)
            session.commit()

    def get_value(self) -> str | None:
        with Session(self.engine) as session:
            setting = session.get(Setting, "test.value")
            return setting.value if setting else None

    def create_backup(self, name: str = "测试快照") -> dict:
        with Session(self.engine) as session:
            return backup_service.create_database_backup(session, name)

    def seed_library_data(self) -> None:
        with Session(self.engine) as session:
            root = LibraryRoot(path=str(self.data_dir / "library"))
            audio = AudioItem(
                file_path=str(self.data_dir / "library" / "episode.mp3"),
                file_name="episode.mp3",
                title_user="快照音频",
            )
            tag = Tag(name="快照标签")
            playlist = Playlist(name="快照列表")
            session.add_all([root, audio, tag, playlist])
            session.commit()
            session.refresh(root)
            session.refresh(audio)
            session.refresh(tag)
            session.refresh(playlist)
            audio.library_root_id = root.id
            session.add_all(
                [
                    audio,
                    AudioTag(audio_id=audio.id, tag_id=tag.id),
                    PlaylistItem(
                        playlist_id=playlist.id,
                        audio_id=audio.id,
                        order_index=0,
                    ),
                    Transcript(media_version=audio.media_version, audio_id=audio.id, full_text="快照转写"),
                    AITask(audio_id=audio.id, task_type="analyze", status="done"),
                    ScanTask(root_id=root.id, status="done"),
                ]
            )
            session.commit()

    def test_wal_and_checkpoint_have_identical_space_requirements(self, monkeypatch):
        from types import SimpleNamespace

        target = self.create_backup()
        with closing(sqlite3.connect(self.db_path)) as writer, Session(self.engine) as s:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO settings VALUES ('growth', zeroblob(2097152), '0')")
            writer.commit()
            logical = backup_service._snapshot_bytes(self.db_path)
            assert logical > self.db_path.stat().st_size
            available = backup_service.MIN_RESTORE_FREE_SPACE + logical - 1
            monkeypatch.setattr(backup_service.shutil, "disk_usage", lambda _: SimpleNamespace(free=available))
            for _ in range(2):
                result = backup_service.restore_preflight(s, target["id"])
                assert result["required_bytes"] == 2 * logical + backup_service.MIN_RESTORE_FREE_SPACE
                assert not result["ok"]
                with pytest.raises(backup_service.ServiceError) as error:
                    backup_service.prepare_application_update(s, "test")
                assert error.value.code == "update.insufficient_space"
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                assert logical == self.db_path.stat().st_size

    def test_restart_rechecks_free_space_before_replacing_the_safety_copy(self, monkeypatch):
        from types import SimpleNamespace

        target = self.create_backup()
        self.set_value("current")
        with Session(self.engine) as s:
            pending = backup_service.schedule_database_restore(s, target["id"], target["sha256"])
        safety = self.backups_dir / pending["safety_snapshot_id"]
        saved = safety.read_bytes()
        self.set_value("later")
        monkeypatch.setattr(backup_service.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        backup_service.initialize_database_with_pending_restore()
        assert self.get_value() == "later"
        assert safety.read_bytes() == saved
        assert backup_service.get_database_restore_status()["last_result"]["status"] == "failed"

    def test_snapshot_includes_private_settings_but_summary_does_not(self):
        with Session(self.engine) as session:
            session.add(Setting(key="llm.api_key", value="synthetic-provider-secret"))
            session.commit()
        backup = self.create_backup()
        assert "synthetic-provider-secret" not in json.dumps(backup)
        with closing(db.open_readonly(self.backups_dir / backup["id"])) as connection:
            value = connection.execute(
                "SELECT value FROM settings WHERE key = ?", ("llm.api_key",)
            ).fetchone()
        assert value == ("synthetic-provider-secret",)

    def test_snapshot_check_errors_do_not_expose_internal_details(self, monkeypatch):
        def unavailable(path):
            raise OSError("private database path")

        monkeypatch.setattr(db, "open_readonly", unavailable)
        monkeypatch.setattr(db, "_database_schema_version", unavailable)
        assert backup_service._integrity_error(db.DB_PATH) == "Unable to check backup integrity"
        assert backup_service._schema_state(db.DB_PATH) == (None, "Unable to read backup schema")

    def test_create_list_validate_delete_and_reject_unsafe_ids(self):
        self.set_value("preserved")
        created = self.create_backup("整理标签之前")

        assert created["name"] == "整理标签之前"
        assert created["integrity_status"] == "valid"
        assert created["restore_compatible"] is True
        assert created["schema_version"] == db.CURRENT_SCHEMA_VERSION
        assert len(backup_service.list_database_backups()) == 1

        validated = backup_service.validate_database_backup(created["id"])
        assert validated["sha256"] == created["sha256"]

        with pytest.raises(backup_service.ServiceError, match="Invalid database backup id"):
            backup_service.delete_database_backup("../database.sqlite")

        assert backup_service.delete_database_backup(created["id"]) == {
            "ok": True,
            "id": created["id"],
        }
        assert backup_service.list_database_backups() == []

    def test_corrupt_and_different_schema_snapshots_are_not_restorable(self):
        corrupted = self.create_backup()
        (self.backups_dir / corrupted["id"]).write_bytes(b"not a sqlite database")
        checked = backup_service.validate_database_backup(corrupted["id"])
        assert checked["integrity_status"] == "invalid"
        assert checked["restore_compatible"] is False

        future_path = self.backups_dir / "database.manual-future.sqlite"
        with Session(create_engine(f"sqlite:///{future_path}")) as session:
            session.exec(
                text(
                    "CREATE TABLE app_schema (id INTEGER PRIMARY KEY, version INTEGER, created_at TEXT)"
                )
            )
            session.exec(
                text(
                    "INSERT INTO app_schema VALUES (1, :version, '2026-08-10')"
                )
                .bindparams(version=db.CURRENT_SCHEMA_VERSION + 1)
            )
            session.commit()

        future = backup_service.validate_database_backup(future_path.name)
        assert future["integrity_status"] == "valid"
        assert future["restore_compatible"] is False
        assert "does not match" in str(future["compatibility_error"])

    def test_preflight_blocks_active_tasks_and_pending_snapshots_are_protected(self):
        backup = self.create_backup()
        with Session(self.engine) as session:
            session.add(AITask(audio_id=999, task_type="analyze", status="running"))
            session.add(LibraryHealthTask(task_type="health_check", status="running"))
            conversation = AgentConversation(
                title="active",
                scope_json='{"kind":"library"}',
            )
            session.add(conversation)
            session.flush()
            message = AgentMessage(
                conversation_id=conversation.id,
                role="user",
                content="question",
            )
            session.add(message)
            session.flush()
            session.add(
                AgentRun(
                    conversation_id=conversation.id,
                    user_message_id=message.id,
                    status="running",
                    scope_json='{"kind":"library"}',
                )
            )
            session.add(
                OrganizationRun(
                    status="awaiting_review",
                    scope_json='{"kind":"library"}',
                    options_json="{}",
                )
            )
            session.commit()
            blocked = backup_service.restore_preflight(session, backup["id"])
            assert blocked["ok"] is False
            assert blocked["active_ai_tasks"] == 1
            assert blocked["active_health_tasks"] == 1
            assert blocked["active_agent_runs"] == 1
            assert blocked["active_organization_runs"] == 1

            task = session.exec(select(AITask)).one()
            task.status = "done"
            session.add(task)
            health_task = session.exec(select(LibraryHealthTask)).one()
            health_task.status = "done"
            session.add(health_task)
            agent_run = session.exec(select(AgentRun)).one()
            agent_run.status = "done"
            session.add(agent_run)
            organization_run = session.exec(select(OrganizationRun)).one()
            organization_run.status = "done"
            session.add(organization_run)
            session.commit()
            pending = backup_service.schedule_database_restore(session, backup["id"], backup["sha256"])

        assert pending["status"] == "pending"
        assert backup_service.PENDING_RESTORE_PATH.is_file()
        with pytest.raises(backup_service.ServiceError, match="required by the pending"):
            backup_service.delete_database_backup(backup["id"])
        with pytest.raises(backup_service.ServiceError, match="required by the pending"):
            backup_service.delete_database_backup(pending["safety_snapshot_id"])

        assert backup_service.cancel_pending_database_restore() == {"ok": True}
        assert not backup_service.PENDING_RESTORE_PATH.exists()
        assert (self.backups_dir / pending["safety_snapshot_id"]).is_file()

    def test_application_update_requires_idle_tasks_and_creates_verified_snapshot(self):
        self.set_value("before-update")
        with Session(self.engine) as session:
            session.add(AITask(audio_id=999, task_type="analyze", status="running"))
            session.commit()
            with pytest.raises(
                backup_service.ServiceError,
                match="Finish or cancel active work",
            ) as raised:
                backup_service.prepare_application_update(session, "1.0.1")
            assert raised.value.code == "update.active_tasks"

            task = session.exec(select(AITask)).one()
            task.status = "done"
            session.add(task)
            session.commit()
            prepared = backup_service.prepare_application_update(session, "1.0.1")

        assert prepared["ok"] is True
        assert prepared["target_version"] == "1.0.1"
        assert prepared["backup"]["kind"] == "pre_update"
        assert prepared["backup"]["integrity_status"] == "valid"
        snapshot_path = self.backups_dir / prepared["backup"]["id"]
        snapshot_engine = create_engine(f"sqlite:///{snapshot_path}")
        try:
            with Session(snapshot_engine) as snapshot_session:
                value = snapshot_session.get(Setting, "test.value")
                assert value is not None
                assert value.value == "before-update"
        finally:
            snapshot_engine.dispose()

    @pytest.mark.parametrize("swap", [False, True])
    def test_snapshot_switch_uses_only_confirmed_bytes(self, monkeypatch, swap):
        self.set_value("A")
        a = self.create_backup("A")
        target = self.backups_dir / a["id"]
        self.set_value("B")
        b = self.create_backup("B")
        self.set_value("C")
        with closing(sqlite3.connect(target)) as connection:
            assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
            if not swap:
                connection.execute("PRAGMA journal_mode=WAL")
                a["sha256"] = backup_service._sha256(target)
                # Simulate a legacy single-file WAL database before the new commit.
                manifest = backup_service._read_manifest(target)
                manifest["sha256"] = a["sha256"]
                backup_service._atomic_write_json(backup_service._manifest_path(target), manifest)
            with Session(self.engine) as session:
                backup_service.schedule_database_restore(session, a["id"], a["sha256"])
            save = backup_service._save_restore_phase

            def replace_after_validation(request, phase):
                save(request, phase)
                if phase == "prepared":
                    if swap:
                        (self.backups_dir / b["id"]).replace(target)
                    else:
                        connection.execute("UPDATE settings SET value='B' WHERE key='test.value'")
                        connection.commit()
                        assert backup_service._sha256(target) == a["sha256"]

            monkeypatch.setattr(backup_service, "_save_restore_phase", replace_after_validation)
            if swap:
                connection.close()
            backup_service.initialize_database_with_pending_restore()
        assert backup_service.get_database_restore_status()["last_result"]["status"] == "rolled_back"
        assert self.get_value() == "C"

    def test_restart_applies_restore_and_keeps_pre_restore_safety_snapshot(self):
        self.set_value("snapshot")
        self.seed_library_data()
        backup = self.create_backup("目标快照")
        with Session(self.engine) as session:
            first_revision = session.exec(select(Transcript)).one()
            first_revision.is_current = False
            session.add(first_revision)
            session.flush()
            session.add(
                Transcript(
                    media_version=first_revision.media_version, audio_id=first_revision.audio_id,
                    revision_number=2,
                    parent_revision_id=first_revision.id,
                    is_current=True,
                    source_type="manual",
                    full_text="快照之后的修订",
                )
            )
            session.commit()
        self.set_value("current")
        with Session(self.engine) as session:
            pending = backup_service.schedule_database_restore(session, backup["id"], backup["sha256"])
        self.set_value("latest-before-restart")

        backup_service.initialize_database_with_pending_restore()

        assert self.get_value() == "snapshot"
        with Session(self.engine) as session:
            assert session.exec(select(AudioItem.title_user)).one() == "快照音频"
            assert session.exec(select(Tag.name)).one() == "快照标签"
            assert session.exec(select(Playlist.name)).one() == "快照列表"
            restored_revisions = session.exec(select(Transcript)).all()
            assert len(restored_revisions) == 1
            assert restored_revisions[0].full_text == "快照转写"
            assert restored_revisions[0].is_current is True
            assert len(session.exec(select(AITask)).all()) == 1
            assert len(session.exec(select(ScanTask)).all()) == 1
        assert not backup_service.PENDING_RESTORE_PATH.exists()
        assert (self.backups_dir / pending["safety_snapshot_id"]).is_file()
        safety_engine = create_engine(
            f"sqlite:///{self.backups_dir / pending['safety_snapshot_id']}"
        )
        try:
            with Session(safety_engine) as safety_session:
                safety_value = safety_session.get(Setting, "test.value")
                assert safety_value is not None
                assert safety_value.value == "latest-before-restart"
        finally:
            safety_engine.dispose()
        result = json.loads(backup_service.RESTORE_RESULT_PATH.read_text())
        assert result["status"] == "succeeded"

    def test_pending_restore_preserves_an_incompatible_live_database(self):
        self.set_value("snapshot")
        backup = self.create_backup()
        self.set_value("current")
        with Session(self.engine) as session:
            pending = backup_service.schedule_database_restore(session, backup["id"], backup["sha256"])
        with self.engine.begin() as connection:
            connection.execute(text("UPDATE app_schema SET version = version + 1"))
        self.engine.dispose()
        paths = [
            self.db_path,
            self.backups_dir / pending["safety_snapshot_id"],
            backup_service.PENDING_RESTORE_PATH,
        ]
        original = [path.read_bytes() for path in paths]

        with pytest.raises(RuntimeError, match="is not supported"):
            backup_service.initialize_database_with_pending_restore()

        assert [path.read_bytes() for path in paths] == original

    def test_failed_restored_database_initialization_rolls_back_current_data(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ):
        self.set_value("snapshot")
        backup = self.create_backup("目标快照")
        self.set_value("current")
        with Session(self.engine) as session:
            backup_service.schedule_database_restore(session, backup["id"], backup["sha256"])

        original_initialize = db.create_db_and_tables
        calls = 0

        def fail_restored_database_once():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("injected restored database failure")
            original_initialize()

        monkeypatch.setattr(db, "create_db_and_tables", fail_restored_database_once)
        backup_service.initialize_database_with_pending_restore()

        assert self.get_value() == "current"
        result = json.loads(backup_service.RESTORE_RESULT_PATH.read_text())
        assert result["status"] == "rolled_back"
        assert "injected" in result["error"]
        public = backup_service.get_database_restore_status()["last_result"]
        assert "injected" not in public["error"]
        assert public["status"] == "rolled_back"

    @pytest.mark.parametrize("checkpoint", ["replace", "verify", "rollback", "lost_target"])
    def test_process_exit_during_restore_preserves_last_live_copy(self, checkpoint):
        self.set_value("old")
        target = self.create_backup()
        self.set_value("current")
        with Session(self.engine) as session:
            request = backup_service.schedule_database_restore(session, target["id"], target["sha256"])
        self.set_value("latest")
        self.engine.dispose()
        worker = """
import os, sys
from app import db
from app.services import backup_service as service

point = sys.argv[1]
replace = service._replace_database_from_snapshot

def replace_and_exit(path, **options):
    replace(path, **options)
    if point in {"replace", "lost_target"} or (point == "rollback" and "pre-restore" in path.name):
        os._exit(17)

def initialize():
    if point == "verify":
        os._exit(17)
    raise RuntimeError("simulate failed initialization")

db.create_db_and_tables = initialize
service._replace_database_from_snapshot = replace_and_exit
service.initialize_database_with_pending_restore()
"""
        child = subprocess.run(
            [sys.executable, "-c", worker, checkpoint],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "AUDUX_DATA_DIR": str(self.data_dir)},
            timeout=30,
        )
        assert child.returncode == 17
        if checkpoint == "lost_target":
            (self.backups_dir / target["id"]).unlink()
        if checkpoint == "rollback":
            assert "restore_error" not in backup_service.get_database_restore_status()["pending"]
        backup_service.initialize_database_with_pending_restore()
        rolled_back = checkpoint in {"rollback", "lost_target"}
        assert self.get_value() == ("latest" if rolled_back else "old")
        result = backup_service.get_database_restore_status()["last_result"]
        assert result["status"] == ("rolled_back" if rolled_back else "succeeded")
        assert not backup_service.PENDING_RESTORE_PATH.exists()
        with closing(db.open_readonly(self.backups_dir / request["safety_snapshot_id"])) as safety:
            assert safety.execute("SELECT value FROM settings").fetchone()[0] == "latest"
