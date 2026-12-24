"""Versioned approvals, serialized writes and bounded reads on a synthetic library."""

import asyncio
import json
from pathlib import Path

import pytest
from app import organization_tasks as worker
from app import provider_runtime, scanner, task_handlers, tasks
from app.models import (
    AITask,
    AudioItem,
    AudioTag,
    OrganizationRun,
    OrganizationTask,
    PlaybackEvent,
    Tag,
    Transcript,
    TranscriptChapter,
)
from app.schemas import (
    AgentRunCreate,
    AgentScope,
    OrganizationRunApply,
)
from app.services import agent_operation_service as op
from app.services import agent_service as agent
from app.services import audio_media_service as covers
from app.services import organization_run_service as runs
from app.services import playback_service as play
from app.services import tag_service as tags
from app.services.errors import ServiceError
from sqlalchemy import event, insert
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select
from tests.test_confirmed_inputs import tone
from tests.test_workflow_boundaries import WorkflowFixture
from tests.api_test_support import confirmed_conversation


class TestCrossWindowChanges(WorkflowFixture):
    def swap(self):
        tone(self.path, 7)
        with Session(self.engine) as s:
            scanner.scan_library_root(s, self.root_id)
            item = s.get(AudioItem, self.aid)
            item.title_user = "NewLabel"
            s.add(item)
            s.commit()

    def receive(self, monkeypatch):
        actual = []

        async def stub(**kwargs):
            actual.append(
                Path(kwargs["file_path"]).read_bytes() == self.path.read_bytes()
            )
            return {"full_text": str(9)}

        monkeypatch.setattr(provider_runtime, "transcribe_external_audio", stub)
        return actual

    def run_worker(self):
        asyncio.run(tasks._worker_iteration())

    def test_preview_and_playback_reject_replaced_audio(self, monkeypatch):
        actual = self.receive(monkeypatch)
        tid = self.enqueue()
        old = self.transcript_target(self.aid)["media_version"]
        self.client.post(f"/ai-tasks/{tid}/cancel", params={"expected_attempt": 0}, headers=self.headers)
        self.swap()
        assert self.transcript_target(self.aid)["media_version"] != old
        assert (
            self.client.post(
                self.url + "/analysis-preview",
                params=dict(media_version=old),
                headers=self.headers,
            ).status_code
            == 409
        )
        for target in (dict(audio_id=self.aid, media_version=old), dict(task_id=tid)):
            assert (
                self.client.post(
                    "/asr/preview", json=target, headers=self.headers
                ).status_code
                == 409
            )
        assert (
            self.client.get(
                self.url + "/file", params=dict(media_version=old), headers=self.headers
            ).status_code
            == 409
        )
        assert (
            self.client.get(
                self.url + "/file",
                params=self.media_params(self.aid),
                headers=self.headers,
            ).status_code
            == 200
        )
        self.run_worker()
        assert not actual

    def test_retry_attempt(self, monkeypatch):
        actual = self.receive(monkeypatch)
        tid = self.enqueue()

        def cancel(attempt):
            assert (
                self.client.post(
                    f"/ai-tasks/{tid}/cancel", params={"expected_attempt": attempt}, headers=self.headers
                ).status_code
                == 200
            )

        cancel(0)
        params = {**self.upload_params(task_id=tid), "expected_attempt": 0}
        url = f"/ai-tasks/{tid}/retry"
        assert (
            self.client.post(url, headers=self.headers, params=params).status_code
            == 200
        )
        cancel(1)
        assert (
            self.client.post(url, headers=self.headers, params=params).status_code
            == 409
        )
        with Session(self.engine) as s:
            assert s.get(AITask, tid).retry_count == 1
        self.run_worker()
        assert not actual

    @pytest.mark.parametrize("mode", ["single", "batch", "agent"])
    @pytest.mark.parametrize("prior", [True, False])
    def test_preview_revision(self, monkeypatch, mode, prior):
        if prior:
            self.revision()
        actual = self.receive(monkeypatch)
        if mode == "single":
            plan = self.upload_params(audio_id=self.aid)
        elif mode == "batch":
            plan = self.batch("transcribe")
        else:
            rid = self.agent_run()
            with Session(self.engine) as s:
                plan = op.create_plan_from_proposals(
                    s,
                    rid,
                    [
                        dict(
                            tool_name="queue_transcription",
                            arguments=dict(audio_ids=[self.aid]),
                        )
                    ],
                )
        r = self.client.post(
            self.url + "/transcript",
            headers=self.headers,
            json={
                **self.transcript_target(self.aid),
                "source_type": "manual",
                "full_text": str(17),
            },
        )
        assert r.status_code == 200
        later = r.json()["transcript"]["id"]
        if mode == "single":
            assert (
                self.client.post(
                    self.url + "/transcribe", headers=self.headers, params=plan
                ).status_code
                == 409
            )
        elif mode == "batch":
            assert self.submit(plan)["created"] == 0
        else:
            with Session(self.engine) as s, pytest.raises(ServiceError):
                op.approve_and_execute(s, plan["id"], plan["fingerprint"])
        self.run_worker()
        assert not actual
        with Session(self.engine) as s:
            assert s.get(Transcript, later).is_current

    def test_scope_read(self, monkeypatch):
        with Session(self.engine) as s:
            scope = AgentScope(kind="audio", audio_id=self.aid)
            initial = agent.create_conversation(s, confirmed_conversation(s, scope))
        original = agent.resolve_scope

        def interleave(*args, **kwargs):
            rows = original(*args, **kwargs)
            monkeypatch.setattr(agent, "resolve_scope", original)
            self.swap()
            return rows

        monkeypatch.setattr(agent, "resolve_scope", interleave)
        r = self.client.get(
            "/agent/conversations/" + str(initial["id"]), headers=self.headers
        )
        assert r.status_code == 200
        detail = r.json()
        assert detail["scope_label"] == initial["scope_label"]
        with Session(self.engine) as s:
            fresh = agent.get_conversation(s, initial["id"])
            assert fresh["scope_label"] != detail["scope_label"]
            assert (
                detail["scope_revision"]
                == initial["scope_revision"]
                != fresh["scope_revision"]
            )
            with pytest.raises(ServiceError, match="Scope changed"):
                agent.create_run(
                    s,
                    initial["id"],
                    AgentRunCreate(
                        content=str(1), expected_scope_revision=detail["scope_revision"]
                    ),
                )

    def test_stale_decision_and_category_apply_keep_previous_values(self, monkeypatch):
        sid = self.segment()
        rid, rows = self.generate(
            monkeypatch, {"description": {"text": str(4), "segment_ids": [sid]}}
        )
        pid = rows[0]["id"]
        before = self.review_params(rid)
        accepted = self.decide(pid, edited_value={"text": str(5)})
        assert accepted.status_code == 200
        first = accepted.json()["review_revision"]
        assert self.decide(pid, "pending").status_code == 200
        assert self.decide(pid, **before).status_code == 409
        assert self.decide(pid, edited_value={"text": str(6)}).status_code == 200
        result = self.client.post(
            f"/organization-runs/{rid}/apply",
            headers=self.headers,
            json={"categories": ["description"], "expected_review_revision": first},
        )
        assert result.status_code == 409
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).description_user != str(6)
            events = [
                e["detail"]
                for e in runs.get_run(s, rid)["audit_events"]
                if e["event_type"] == "proposal.accepted"
            ]
            assert events[0]["before"]["text"] == str(4)
            assert [e["value"]["text"] for e in events] == [str(5), str(6)]

    def test_chapter_order_across_sources_and_equal_start_times(self, monkeypatch):
        sid = self.segment()
        with Session(self.engine) as session:
            revision = session.exec(
                select(Transcript).where(Transcript.is_current)
            ).one()
            session.add(
                TranscriptChapter(
                    transcript_id=revision.id,
                    chapter_index=0,
                    title="manual",
                    start_seconds=0,
                    end_seconds=0.4,
                )
            )
            session.commit()
        chapters = [
            dict(title=str(i), start_seconds=t, end_seconds=t + 0.3, segment_ids=[sid])
            for i, t in enumerate([0.5, 0])
        ]
        rid, rows = self.generate(monkeypatch, {"chapters": chapters})
        for row in rows:
            assert self.decide(row["id"]).status_code == 200
        with Session(self.engine) as s:
            runs.apply_run(
                s,
                rid,
                OrganizationRunApply(**self.review_params(rid), categories=["chapter"]),
            )
        result = self.client.get(self.url + "/transcript", headers=self.headers).json()[
            "chapters"
        ]
        assert [(r["start_seconds"], r["end_seconds"]) for r in result] == [
            (0.0, 0.3),
            (0.0, 0.4),
            (0.5, 0.8),
        ]
        assert [r["chapter_index"] for r in result] == [0, 1, 2]
        assert result[1]["source_type"] == "user"

    def test_stale_relocation(self):
        target = self.path.with_name("other.wav")
        tone(target, 5)
        previous = self.location_params(self.aid)
        last = self.path.with_name("third.wav")
        tone(last, 7)
        first_change = self.client.post(
            self.url + "/relocate",
            headers=self.headers,
            json={**previous, "file_path": str(last)},
        )
        assert first_change.status_code == 200
        second = self.revision()
        response = self.client.post(
            self.url + "/relocate",
            json={**previous, "file_path": str(target)},
            headers=self.headers,
        )
        assert response.status_code == 409
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).file_name == last.name
            assert s.get(Transcript, second["id"]).is_current

    def test_interrupted_owned(self, monkeypatch):
        actual = self.receive(monkeypatch)
        rid = self.organize(True)
        tid = self.attach(rid)
        tasks.recover_interrupted_tasks()
        runs.recover_interrupted_runs(self.engine)
        with Session(self.engine) as s:
            assert s.get(OrganizationRun, rid).status == "interrupted"
            assert runs.cancel_run(s, rid, expected_attempt=1)["status"] == "interrupted"
            from app.services import deletion_preview
            runs.delete_run(s, rid, confirm=True, expected_revision=deletion_preview.organization(s, rid)["revision"])
            assert not s.exec(select(OrganizationTask)).all()
            assert s.get(AITask, tid).status == "canceled"
        self.run_worker()
        assert not actual

    def assert_writer_reserved(self, *args):
        with Session(self.engine) as other:
            other.connection().exec_driver_sql("PRAGMA busy_timeout=1")
            with pytest.raises(OperationalError, match="locked"):
                other.connection().exec_driver_sql("BEGIN IMMEDIATE")

    def test_tag_index(self):
        from app.search import search_audio_ids
        from app.services.retrieval_service import search_segments

        with Session(self.engine) as s:
            tid = tags.add_tags_to_audio(s, self.aid, ["beforetag"], **self.media_params(self.aid))[0].id
            event.listen(s, "before_flush", self.assert_writer_reserved, once=True)
            tags.update_tag(s, tid, "aftertag")
            assert search_audio_ids(s, "aftertag") == [self.aid]
            assert not search_audio_ids(s, "beforetag")
            assert (
                search_segments(s, "aftertag", AgentScope())["items"][0]["audio_id"]
                == self.aid
            )
            assert not search_segments(s, "beforetag", AgentScope())["items"]

    def test_late_heartbeat_cannot_shorten_finished_event(self):
        with Session(self.engine) as s:
            eid = play.start_playback_event(
                s, self.aid, 0, s.get(AudioItem, self.aid).media_version
            ).id
            event.listen(s, "before_flush", self.assert_writer_reserved, once=True)
            play.update_playback_event(
                s,
                eid,
                listened_seconds=30,
                end_position_seconds=30,
                completed=True,
                finish=True,
                end_reason="ended",
            )
        with Session(self.engine) as s:
            play.update_playback_event(
                s,
                eid,
                listened_seconds=5,
                end_position_seconds=5,
                completed=False,
                finish=False,
                end_reason=None,
            )
            value = s.get(PlaybackEvent, eid)
            assert (
                value.ended_at
                and value.completed
                and value.listened_seconds == 30
                and value.end_position_seconds == 30
            )

    def test_playlist_order(self):
        from app.models import Playlist, PlaylistItem
        from app.schemas import PlaylistItemMove
        from app.services import playlist_service as ps

        with Session(self.engine) as s:
            pl = Playlist(name="playlist")
            audio = AudioItem(
                file_name="other.wav", file_path=str(self.path.with_name("other.wav"))
            )
            s.add_all([pl, audio])
            s.commit()
            pid, other_id = pl.id, audio.id
            event.listen(s, "before_flush", self.assert_writer_reserved, once=True)
            ps.add_audio_to_playlist(s, pid, other_id, s.get(AudioItem, other_id).media_version)
            last = ps.add_audio_to_playlist(s, pid, self.aid, s.get(AudioItem, self.aid).media_version)
            assert last.order_index == 1
            mid = last.id
            last.order_index = 0
            s.commit()
        with Session(self.engine) as s:
            assert ps.move_playlist_item(
                s, pid, mid, PlaylistItemMove(direction="up")
            ) == {"ok": True}
        with Session(self.engine) as s:
            members = s.exec(
                select(PlaylistItem).order_by(PlaylistItem.order_index, PlaylistItem.id)
            ).all()
            assert [r.order_index for r in members] == [0, 1] and members[0].id == mid
            anchor = members[1].id
        for move, expected in [
            (dict(direction="down"), 1),
            (dict(before_item_id=anchor), 0),
            (dict(after_item_id=anchor), 1),
        ]:
            with Session(self.engine) as s:
                ps.move_playlist_item(s, pid, mid, PlaylistItemMove(**move))
                assert s.get(PlaylistItem, mid).order_index == expected

    @pytest.mark.parametrize("optype", ["delete", "replace"])
    def test_cover_failure(self, monkeypatch, optype):
        testdir = self.root_path / "covers"
        monkeypatch.setattr(covers, "COVERS_DIR", testdir)
        from app.services import media_paths

        monkeypatch.setattr(media_paths, "COVERS_DIR", testdir)
        with Session(self.engine) as s:
            old = covers.upload_audio_cover_data(
                s, self.aid, "one.png", "image/png", bytes([1]), **self.cover_params(self.aid)
            ).cover_path

        def fail(*args):
            raise RuntimeError("commit failed")

        with Session(self.engine) as s:
            event.listen(s, "before_commit", fail, once=True)
            with pytest.raises(RuntimeError):
                if optype == "delete":
                    covers.delete_audio_cover(s, self.aid, **self.cover_params(self.aid))
                else:
                    covers.upload_audio_cover_data(
                        s, self.aid, "two.jpg", "image/jpeg", bytes([2]), **self.cover_params(self.aid)
                    )
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).cover_path == old and Path(
                old
            ).read_bytes() == bytes([1])
            assert list(testdir.iterdir()) == [Path(old)]

    def test_restore_drops_missing_managed_cover_reference(self, monkeypatch):
        from app import db
        from app.services import backup_service as backups, media_paths

        directory = self.root_path / "covers"
        for module in (covers, media_paths):
            monkeypatch.setattr(module, "COVERS_DIR", directory)
        for module in (db, backups):
            monkeypatch.setattr(module, "BACKUPS_DIR", self.root_path / "snapshots")
        for name in ("PENDING_RESTORE_PATH", "RESTORE_RESULT_PATH"):
            monkeypatch.setattr(backups, name, self.root_path / name)
        with Session(self.engine) as session:
            def upload(value):
                return covers.upload_audio_cover_data(
                    session, self.aid, "one.png", "image/png", bytes([value]), **self.cover_params(self.aid)
                ).cover_path

            previous = upload(1)
            snapshot = backups.create_database_backup(session)["id"]
            current = upload(2)
            assert not Path(previous).exists()
            check = backups.restore_preflight(session, snapshot)
            assert check["ok"]
            backups.schedule_database_restore(session, snapshot, check["backup"]["sha256"])
        self.engine.dispose()
        backups.initialize_database_with_pending_restore()
        with Session(self.engine) as s:
            assert s.get(AudioItem, self.aid).cover_path == previous
        covers.recover_pending_covers(self.engine)
        with Session(self.engine) as s:
            item = s.get(AudioItem, self.aid)
            assert item.cover_path is item.cover_source is None
            assert Path(current).is_file()
            scanner.scan_library_root(s, self.root_id)
            assert s.get(AudioItem, self.aid).cover_source != "user"

    def test_cover_restart_only_cleans_pending_unreferenced_uploads(self, monkeypatch):
        from app.services import media_paths

        directory = self.root_path / "covers"
        monkeypatch.setattr(covers, "COVERS_DIR", directory)
        monkeypatch.setattr(media_paths, "COVERS_DIR", directory)
        with Session(self.engine) as session:
            saved = covers.upload_audio_cover_data(
                session, self.aid, "one.png", "image/png", bytes([1]), **self.cover_params(self.aid)
            )
            committed = Path(saved.cover_path)
        pending = directory / ("audio_1_" + "a" * 32 + ".png")
        other = directory / "unrelated.png"
        pending.touch()
        other.touch()
        covers._mark_pending(pending)
        covers._mark_pending(committed)
        covers.recover_pending_covers(self.engine)
        assert set(directory.iterdir()) == {committed, other}

    @pytest.mark.parametrize("delete", [True, False])
    def test_cover_restart_after_commit_finishes_cleanup(self, monkeypatch, delete):
        from app.services import media_paths

        directory = self.root_path / "covers"
        monkeypatch.setattr(covers, "COVERS_DIR", directory)
        monkeypatch.setattr(media_paths, "COVERS_DIR", directory)
        with Session(self.engine) as session:
            old = Path(
                covers.upload_audio_cover_data(
                    session, self.aid, "one.png", "image/png", bytes([1]), **self.cover_params(self.aid)
                ).cover_path
            )

        def interrupt(path):
            assert Path(path) == old
            raise SystemExit(17)

        with (
            monkeypatch.context() as patch,
            Session(self.engine) as session,
            pytest.raises(SystemExit),
        ):
            patch.setattr(covers, "delete_managed_cover_file", interrupt)
            if delete:
                covers.delete_audio_cover(session, self.aid, **self.cover_params(self.aid))
            else:
                covers.upload_audio_cover_data(
                    session, self.aid, "two.png", "image/png", bytes([2]), **self.cover_params(self.aid)
                )
        assert old.exists()
        covers.recover_pending_covers(self.engine)
        assert not old.exists()
        with Session(self.engine) as session:
            current = session.get(AudioItem, self.aid).cover_path
            if delete:
                assert current is None and not list(directory.iterdir())
            else:
                assert list(directory.iterdir()) == [Path(current)]
                assert Path(current).read_bytes() == bytes([2])

    def test_cover_write_failure_keeps_old_bytes(self, monkeypatch):
        from app.services import media_paths

        directory = self.root_path / "covers"
        monkeypatch.setattr(covers, "COVERS_DIR", directory)
        monkeypatch.setattr(media_paths, "COVERS_DIR", directory)
        with Session(self.engine) as session:
            old = Path(
                covers.upload_audio_cover_data(
                    session, self.aid, "one.png", "image/png", bytes([1]), **self.cover_params(self.aid)
                ).cover_path
            )
            original = Path.open

            def no_space(path, mode="r", *args, **kwargs):
                if mode == "xb" and path.parent == directory:
                    raise OSError("no space")
                return original(path, mode, *args, **kwargs)

            monkeypatch.setattr(Path, "open", no_space)
            with pytest.raises(OSError, match="no space"):
                covers.upload_audio_cover_data(
                    session, self.aid, "two.png", "image/png", bytes([2]), **self.cover_params(self.aid)
                )
            assert session.get(AudioItem, self.aid).cover_path == str(old)
            assert old.read_bytes() == bytes([1])
            assert list(directory.iterdir()) == [old]

    def test_suggestions(self):
        self.submit(self.batch("analyze"))
        task = self.claim()
        _, _, source = task_handlers._prepare_analysis(task)
        task_handlers._publish_analysis(
            task, source, json.dumps(dict(description=str(8), tags=["proposed"]))
        )
        url = self.url + "/ai-suggestions"
        result = self.client.get(url, headers=self.headers).json()
        args = {key: result[key] for key in ["task_id", "attempt", "media_version"]}
        assert result["tags"] == ["proposed"]
        assert (
            self.client.post(
                url + "/accept",
                headers=self.headers,
                json={**args, "kind": "description", "expected_description": ""},
            ).status_code
            == 200
        )
        assert self.client.get(url, headers=self.headers).json()["tags"] == ["proposed"]
        assert (
            self.client.post(
                url + "/accept",
                headers=self.headers,
                json={**args, "kind": "tags", "tags": ["proposed"]},
            ).status_code
            == 200
        )

    @pytest.mark.parametrize("size", [64, 65])
    def test_long_language(self, size):
        self.submit(self.batch("analyze"))
        task = self.claim()
        _, _, source = task_handlers._prepare_analysis(task)
        task_handlers._publish_analysis(
            task, source, json.dumps(dict(description=str(8), language="x" * size))
        )
        with Session(self.engine) as s:
            a = s.get(AudioItem, self.aid)
            assert a.language == ("x" * 64 if size == 64 else None)
            assert s.get(AITask, task.id).status == "done"
            version = a.media_version
            a.language = "x" * size
            s.commit()
        r = self.client.request(
            "PATCH",
            self.url,
            headers=self.headers,
            json={
                "media_version": version,
                "changes": {"language": "en"},
                "expected": {"language": "x" * size},
            },
        )
        assert r.status_code == 200

    @pytest.mark.parametrize("size", [1, 30, 52])
    def test_conversation_detail_queries(self, size):
        with Session(self.engine) as s:
            initial = agent.create_conversation(s, confirmed_conversation(s))
            cid = initial["id"]
            for _ in range(size):
                r = agent.create_run(
                    s,
                    cid,
                    AgentRunCreate(
                        expected_scope_revision=initial["scope_revision"],
                        content=str(1),
                    ),
                )
                agent.cancel_run(s, r["id"])
        statements = []

        def collect(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                statements.append(1)

        event.listen(self.engine, "before_cursor_execute", collect)
        try:
            with Session(self.engine) as s:
                detail = agent.get_conversation(s, cid)
                assert len(statements) <= 10
                statements.clear()
                exported = agent.export_conversation(s, cid)
                assert len(statements) <= 12
        finally:
            event.remove(self.engine, "before_cursor_execute", collect)
        assert len(detail["runs"]) == min(50, size)
        assert len(exported["runs"]) == len(exported["messages"]) == size
        if size > 50:
            assert detail["has_older_messages"]
            older = self.client.get(
                f"/agent/conversations/{cid}",
                params={"before_message_id": detail["messages"][0]["id"]},
                headers=self.headers,
            ).json()
            assert not older["has_older_messages"]
            assert [m["id"] for m in older["messages"] + detail["messages"]] == [
                m["id"] for m in exported["messages"]
            ]

    @pytest.mark.parametrize("cancel", [True, False])
    def test_single_confirmation_is_consumed(self, monkeypatch, cancel):
        sent = self.receive(monkeypatch)
        p = self.upload_params(audio_id=self.aid)
        res = self.client.post(self.url + "/transcribe", headers=self.headers, params=p)
        assert res.status_code == 200
        if cancel:
            assert (
                self.client.post(
                    f"/ai-tasks/{res.json()['id']}/cancel", params={"expected_attempt": 0}, headers=self.headers
                ).status_code
                == 200
            )
        self.run_worker()
        assert (
            self.client.post(
                self.url + "/transcribe", headers=self.headers, params=p
            ).status_code
            == 409
        )
        self.run_worker()
        assert sent == ([] if cancel else [True])

    def test_deleted_root_after_preview(self, monkeypatch):
        from app.services import library_service

        sent = self.receive(monkeypatch)
        p = self.upload_params(audio_id=self.aid)
        with Session(self.engine) as s:
            library_service.delete_library_root(s, self.root_id)
        res = self.client.post(self.url + "/transcribe", headers=self.headers, params=p)
        assert res.status_code in (400, 409)
        self.run_worker()
        assert not sent

    @pytest.mark.parametrize("size", [51, 150])
    def test_failed_overview(self, size):
        with Session(self.engine) as s:
            s.execute(
                insert(AudioItem),
                [
                    dict(
                        file_name=f"{i}.wav", file_path=str(self.root_path / f"{i}.wav")
                    )
                    for i in range(1, size)
                ],
            )
            s.commit()
        rid = self.organize()
        asyncio.run(worker.execute_run(rid))
        status = self.client.get(
            f"/organization-runs/{rid}/status", headers=self.headers
        )
        overview = self.client.get(
            f"/organization-runs/{rid}", params={"overview": True}, headers=self.headers
        )
        assert status.status_code == overview.status_code == 200
        assert len(overview.content) < 30000
        data = overview.json()
        assert (
            len(data["targets"]) == 50 and sum(data["failure_counts"].values()) == size
        )
        page = self.client.get(
            f"/organization-runs/{rid}/failures?offset=50", headers=self.headers
        ).json()
        assert page["total"] == size and len(page["items"]) == min(size - 50, 50)
        assert page["items"][0]["id"] > data["targets"][-1]["id"]

    def test_tags_case(self):
        from app.services import organization_service

        with Session(self.engine) as s:
            tags.add_tags_to_audio(s, self.aid, ["Working", "录音  示例"], **self.media_params(self.aid))
            organization_service.batch_organize_audio(
                s,
                dict(
                    action="add_tags",
                    audio_ids=[self.aid],
                    media_versions={self.aid: self.media_params(self.aid)["media_version"]},
                    tag_names=["working", " WORKING ", "录音 示例", " 录音   示例 "],
                ),
            )
            assert len(s.exec(select(AudioTag)).all()) == 2
            assert set(s.exec(select(Tag.name))) == {"Working", "录音 示例"}
