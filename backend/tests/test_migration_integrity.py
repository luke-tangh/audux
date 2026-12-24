"""Portable identities, incomplete scans and concurrent changes on synthetic files."""

import asyncio
import shutil
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import event, insert
from sqlmodel import Session, SQLModel, create_engine, select

from app import db, scanner, tasks
from app.task_repository import request_task_cancel
from app.models import (
    AITask,
    AudioItem,
    LibraryHealthTask,
    LibraryRoot,
    Playlist,
    SavedView,
    Tag,
    TranscriptSegment,
)
from app.schemas import AgentScope, SavedViewQuery
from app.services import archive_service as archive
from app.services import library_service, retrieval_service, saved_view_service
from app.services import (
    audio_media_service,
    audio_service,
    health_service,
    health_task_service,
    relink_service,
    playlist_service,
)
from tests.test_confirmed_inputs import tone
from app.services.errors import ServiceError
from tests.test_workflow_boundaries import WorkflowFixture


class TestMigrationIntegrity(WorkflowFixture):
    @pytest.fixture
    def destination(self, monkeypatch):
        monkeypatch.setattr(archive, "ARCHIVES_DIR", self.root_path / "archives")
        monkeypatch.setattr(archive, "IMPORTS_DIR", self.root_path / "imports")
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine)
        db.create_current_schema_objects(engine)
        try:
            with Session(engine) as session:
                yield session
        finally:
            engine.dispose()

    def test_import_receipt_survives_cleanup_failure(self, destination, monkeypatch):
        with Session(self.engine) as source:
            info = archive.create_archive(source)
            data = (archive.ARCHIVES_DIR / info["file_name"]).read_bytes()
            for _ in range(3):
                assert not archive.import_dry_run(source, data)["can_import"]
            assert not list(archive.IMPORTS_DIR.glob("*.zip"))
        plan = archive.import_dry_run(destination, data)
        args = plan["archive_id"], plan["fingerprint"]
        original = Path.unlink

        def busy(path, **kwargs):
            if path.parent == archive.IMPORTS_DIR:
                raise PermissionError()
            return original(path, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", busy)
            result = archive.execute_import(destination, *args)
            assert result["ok"] and result["cleanup_pending"]
        with Session(destination.get_bind()) as fresh:
            assert not archive.execute_import(fresh, *args)["cleanup_pending"]
            assert not list(archive.IMPORTS_DIR.glob("*.zip"))
            assert archive.execute_import(fresh, *args)["ok"]
            assert len(fresh.exec(select(AudioItem)).all()) == 1

    def test_preview_cleanup_skips_current_and_unrelated_files(self, destination):
        with Session(self.engine) as source:
            info = archive.create_archive(source)
            data = (archive.ARCHIVES_DIR / info["file_name"]).read_bytes()
        expired = archive.import_dry_run(destination, data)
        path = archive.IMPORTS_DIR / (expired["archive_id"] + ".audux.zip")
        unrelated = path.with_name("keep.audux.zip")
        unrelated.touch()
        import os

        os.utime(path, (1, 1))
        os.utime(unrelated, (1, 1))
        fresh = archive.import_dry_run(destination, data)
        assert not path.exists() and unrelated.exists()
        assert archive.execute_import(destination, fresh["archive_id"], fresh["fingerprint"])["ok"]

    def migrate(self, destination):
        with Session(self.engine) as source:
            info = archive.create_archive(source)
        data = (archive.ARCHIVES_DIR / info["file_name"]).read_bytes()
        plan = archive.import_dry_run(destination, data)
        assert plan["can_import"]
        archive.execute_import(destination, plan["archive_id"], plan["fingerprint"])

    def filters(self, query):
        encoded = saved_view_service.encode_saved_view_query(query)
        with Session(self.engine) as source:
            view = SavedView(name="test", query_json=encoded)
            smart = Playlist(
                name="smart", kind="smart", query_json=encoded, query_schema_version=1
            )
            source.add_all([view, smart])
            source.commit()
            return [
                AgentScope(kind="saved_view", saved_view_id=view.id),
                AgentScope(kind="playlist", playlist_id=smart.id),
            ]

    @pytest.mark.parametrize("field", ["tag_id", "tag_ids", "excluded_tag_ids"])
    def test_deleted_tag_numbers_stay_unresolved(self, destination, field):
        with Session(self.engine) as source:
            last = Tag(name="removed")
            source.add(last)
            source.commit()
            missing = last.id
            source.delete(last)
            source.commit()
        scopes = self.filters(
            SavedViewQuery(**{field: missing if field == "tag_id" else [missing]})
        )
        self.migrate(destination)
        for number in range(3):
            new = Tag(name=f"new-{number}")
            destination.add(new)
            destination.commit()
            assert new.id > missing
            for scope in scopes:
                with pytest.raises(ServiceError):
                    retrieval_service.resolve_scope(destination, scope)

    def test_only_an_explicit_mapping_rebinds_filters(self, destination):
        scopes = self.filters(SavedViewQuery(library_root_id=self.root_id))
        self.migrate(destination)
        other = self.root_path / "another" / self.path.parent.name
        other.mkdir(parents=True)
        library_service.create_library_root(destination, str(other))
        local = library_service.create_library_root(destination, str(self.path.parent))
        scanner.scan_library_root(destination, local.id)
        assert destination.get(AudioItem, self.aid).library_root_id == local.id
        with pytest.raises(ServiceError) as unmapped:
            retrieval_service.resolve_scope(
                destination,
                AgentScope(kind="library_root", library_root_id=self.root_id),
            )
        assert unmapped.value.code == "library.unmapped"
        for fmt in ("json", "m3u"):
            with pytest.raises(ServiceError) as error:
                playlist_service.export_playlist_response(
                    destination, scopes[1].playlist_id, fmt
                )
            assert error.value.code == "scope.invalid_references"
        for operation in (
            library_service.scan_root_sync,
            library_service.create_scan_task,
        ):
            with pytest.raises(ServiceError):
                operation(destination, self.root_id)
        for scope in scopes:
            with pytest.raises(ServiceError):
                retrieval_service.resolve_scope(destination, scope)
        with pytest.raises(ServiceError):
            library_service.map_archive_root(destination, local.id, self.root_id)
        destination.rollback()
        library_service.map_archive_root(destination, self.root_id, local.id)
        assert not destination.get(LibraryRoot, self.root_id)
        for scope in scopes:
            assert retrieval_service.resolve_scope(destination, scope).audio_ids == {
                self.aid
            }

    def test_large_conflict_probe_counts_only_intersections(self, destination):
        sid = self.segment()
        self.migrate(destination)
        connection = destination.connection().connection.driver_connection
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32)
        for count in (31, 33, 32768):
            tables = {"transcript_segments": [{"id": sid + i} for i in range(count)]}
            assert archive._id_conflicts(destination, tables) == {
                "transcript_segments": 1
            }
        assert destination.exec(select(TranscriptSegment.id)).one() == sid

    def test_inaccessible_subtree_does_not_hide_an_actual_deletion(self, monkeypatch):
        directory = self.path.parent / "nested"
        hidden = self.add_audio(directory / "kept.wav", root_id=self.root_id)
        self.path.unlink()
        original = Path.walk

        def partial(root, *, on_error):
            on_error(PermissionError(13, "unavailable", str(directory)))
            yield root, [], []

        with Session(self.engine) as session:
            monkeypatch.setattr(Path, "walk", partial)
            with pytest.raises(scanner.ScanEnumerationError):
                scanner.scan_library_root(session, self.root_id)
            assert not session.get(AudioItem, hidden.id).is_missing
            assert session.get(AudioItem, self.aid).is_missing
            monkeypatch.setattr(Path, "walk", original)
            assert scanner.scan_library_root(session, self.root_id)["missing"] == 0

    def test_stale_enumeration_cannot_retire_relinked_or_new_items(self, monkeypatch):
        original = scanner._iter_audio_candidates
        moved = self.path.with_name("moved.wav")

        def interleave(root):
            yield from original(root)
            self.path.rename(moved)
            route = f"/library-health/audio/{self.aid}/relink"
            body = {"candidate_path": str(moved)}
            confirmation = self.client.post(
                route + "-preview", headers=self.headers, json=body
            )
            body.update(confirmation.json()["confirmation"])
            self.client.post(route, headers=self.headers, json=body).raise_for_status()
            self.add_audio(root / "concurrent.wav", root_id=self.root_id)

        monkeypatch.setattr(scanner, "_iter_audio_candidates", interleave)
        with Session(self.engine) as session:
            assert scanner.scan_library_root(session, self.root_id)["missing"] == 0
            assert session.get(AudioItem, self.aid).file_path == str(moved)
            assert session.exec(select(AudioItem.is_missing)).all() == [False, False]

    def test_unreadable_original_cannot_transfer_user_record_to_copy(self, monkeypatch):
        nested = self.path.parent / "nested"
        nested.mkdir()
        original = nested / "original.wav"
        self.path.rename(original)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            s.get(AudioItem, self.aid).title_user = "original"
            s.commit()
            copy = original.parent.parent / "copy.wav"
            shutil.copyfile(original, copy)
            stat = Path.stat

            def denied(path, *args, **kwargs):
                if path == original:
                    raise PermissionError()
                return stat(path, *args, **kwargs)

            def partial(root, *, on_error):
                on_error(PermissionError(13, "unavailable", str(nested)))
                yield root, [], [copy.name]

            with monkeypatch.context() as patch:
                patch.setattr(Path, "walk", partial)
                patch.setattr(Path, "stat", denied)
                with pytest.raises(scanner.ScanEnumerationError):
                    scanner.scan_library_root(s, self.root_id)
            s.expire_all()
            assert s.get(AudioItem, self.aid).file_path == str(original)
            scanner.scan_library_root(s, self.root_id)
            assert s.get(AudioItem, self.aid).title_user == "original"
            second = s.exec(
                select(AudioItem).where(AudioItem.file_path == str(copy))
            ).one()
            assert second.id != self.aid and second.title_user is None

    @staticmethod
    def relink(session, aid, path):
        confirmation = relink_service.preview_safe_relink(session, aid, str(path))[
            "confirmation"
        ]
        relink_service.commit_safe_relink(session, aid, str(path), **confirmation)

    def test_health_keeps_ambiguous_imports_until_each_is_relinked(self, destination):
        second = self.path.with_name("b.wav")
        shutil.copyfile(self.path, second)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
        self.migrate(destination)
        root = library_service.create_library_root(destination, str(self.path.parent))
        scanner.scan_library_root(destination, root.id)

        def missing(count):
            summary = health_service.get_library_health_summary(destination)
            assert (
                summary["totals"]["missing"] == len(summary["missing_audio"]) == count
            )
            return [row["id"] for row in summary["missing_audio"]]

        ids = missing(2)
        task = health_task_service.create_health_task(destination)
        health_service.run_health_task(destination.get_bind(), task.id)
        destination.expire_all()
        assert missing(2) == ids
        self.relink(destination, ids[0], self.path)
        assert missing(1) == ids[1:]
        self.relink(destination, ids[1], second)
        missing(0)

    @pytest.mark.parametrize("size", [24, 25, 26, 1000])
    def test_progress_updates_do_not_reload_individual_audio(self, size):
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    dict(
                        file_name=f"{n}.wav",
                        file_path=str(self.path.with_name(f"{n}.wav")),
                        library_root_id=self.root_id,
                    )
                    for n in range(size - 1)
                ],
            )
            tid = health_task_service.create_health_task(s).id
        queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def observe(conn, cursor, statement, *args):
            if statement.lstrip().startswith("SELECT"):
                queries.append(statement)

        health_service.run_health_task(self.engine, tid)
        assert len(queries) <= 8 + 2 * ((size + 1) // 25)
        assert not any("WHERE audio_items.id = ?" in query for query in queries)
        with Session(self.engine) as s:
            assert s.get(LibraryHealthTask, tid).status == "done"
            summary = health_service.get_library_health_summary(s)
            assert summary["totals"]["missing"] == size - 1
            assert len(summary["missing_audio"]) == min(200, size - 1)
            if size > 201:
                first = summary["missing_audio"]
                shutil.copyfile(self.path, first[0]["file_path"])
                updated = health_service.get_library_health_summary(s)
                assert updated["totals"]["missing"] == size - 2
                assert updated["missing_audio"][:-1] == first[1:]
                assert updated["missing_audio"][-1]["id"] > first[-1]["id"]

    def test_old_available_probe_cannot_clear_a_new_missing_path(self, monkeypatch):
        with Session(self.engine) as s:
            s.get(AudioItem, self.aid).is_missing = True
            s.commit()

        moved = self.path.with_name("elsewhere.wav")
        probe = audio_service.probe_media

        def interleave(path, stamp):
            assert probe(path, stamp) is True
            with Session(self.engine) as other:
                item = other.get(AudioItem, self.aid)
                item.file_path = str(moved)
                item.is_missing = True
                other.commit()
            return True

        monkeypatch.setattr(audio_service, "probe_media", interleave)
        with Session(self.engine) as s:
            assert not audio_service.resolve_playback_queue(s, [self.aid])["items"]
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            assert item.file_path == str(moved) and item.is_missing

    @pytest.mark.parametrize(
        "operation", ["queue", "stream", "worker", "worker_with_transcript"]
    )
    def test_stale_missing_observation_cannot_undo_relink(self, operation, monkeypatch):
        moved = self.path.with_name("moved.wav")
        real_stat = Path.stat
        failure = tasks._mark_task_failed_or_canceled_after_exception
        triggered = False

        def move():
            nonlocal triggered
            triggered = True
            with Session(self.engine) as other:
                self.relink(other, self.aid, moved)

        def interleave(path, *args, **kwargs):
            if path == self.path and not triggered:
                self.path.rename(moved)
                move()
            return real_stat(path, *args, **kwargs)

        def finish(tid, error):
            move()
            failure(tid, error)

        if operation.startswith("worker"):
            if operation == "worker_with_transcript":
                self.revision()
            task_id = self.enqueue()
            self.path.rename(moved)
            monkeypatch.setattr(
                tasks, "_mark_task_failed_or_canceled_after_exception", finish
            )
            asyncio.run(tasks._worker_iteration())
        else:
            with Session(self.engine) as s:
                monkeypatch.setattr(Path, "stat", interleave)
                if operation == "queue":
                    assert audio_service.resolve_playback_queue(s, [self.aid])[
                        "skipped"
                    ]
                else:
                    version = s.get(AudioItem, self.aid).media_version
                    with pytest.raises(ServiceError) as error:
                        audio_media_service.get_audio_file_response(
                            s, self.aid, version
                        )
                    assert error.value.status_code == 404
        with Session(self.engine) as s:
            assert triggered
            item = s.get(AudioItem, self.aid)
            assert item.file_path == str(moved) and not item.is_missing
            if operation.startswith("worker"):
                assert s.get(AITask, task_id).error_code == "audio.file_missing"
                assert item.transcript_status == (
                    "done" if operation == "worker_with_transcript" else "none"
                )

    @pytest.mark.parametrize("outcome", ["failed", "canceled"])
    def test_replacement_does_not_inherit_task_outcome(self, outcome):
        tid = self.enqueue()
        tone(self.path, 9)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            if outcome == "canceled":
                request_task_cancel(s, tid)
                s.commit()
        if outcome == "failed":
            asyncio.run(tasks._worker_iteration())
        with Session(self.engine) as s:
            assert s.get(AITask, tid).status == outcome
            assert s.get(AudioItem, self.aid).transcript_status == "none"
        assert self.enqueue() != tid
