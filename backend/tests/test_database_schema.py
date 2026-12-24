import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlmodel import create_engine

TEST_RUNTIME_DIR = tempfile.TemporaryDirectory(
    prefix="audux-schema-module-test-"
)

with pytest.MonkeyPatch.context() as monkeypatch:
    monkeypatch.setattr(Path, "home", lambda: Path(TEST_RUNTIME_DIR.name))
    from app import db
    from app import models  # noqa: F401 - register SQLModel tables for schema creation


class TestDatabaseSchema:
    @pytest.fixture(autouse=True)
    def schema_context(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> Iterator[None]:
        self.db_path = tmp_path / "database.sqlite"
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        monkeypatch.setattr(db, "DB_PATH", self.db_path)
        monkeypatch.setattr(db, "engine", self.engine)

        try:
            yield
        finally:
            self.engine.dispose()

    def test_fresh_database_creates_only_the_current_schema(self):
        db.create_db_and_tables()
        db.create_db_and_tables()

        with self.engine.connect() as connection:
            assert connection.execute(
                text("SELECT version FROM app_schema WHERE id = 1")
            ).scalar_one() == db.CURRENT_SCHEMA_VERSION

            tables = {
                row[0]
                for row in connection.execute(
                    text(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                        """
                    )
                )
            }
            assert "schema_migrations" not in tables
            assert {
                "app_schema",
                "audio_items",
                "saved_views",
                "playlists",
                "library_health_tasks",
                "playback_events",
                "search_index",
                "transcript_chapters",
                "transcript_issues",
                "segment_search_index",
                "agent_conversations",
                "agent_messages",
                "agent_runs",
                "agent_run_steps",
                "agent_tool_calls",
                "agent_citations",
                "agent_operation_plans",
                "agent_operation_items",
                "agent_operation_audit_events",
                "mcp_audit_events",
            }.issubset(tables)

            indexes = {
                row[0]
                for row in connection.execute(
                    text(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'index'
                        """
                    )
                )
            }
            assert {
                "ix_audio_items_file_hash",
                "ux_ai_tasks_active",
                "ux_scan_tasks_active_root",
                "ux_saved_views_name_nocase",
                "ux_library_health_tasks_active_type",
                "ix_playback_events_audio_started",
                "ux_transcripts_current_audio",
                "ux_transcripts_audio_revision",
                "ux_transcript_segments_revision_index",
                "ux_transcript_chapters_revision_index",
                "ux_agent_runs_active_conversation",
                "ux_agent_run_steps_index",
                "ux_agent_operation_plan_run",
                "ux_agent_operation_item_index",
            }.issubset(indexes)

        if db.os.name != "nt":
            assert stat.S_IMODE(self.db_path.stat().st_mode) == 0o600

    def test_import_does_not_create_runtime_directories(self, tmp_path: Path):
        runtime_dir = tmp_path / "not-created-during-import"
        environment = dict(db.os.environ)
        environment[db.APP_DATA_DIR_ENV] = str(runtime_dir)

        result = subprocess.run(
            [sys.executable, "-c", "import app.db"],
            cwd=Path(__file__).parents[1],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        assert not runtime_dir.exists()

    def test_explicit_database_initialization_creates_runtime_directories(
        self,
        tmp_path: Path,
    ):
        runtime_dir = tmp_path / "created-during-initialization"
        environment = dict(db.os.environ)
        environment[db.APP_DATA_DIR_ENV] = str(runtime_dir)

        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from app import db, models; db.create_db_and_tables()",
            ],
            cwd=Path(__file__).parents[1],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stderr
        assert (runtime_dir / "database.sqlite").is_file()

    @pytest.mark.skipif(db.os.name == "nt", reason="POSIX permission bits")
    def test_private_paths_tighten_existing_permissions(self, tmp_path: Path):
        private_dir = tmp_path / "private"
        private_dir.mkdir(mode=0o755)
        private_dir.chmod(0o755)
        db._ensure_private_directory(private_dir)
        assert stat.S_IMODE(private_dir.stat().st_mode) == 0o700

        private_file = private_dir / "secret"
        private_file.write_text("secret", encoding="utf-8")
        private_file.chmod(0o644)
        db.restrict_private_file(private_file)
        assert stat.S_IMODE(private_file.stat().st_mode) == 0o600

    def test_unmarked_database_is_rejected_without_changes(self):
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("CREATE TABLE sentinel(value TEXT NOT NULL)")
            connection.execute("INSERT INTO sentinel VALUES ('untouched')")

        with pytest.raises(RuntimeError, match="schema version marker is missing"):
            db.create_db_and_tables()

        with sqlite3.connect(self.db_path) as connection:
            assert connection.execute("SELECT value FROM sentinel").fetchone()[0] == (
                "untouched"
            )
            assert connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'app_schema'"
            ).fetchone() is None

    @pytest.mark.parametrize(
        "version", [db.CURRENT_SCHEMA_VERSION - 1, db.CURRENT_SCHEMA_VERSION + 1]
    )
    def test_different_schema_version_is_rejected_without_changes(self, version):
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("CREATE TABLE sentinel(value TEXT NOT NULL)")
            connection.execute(
                """
                CREATE TABLE app_schema (
                    id INTEGER PRIMARY KEY,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                "INSERT INTO app_schema VALUES (1, ?, '2026-01-01')",
                (version,),
            )
            connection.execute("INSERT INTO sentinel VALUES ('untouched')")

        with pytest.raises(
            RuntimeError,
            match="is not supported by this Audux build",
        ) as error:
            db.create_db_and_tables()

        assert "The database was not modified" in str(error.value)

        with sqlite3.connect(self.db_path) as connection:
            assert connection.execute("SELECT value FROM sentinel").fetchone()[0] == (
                "untouched"
            )

    @pytest.mark.parametrize(
        "rows",
        [
            [(1, 6), (2, 7)],
            [(1, 6.5)],
            [(1, None)],
            [(2, 6)],
        ],
    )
    def test_invalid_schema_marker_never_authorizes_initialization(self, rows):
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("CREATE TABLE app_schema(id INTEGER PRIMARY KEY, version)")
            connection.executemany("INSERT INTO app_schema VALUES (?, ?)", rows)
        original = self.db_path.read_bytes()
        with pytest.raises(RuntimeError, match="schema marker is invalid"):
            db.create_db_and_tables()
        assert self.db_path.read_bytes() == original

    def test_migration_paths_preserve_uri_characters(self, tmp_path):
        name = "资料库 #1 %23" + ("?copy" if db.os.name != "nt" else "")
        runtime = tmp_path / name
        environment = {**db.os.environ, db.APP_DATA_DIR_ENV: str(runtime)}
        # Use a new interpreter so the engine and backup service see the configured path.
        probe = """
from sqlmodel import Session
from app import db
from app.services import backup_service

db.create_db_and_tables()
db.create_db_and_tables()
with Session(db.engine) as session:
    backup = backup_service.create_database_backup(session, "path test")
    assert backup_service.restore_preflight(session, backup["id"])["ok"]
"""
        subprocess.run(
            [sys.executable, "-c", probe],
            cwd=Path(__file__).parents[1],
            env=environment,
            check=True,
            timeout=30,
        )
        version = db._database_schema_version(runtime / "database.sqlite")
        assert version == db.CURRENT_SCHEMA_VERSION
        assert list(tmp_path.iterdir()) == [runtime]

    def test_backup_closes_connections_before_replacing_temporary_file(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ):
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("CREATE TABLE sentinel(value TEXT NOT NULL)")
            connection.execute("INSERT INTO sentinel VALUES ('preserved')")

        opened_connections: list[sqlite3.Connection] = []
        original_connect = sqlite3.connect
        original_replace = Path.replace

        def tracked_connect(*args, **kwargs):
            connection = original_connect(*args, **kwargs)
            opened_connections.append(connection)
            return connection

        def replace_after_connections_close(path: Path, target: Path):
            assert len(opened_connections) == 3
            for connection in opened_connections:
                with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                    connection.execute("SELECT 1")
            return original_replace(path, target)

        monkeypatch.setattr(db.sqlite3, "connect", tracked_connect)
        monkeypatch.setattr(Path, "replace", replace_after_connections_close)

        backup_path = tmp_path / "backup.sqlite"
        db._verified_sqlite_backup(self.db_path, backup_path)

        with original_connect(backup_path) as backup:
            assert backup.execute("SELECT value FROM sentinel").fetchone()[0] == (
                "preserved"
            )
