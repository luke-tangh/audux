"""File identity, missing observations and shared scan admission."""

import json
from itertools import permutations
import shutil
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app import scanner
from app.models import AudioItem, LibraryHealthTask, ScanTask, Transcript
from app.services import audio_deletion_service, duplicate_detection_service, health_service
from app.services import audio_media_service, audio_service, library_service
from app.services import deletion_preview, health_task_service
from app.services.audio_query import build_audio_items_stmt
from app.services.errors import ServiceError
from tests.test_confirmed_inputs import ConfirmedInputsFixture, tone


class TestScanOwnership(ConfirmedInputsFixture):
    @pytest.mark.parametrize("order", list(permutations(range(3))))
    def test_reused_path_with_cross_root_displacement_chain(self, order):
        roots = [self.add_library_root(self.root_path / name) for name in ("b", "c")]
        ids = [self.root_id, *(root.id for root in roots)]
        b, c = [Path(root.path) / "item.wav" for root in roots]
        tone(b, 2)
        tone(c, 3)
        self.scan(*ids)
        with Session(self.engine) as s:
            records = {}
            for item in s.exec(select(AudioItem)):
                item.title_user = str(item.id)
                item.play_count = item.id
                s.add(Transcript(audio_id=item.id, media_version=item.media_version, full_text=str(item.id)))
                records[Path(item.file_path)] = (item.id, item.content_sha256)
            s.commit()
        b.replace(c)
        self.path.replace(b)
        tone(self.path, 7)
        for _ in range(2):
            self.scan(*(ids[index] for index in order))
            with Session(self.engine) as s:
                for old, new in ((self.path, b), (b, c), (c, None)):
                    aid, digest = records[old]
                    item = s.get(AudioItem, aid)
                    assert item.is_missing == (new is None)
                    if new:
                        assert Path(item.file_path) == new
                    assert (item.title_user, item.play_count, item.content_sha256) == (str(aid), aid, digest)
                    assert s.exec(select(Transcript.is_current).where(Transcript.audio_id == aid)).one()

    @pytest.mark.parametrize("kind", ["scan", "health"])
    @pytest.mark.parametrize("phase", ["running", "done", "cancel", "failed"])
    def test_task_writes_survive_repeated_busy(self, monkeypatch, kind, phase):
        scan = kind == "scan"
        with Session(self.engine) as s:
            task = library_service.create_scan_task(s, self.root_id) if scan else health_task_service.create_health_task(s)
            tid = task.id
        attempts = 0
        stage = "done" if phase == "cancel" else phase
        blocker = Session(self.engine)

        def shorten(connection, *_):
            connection.execute("PRAGMA busy_timeout=15")

        def intercept(module):
            original = module.transition

            def transition(*args, **kwargs):
                nonlocal attempts
                if kwargs.get("status") == stage:
                    attempts += 1
                    if attempts == 1:
                        blocker.connection().exec_driver_sql("BEGIN IMMEDIATE")
                    if attempts == 3:
                        blocker.rollback()
                        if phase == "cancel":
                            with Session(self.engine) as other:
                                cancel = library_service.cancel_scan_task if scan else health_task_service.cancel_health_task
                                cancel(other, tid)
                return original(*args, **kwargs)

            monkeypatch.setattr(module, "transition", transition)

        def fail(*_):
            raise ValueError("test failure")

        intercept(scanner if scan else health_service if phase == "running" else health_task_service)
        event.listen(self.engine, "checkout", shorten)
        try:
            if phase == "failed":
                if scan:
                    monkeypatch.setattr(scanner, "_iter_audio_candidates", fail)
                else:
                    monkeypatch.setattr(health_service, "_run_health_check", fail)
            if scan:
                with Session(self.engine) as s:
                    if phase == "failed":
                        with pytest.raises(ValueError):
                            scanner.run_registered_scan(s, self.root_id, tid)
                    else:
                        scanner.run_registered_scan(s, self.root_id, tid)
            else:
                health_service.run_health_task(self.engine, tid)
        finally:
            blocker.close()
            event.remove(self.engine, "checkout", shorten)
        assert attempts == 3
        with Session(self.engine) as s:
            row = s.get(ScanTask if scan else LibraryHealthTask, tid)
            assert row.status == {"cancel": "canceled", "failed": "failed"}.get(phase, "done")
            if scan:
                assert library_service.create_scan_task(s, self.root_id).id != tid
            else:
                assert health_task_service.create_health_task(s).id != tid

    def test_one_scan_settles_a_cycle_across_three_roots(self):
        roots = [self.add_library_root(self.root_path / name) for name in ("b", "c")]
        b, c = [Path(root.path) / "item.wav" for root in roots]
        tone(b, 2)
        tone(c, 3)
        self.scan(*(root.id for root in roots))
        with Session(self.engine) as s:
            previous = {Path(row.file_path): row.id for row in s.exec(select(AudioItem))}
        temp = self.path.rename(self.path.with_suffix(".tmp"))
        b.rename(self.path)
        c.rename(b)
        temp.rename(c)
        self.scan(self.root_id)
        with Session(self.engine) as s:
            for source, target in ((self.path, c), (b, self.path), (c, b)):
                item = s.get(AudioItem, previous[source])
                assert not item.is_missing and Path(item.file_path) == target

    @pytest.mark.parametrize("order", list(permutations(range(3))))
    def test_cross_root_independent_copy_does_not_inherit_revision(self, order):
        self.revision()
        folders = [self.add_library_root(self.root_path / n) for n in ("b", "c")]
        ids = [self.root_id, *(r.id for r in folders)]
        copy, original = [Path(r.path) / "a.wav" for r in folders]
        shutil.copyfile(self.path, copy)
        self.path.rename(original)
        with Session(self.engine) as s:
            version = s.get(AudioItem, self.aid).media_version
        for _ in range(2):
            self.scan(*(ids[i] for i in order))
        tone(copy, 9)
        self.scan(*ids)
        with Session(self.engine) as s:
            row = s.get(AudioItem, self.aid)
            assert Path(row.file_path) == original and row.media_version == version
            assert s.exec(select(Transcript.is_current)).one()
            assert len(s.exec(select(AudioItem)).all()) == 2

    @pytest.mark.parametrize("order", list(permutations(range(3))))
    @pytest.mark.parametrize("replace", [0, 1])
    def test_cross_root_aliases_do_not_take_ownership(self, order, replace):
        self.revision()
        folders = [self.add_library_root(self.root_path / n) for n in ("b", "c")]
        ids = [self.root_id, *(r.id for r in folders)]
        paths = [Path(r.path) / "other.wav" for r in folders]
        try:
            paths[0].hardlink_to(self.path)
        except OSError:
            pytest.skip("Hard links unavailable")
        self.path.rename(paths[1])
        tone(self.path, 7)
        for _ in range(2):
            self.scan(*(ids[i] for i in order))
            with Session(self.engine) as s:
                assert s.get(AudioItem, self.aid).is_missing
                assert s.exec(select(Transcript.is_current)).one()
                assert not s.exec(select(AudioItem).where(AudioItem.file_path.in_(list(map(str, paths))))).all()
        paths[replace].unlink()
        tone(paths[replace], 8)
        for _ in range(2):
            self.scan(*ids)
            with Session(self.engine) as s:
                row = s.get(AudioItem, self.aid)
                assert not row.is_missing and Path(row.file_path) == paths[1 - replace]
                assert row.library_root_id == folders[1 - replace].id
                assert s.exec(select(Transcript.is_current)).one()

    def test_nested_folder_is_owned_by_deepest_root_even_when_disabled(self):
        parent = self.add_library_root(self.root_path)
        with Session(self.engine) as s:
            for enabled in (False, True):
                library_service.update_library_root(s, self.root_id, enabled)
                for rid in (parent.id, self.root_id, parent.id):
                    library_service.scan_root_sync(s, rid)
                    assert s.get(AudioItem, self.aid).library_root_id == self.root_id
                    assert bool(s.exec(build_audio_items_stmt(s)).all()) == enabled
                    assert bool(audio_service.resolve_playback_queue(s, [self.aid])["items"]) == enabled

    def test_ambiguous_links_preserve_unassigned_record_and_revision(self):
        self.revision()
        try:
            self.path.with_name("copy.wav").hardlink_to(self.path)
        except OSError:
            pytest.skip("Hard links are unavailable")
        self.path.rename(self.path.with_name("moved.wav"))
        tone(self.path, 3)
        self.scan()
        with Session(self.engine) as s:
            original = s.get(AudioItem, self.aid)
            assert original.is_missing
            assert s.exec(select(Transcript.is_current)).one()
            with pytest.raises(ServiceError) as error:
                audio_media_service.get_audio_file_response(s, self.aid, original.media_version)
            assert error.value.status_code == 404

    @pytest.mark.parametrize("case", ["nested", "readded", "overwrite", "cross", "reverse", "reuse"])
    def test_displaced_recordings_across_roots(self, case):
        self.revision()
        roots = [self.root_id]
        other = self.path.with_name("second.wav")
        if case in {"cross", "reverse", "reuse"}:
            target = self.add_library_root(self.root_path / "dest")
            roots.append(target.id)
            other = Path(target.path) / other.name
        tone(other, 2)
        self.scan(*roots)
        with Session(self.engine) as s:
            original = s.get(AudioItem, self.aid)
            original.title_user = "edited"
            original.play_count = 4
            version = original.media_version
            second = s.exec(select(AudioItem).where(AudioItem.id != self.aid)).one()
            second_id, second_version = second.id, second.media_version
            s.commit()
            if case == "readded":
                library_service.delete_library_root(s, self.root_id)
                roots = [library_service.create_library_root(s, str(self.path.parent)).id]
            if case == "nested":
                roots = [library_service.create_library_root(s, str(self.root_path)).id]
        if case == "reverse":
            roots.reverse()
        if case == "overwrite":
            self.path.replace(other)
        elif case == "reuse":
            other = self.path.rename(other.with_name("moved.wav"))
            tone(self.path, 7)
        else:
            tmp = self.path.rename(self.path.with_name("temp.wav"))
            other.rename(self.path)
            tmp.rename(other)
        for _ in range(2):
            self.scan(*roots)
        with Session(self.engine) as s:
            original = s.get(AudioItem, self.aid)
            assert (Path(original.file_path), original.media_version) == (other, version)
            assert not original.is_missing and original.title_user == "edited" and original.play_count == 4
            assert s.exec(select(Transcript.is_current)).one()
            second = s.get(AudioItem, second_id)
            assert second.media_version == second_version
            assert second.is_missing == (case == "overwrite")
            if case not in {"reuse", "overwrite"}:
                assert Path(second.file_path) == self.path

    def test_hash_recheck_allows_writers_and_reads_input_a_constant_number_of_times(self, monkeypatch):
        with Session(self.engine) as s:
            for n in range(60):
                path = self.path.with_name(f"{n}.wav")
                shutil.copyfile(self.path, path)
                s.add(AudioItem(file_name=path.name, file_path=str(path), library_root_id=self.root_id))
            s.commit()
            ids = s.exec(select(AudioItem.id)).all()
            tid = health_task_service.create_health_task(s, "duplicate_hash", ids).id
            scan_id = library_service.create_scan_task(s, self.root_id).id
        reads = []

        def observe(conn, cursor, statement, *args):
            if statement.startswith("SELECT") and "library_health_tasks.input_json" in statement:
                reads.append(statement)

        original = duplicate_detection_service.update_task_progress
        stat = Path.stat
        verified = []

        def check(path, *args, **kwargs):
            if path.parent == self.path.parent and path.suffix == ".wav":
                if not verified:
                    with Session(self.engine) as concurrent:
                        concurrent.connection().exec_driver_sql("PRAGMA busy_timeout=20")
                        library_service.cancel_scan_task(concurrent, scan_id)
                verified.append(path)
            return stat(path, *args, **kwargs)

        def progress(*args, **kwargs):
            original(*args, **kwargs)
            if kwargs["processed"] == len(ids):
                monkeypatch.setattr(Path, "stat", check)

        monkeypatch.setattr(duplicate_detection_service, "update_task_progress", progress)
        event.listen(self.engine, "before_cursor_execute", observe)
        try:
            health_service.run_health_task(self.engine, tid)
        finally:
            event.remove(self.engine, "before_cursor_execute", observe)
        assert len(verified) == len(ids)
        assert len(reads) <= 3
        with Session(self.engine) as s:
            task = s.get(LibraryHealthTask, tid)
            assert task.status == "done" and task.processed_items == len(ids)
            assert s.get(ScanTask, scan_id).status == "canceled"

    @pytest.mark.parametrize("action", ["replace", "delete", "unscanned", "none"])
    def test_hash_publication_rechecks_each_recording(self, monkeypatch, action):
        other = self.path.with_name("other.wav")
        shutil.copyfile(self.path, other)
        self.scan()
        with Session(self.engine) as s:
            ids = s.exec(select(AudioItem.id).order_by(AudioItem.id)).all()
            tid = health_task_service.create_health_task(s, "duplicate_hash", ids).id
        progress = duplicate_detection_service.update_task_progress

        def interleave(*args, **kwargs):
            progress(*args, **kwargs)
            if kwargs["processed"] != 1:
                return
            if action in {"replace", "unscanned"}:
                tone(self.path, 3)
                if action == "replace":
                    self.scan()
            elif action == "delete":
                with Session(self.engine) as s:
                    audio_deletion_service.delete_audio_item(
                        s, self.aid, s.get(AudioItem, self.aid).media_version,
                        deletion_preview.audio(s, self.aid)["revision"],
                    )

        monkeypatch.setattr(duplicate_detection_service, "update_task_progress", interleave)
        health_service.run_health_task(self.engine, tid)
        with Session(self.engine) as s:
            task = s.get(LibraryHealthTask, tid)
            assert task.status == "done"
            result = json.loads(task.result_json)
            assert len(result["confirmed_groups"]) == int(action == "none")
            assert [e["audio_id"] for e in result["errors"]] == ([] if action == "none" else [self.aid])

    def scan(self, *roots):
        for root in roots or [self.root_id]:
            with Session(self.engine) as s:
                scanner.scan_library_root(s, root)

    @pytest.mark.parametrize("count", [1, 2, 3])
    def test_occupied_rename_preserves_identity(self, count):
        self.revision()
        paths = [
            self.path.with_name(f"{i}.wav") if i else self.path for i in range(count)
        ]
        for i, path in enumerate(paths[1:], 1):
            tone(path, i)
        self.scan()
        with Session(self.engine) as s:
            rows = list(s.exec(select(AudioItem)))
            original = {a.id: (a.content_sha256, a.media_version) for a in rows}
            for audio in rows:
                audio.title_user = str(audio.id)
                audio.play_count = 3
            s.commit()
        temp = self.path.rename(self.path.with_name("moved.wav"))
        if count == 1:
            tone(self.path, 5)
        else:
            for i in range(1, count):
                paths[i].rename(paths[i - 1])
            temp.rename(paths[-1])
        self.scan()
        self.scan()
        with Session(self.engine) as s:
            assert len(s.exec(select(AudioItem.id)).all()) == max(2, count)
            for aid, pair in original.items():
                audio = s.get(AudioItem, aid)
                assert (audio.content_sha256, audio.media_version) == pair
                assert audio.title_user == str(aid) and audio.play_count == 3
                assert not audio.is_missing
            assert Path(s.get(AudioItem, self.aid).file_path) == (
                temp if count == 1 else paths[-1]
            )
            assert s.exec(select(Transcript.is_current)).one()

    def test_swap_rolls_back_temporary_paths_if_reindex_fails(self, monkeypatch):
        from app.modules.retrieval import indexes

        second = self.path.with_name("second.wav")
        tone(second, 8)
        self.scan()
        temporary = self.path.rename(self.path.with_name("temporary.wav"))
        second.rename(self.path)
        temporary.rename(second)

        def fail(*args):
            raise RuntimeError("synthetic write failure")

        with monkeypatch.context() as patch:
            patch.setattr(indexes, "refresh_indexes", fail)
            with pytest.raises(RuntimeError, match="synthetic write failure"):
                self.scan()
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).file_path == str(self.path)
            assert set(s.exec(select(AudioItem.file_path))) == {
                str(self.path),
                str(second),
            }
        self.scan()
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).file_path == str(second)

    @pytest.mark.parametrize("read", ["play", "queue", "partial"])
    def test_missing_path_does_not_confirm_missing_original(self, read, monkeypatch):
        self.revision()
        other = self.add_library_root(self.root_path / "other")
        copy = Path(other.path) / "copy.wav"
        shutil.copyfile(self.path, copy)
        renamed = self.path.rename(self.path.with_name("renamed.wav"))
        with Session(self.engine) as s:
            if read == "play":
                with pytest.raises(ServiceError):
                    audio_media_service.get_audio_file_response(
                        s, self.aid, s.get(AudioItem, self.aid).media_version
                    )
            elif read == "queue":
                audio_service.resolve_playback_queue(s, [self.aid])
            else:
                with monkeypatch.context() as patch:

                    def partial(root, unreadable):
                        unreadable.append(root / "offline")
                        return iter(())

                    patch.setattr(scanner, "_readable_candidates", partial)
                    with pytest.raises(scanner.ScanEnumerationError):
                        scanner.scan_library_root(s, self.root_id)
            s.expire_all()
            audio = s.get(AudioItem, self.aid)
            assert audio.is_missing and not audio.missing_on_scan
        self.scan(other.id, self.root_id, other.id, self.root_id)
        with Session(self.engine) as s:
            assert Path(s.get(AudioItem, self.aid).file_path) == renamed
            assert s.exec(select(Transcript.audio_id)).one() == self.aid
            assert len(s.exec(select(AudioItem)).all()) == 2

    def test_source_scan_can_confirm_a_missing_path_after_playback(self):
        other = self.add_library_root(self.root_path / "other")
        moved = Path(other.path) / "copy.wav"
        shutil.copyfile(self.path, moved)
        self.path.unlink()
        with Session(self.engine) as s:
            audio_service.resolve_playback_queue(s, [self.aid])
        self.scan(other.id, self.root_id, other.id)
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            assert Path(item.file_path) == moved
            assert not item.missing_on_scan and not item.is_missing

    @pytest.mark.parametrize("outcome", ["done", "failed", "canceled"])
    def test_sync_registration(self, monkeypatch, outcome):
        original = scanner._readable_candidates

        def interleave(*args):
            for operation in (
                library_service.delete_library_root,
                library_service.create_scan_task,
            ):
                with (
                    Session(self.engine) as other,
                    pytest.raises(ServiceError) as conflict,
                ):
                    operation(other, self.root_id)
                assert conflict.value.status_code == 409
            if outcome == "failed":
                raise scanner.ScanEnumerationError("incomplete")
            if outcome == "canceled":
                with Session(self.engine) as other:
                    library_service.cancel_scan_task(
                        other, other.exec(select(ScanTask.id)).one()
                    )
            yield from original(*args)

        monkeypatch.setattr(scanner, "_readable_candidates", interleave)
        with Session(self.engine) as s:
            if outcome == "failed":
                with pytest.raises(ServiceError):
                    library_service.scan_root_sync(s, self.root_id)
            else:
                library_service.scan_root_sync(s, self.root_id)
            assert s.exec(select(ScanTask.status)).one() == outcome
            library_service.delete_library_root(s, self.root_id)
